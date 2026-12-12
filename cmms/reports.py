"""Seven read-only management reports over existing, permission-scoped records.

Periods select recorded events; current status is never presented as a historical
snapshot. Missing operating hours and confirmed stop/return events remain unknown.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from itertools import pairwise
import json
import statistics

from .dashboard import Dashboard, QUEUE
from .db import connect, js
from .department import authorize, grants, scope_devices
from .lifecycle import LABELS, enabled as lifecycle_enabled, projections
from .maintenance import Maintenance
from .query import calendar_range, page_window, utc_microseconds, valid_date, vietnam_day_bounds
from .registry import _scope_key
from .service import Error


TITLES = {
    'utilization': 'Thực trạng sử dụng thiết bị',
    'repairs': 'Tần suất báo hỏng và sửa chữa',
    'maintenance': 'Bảo trì, bảo dưỡng',
    'timing': 'Thời gian thực hiện công việc',
    'reliability': 'Khoảng cách báo hỏng và thời gian dừng máy',
    'issues': 'Vấn đề và tồn tại liên quan',
    'improvement': 'Khắc phục và đề xuất cải tiến',
}
REPORT_CODES = {'utilization': 'BC01', 'repairs': 'BC02', 'maintenance': 'BC03',
                'timing': 'BC04', 'reliability': 'BC05', 'issues': 'BC06', 'improvement': 'BC07'}
SUMMARY_TITLE = 'Báo cáo quản lý và sử dụng thiết bị y tế'
UNKNOWN = 'Chưa đủ dữ liệu'
SUMMARY_TEXT = {
    'utilization': 'Hồ sơ hiện tại: {dossiers}. Chưa có số ca hoặc giờ khai thác đã đối soát.',
    'repairs': 'Phiếu lập trong kỳ: {reports}; còn mở tại trích xuất: {open}; đã đóng: {closed}. '
               'Các trạng thái thuộc cùng tập phiếu lập trong kỳ.',
    'maintenance': 'Có hạn trong kỳ: {due}; hoàn thành trong kỳ: {completed}. Kế hoạch gốc đã đến hạn xác định được: '
                   '{pm_eligible}; có bằng chứng đúng hạn: {pm_on_time}; muộn: {pm_late}; hồ sơ ghi chưa xong: '
                   '{pm_unfinished}; chưa đủ bằng chứng: {pm_unverified}; tỷ lệ có bằng chứng đúng hạn: {pm_on_time_rate}.',
    'timing': 'Sửa chữa: trung vị {repair_duration_median} giờ (n={repair_samples}); bảo trì: trung vị '
              '{maintenance_duration_median} ngày lịch (n={maintenance_samples}). Hai tập và đơn vị tính riêng; không phải giờ công hoặc MTTR.',
    'reliability': 'Cặp phiếu đủ mốc: {observed_intervals}; khoảng cách lập phiếu trung bình: {mean_interval} ngày. '
                   'Chưa đủ dữ liệu downtime, MTBF, tái diễn và độ sẵn sàng.',
    'issues': 'Mục cần theo dõi hiện tại: {issues}; công việc chờ: {waiting}; tồn tại bảo trì mở: {findings}. '
              'Có thể gồm việc phát sinh trước kỳ; không phải số sự cố độc lập.',
    'improvement': 'Nội dung khắc phục ghi trong kỳ: {recorded}; đề xuất từ tồn tại hiện tại: {proposals}. '
                   'Đề xuất chưa giao hoặc duyệt; chưa xác minh hiệu quả.',
}
BASE_COLUMNS = [('code', 'Mã tài sản'), ('name', 'Tên thiết bị'),
                ('site', 'Cơ sở'), ('department', 'Khoa sử dụng hiện tại')]
STATUS = {**QUEUE, 'DONG': 'Đã đóng', 'PLANNED': 'Đã lập kế hoạch',
          'IN_PROGRESS': 'Đang thực hiện', 'COMPLETED': 'Đã hoàn thành',
          'NEW': 'Mới ghi nhận', 'AWAITING_RECEIPT': 'Chờ khoa xác nhận'}
ZONE = timezone(timedelta(hours=7))
HOUR = 3_600_000_000


def metric(key, label, value, unit, definition):
    return {'id': key, 'label': label, 'value': value, 'unit': unit, 'definition': definition}


def text(value):
    return str(value) if value is not None else ''


def matching(rows, query):
    if not query:
        return rows
    return [row for row in rows if query in ' '.join(text(v) for v in row.values()).casefold()]


def mean(values):
    return round(sum(values) / len(values), 2) if values else None


def median(values):
    return round(statistics.median(values), 2) if values else None


class Reports:
    def __init__(self, registry, clock=None):
        self.r = registry
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _recheck(self, actor_id, observed, all_scope, event_scopes, raw_snapshot):
        Dashboard(self.r)._recheck(actor_id, observed, all_scope, event_scopes, raw_snapshot)

    def read(self, actor_id, filters=None, export=False):
        filters = dict(filters or {})
        report = filters.get('report', 'utilization')
        if not isinstance(report, str) or report not in (*TITLES, 'summary'):
            raise Error('Loại báo cáo không hợp lệ', 400)
        for field in ('site', 'department_id', 'q'):
            if field in filters and (not isinstance(filters[field], str) or len(filters[field]) > 500):
                raise Error('Bộ lọc báo cáo không hợp lệ: ' + field, 400)
        instant = self.clock().astimezone(timezone.utc)
        today = instant.astimezone(ZONE).date().isoformat()
        filters['to'] = filters.get('to') or today
        if not valid_date(filters['to']):
            raise Error('Ngày kết thúc cần dạng YYYY-MM-DD', 400)
        filters['from'] = filters.get('from') or filters['to'][:8] + '01'
        first, last = calendar_range(filters, 'from', 'to')
        if (date.fromisoformat(last) - date.fromisoformat(first)).days >= 366:
            raise Error('Mỗi báo cáo chọn tối đa 366 ngày', 400)
        lower, upper = vietnam_day_bounds(filters, 'from', 'to')
        bounds = (utc_microseconds(lower), utc_microseconds(upper))
        # Validate even when export subsequently removes pagination.
        limit, offset = page_window(filters)
        query = filters.get('q', '').strip().casefold()

        with connect(self.r.db_path) as c:
            c.execute('PRAGMA query_only=ON')
            c.execute('BEGIN')
            actor = self.r.cmms.actor(c, actor_id, 'registry_export' if export else 'read')
            observed = grants(c, actor_id)
            visible = self.r._visible_records(c, actor)
            all_scope = {raw['device_id']: (data.get('site'), data.get('using_department_id'))
                         for raw, data in visible}
            raw_snapshot = {raw['device_id']: raw['data_json'] for raw, _ in visible}
            active = {raw['device_id']: {**dict(raw), 'data': data}
                      for raw, data in visible if raw['state'] != 'CANCELLED'}
            catalogs = {row['id']: row['name'] for row in c.execute(
                "SELECT id,name FROM catalog_records WHERE kind='department'")}
            selected = {did: d for did, d in active.items() if self._scope_matches(d['data'], filters)}
            scope_pairs = {(d['data'].get('site'), d['data'].get('using_department_id'))
                           for d in active.values()}
            rows_by_device = {did: self._device_row(d, catalogs) for did, d in selected.items()}
            event_scopes = []
            requests = []
            period_requests = []
            within_period = lru_cache(maxsize=1)(lambda value: self._in_period(value, bounds))
            if report in ('summary', 'repairs', 'timing', 'reliability', 'issues', 'improvement'):
                requests, period_requests, event_scopes = self._requests(
                    c, actor, active, rows_by_device, catalogs, filters,
                    within_period=within_period if report in ('summary', 'repairs', 'timing') else None,
                    retain_history=report == 'summary')
                scope_pairs.update((row['site'], row['using_department_id']) for row in event_scopes)
            maintenance, maintenance_reason = [], None
            if report in ('summary', 'maintenance', 'timing', 'issues', 'improvement'):
                maintenance, maintenance_reason = self._maintenance_records(c, selected, instant)
            lifecycle = projections(c, device_ids=selected) if (
                report in ('summary', 'utilization') and lifecycle_enabled(c)) else {}
            ctx = {'c': c, 'devices': selected, 'device_rows': rows_by_device,
                   'requests': requests, 'period_requests': period_requests,
                   'maintenance': maintenance, 'maintenance_reason': maintenance_reason,
                   'lifecycle': lifecycle, 'first': first, 'last': last, 'bounds': bounds,
                   'instant': instant, 'today': today, 'query': query}
            if report == 'summary' and export:
                ctx['contributor_rows'] = []
            rows, metrics, missing, notes, columns, basis = getattr(self, '_' + report)(ctx)
            rows.sort(key=lambda row: (text(row.get('site')), text(row.get('department')),
                                     text(row.get('name')), text(row.get('created_at')),
                                     text(row.get('source_ref'))))
            if export:
                # All report rows and their contributors, before pagination.
                # Export options describe this result; they are not a copy of
                # interactive dropdowns that may include read-only departments.
                contributors = ctx.get('contributor_rows', rows)
                # A report or supplement received this month can refer to a
                # previous month's request, or have no request ID yet.
                if ctx.get('intake_devices'):
                    contributors = contributors + [rows_by_device[did] for did in ctx['intake_devices']]
                export_ids = {row['device_id'] for row in contributors if row.get('device_id')}
                export_requests = {row['request_id'] for row in contributors if row.get('request_id')}
                for did in export_ids:
                    export_requests.update(ctx.get('interval_sources', {}).get(did, set()))
                exported_event_scopes = [item['source_scope'] for item in requests
                                         if item['row']['request_id'] in export_requests and item['source_scope'] is not None]
                scope_pairs = {(row.get('site'), row.get('department_id')) for row in contributors}
            result = {'report': report, 'report_code': 'BCTH' if report == 'summary' else REPORT_CODES[report],
                      'title': SUMMARY_TITLE if report == 'summary' else TITLES[report], 'report_version': '1.1',
                      'generated_at': instant.isoformat(), 'timezone': 'Asia/Ho_Chi_Minh',
                      'period': {'from': first, 'to': last}, 'basis': basis,
                      'options': {'sites': sorted({site for site, _ in scope_pairs if isinstance(site, str)}),
                                  'departments': [{'id': dep or '__MISSING__',
                                                   'name': catalogs.get(dep, 'Chưa liên kết khoa')}
                                                  for dep in sorted({dep for _, dep in scope_pairs}, key=text)]},
                      'metrics': metrics, 'columns': [{'key': key, 'label': label} for key, label in columns],
                      'rows': rows if export else rows[offset:offset + limit],
                      'total': len(rows), 'offset': 0 if export else offset,
                      'limit': None if export else limit, 'notes': notes,
                      'missing_metrics': missing}
            if report == 'summary':
                result['sections'] = ctx['sections']
            if export:
                export_scopes = [{'site': site, 'using_department_id': dep}
                                 for site, dep in scope_pairs] + exported_event_scopes
                scope_devices(c, actor, export_scopes, 'registry_export')
                result.update(export_device_ids=sorted(export_ids),
                              export_asset_ids=sorted({selected[did]['legacy_asset_id'] for did in export_ids
                                                       if selected[did]['legacy_asset_id']}),
                              export_scopes=exported_event_scopes)
        self._recheck(actor_id, observed, all_scope, event_scopes, raw_snapshot)
        return result

    def _summary(self, ctx):
        """Compose seven projections inside the caller's one read transaction."""
        sections, rows, missing = [], [], []
        for report in TITLES:
            detail, metrics, gaps, notes, _, basis = getattr(self, '_' + report)(ctx)
            sections.append({'report': report, 'report_code': REPORT_CODES[report],
                             'title': TITLES[report], 'basis': basis, 'metrics': metrics,
                             'notes': notes, 'missing_metrics': gaps, 'total': len(detail)})
            if 'contributor_rows' in ctx:
                ctx['contributor_rows'].extend(detail)
            values = {item['id']: item['value'] for item in metrics}
            if values.get('pm_on_time_rate') is not None:
                values['pm_on_time_rate'] = str(values['pm_on_time_rate']) + '%'
            display = defaultdict(lambda: UNKNOWN, {key: val for key, val in values.items() if val is not None})
            result = SUMMARY_TEXT[report].format_map(display)
            rows.append({'content': REPORT_CODES[report] + ' · ' + TITLES[report], 'result': result})
            missing.extend({'label': REPORT_CODES[report] + ' · ' + gap['label'], 'reason': gap['reason']}
                           for gap in gaps)
        ctx['sections'] = sections
        return rows, [], missing, [
            'Bảy nhóm được đọc trong cùng một ảnh dữ liệu và cùng thời điểm trích xuất; số liệu chỉ trong phạm vi được cấp.',
            'Danh mục và tồn tại là hiện trạng tại trích xuất; phiếu sửa chọn theo ngày lập; bảo trì tách hạn và hoàn thành. Không cộng các tập khác đơn vị hoặc khác căn cứ.',
            'Khoa và cơ sở là đơn vị hiện tại của hồ sơ; chưa dùng để so sánh hiệu suất lịch sử giữa các cơ sở.',
            'Chưa dựng tồn đầu, luồng vào/ra và tồn cuối theo lịch sử chuyển trạng thái; không dùng số đang mở của tập phiếu lập trong kỳ thay tồn cuối toàn bộ.',
            'Bảo trì tách tiến độ khai báo khỏi bằng chứng kết quả; tỷ lệ đúng hạn dựa trên kế hoạch gốc đã xác nhận và kiểm tra độc lập đủ căn cứ. Thiếu mẫu số thì không tính tỷ lệ; điều chỉnh hạn được ghi riêng.',
            'Kết thúc kỹ thuật, kiểm tra độc lập, khoa tiếp nhận sử dụng và đóng hồ sơ là các mốc riêng; báo cáo không tự xác nhận sử dụng lại.',
            'Nhận định, quyết định, kinh phí, nguồn vốn, chủ trì, hạn và kiểm hiệu quả cần hồ sơ được xác nhận; không tự phê duyệt hoặc giao việc.'], \
            [('content', 'Nội dung'), ('result', 'Kết quả và giới hạn')], \
            'Tổng hợp bảy nhóm trên cùng ảnh dữ liệu; kỳ chọn sự kiện theo từng nguồn, hiện trạng được chốt tại thời điểm trích xuất.'

    @staticmethod
    def _scope_matches(data, filters):
        return (not filters.get('site') or data.get('site') == filters['site']) and (
            not filters.get('department_id') or
            (data.get('using_department_id') or '__MISSING__') == filters['department_id'])

    @staticmethod
    def _device_row(device, catalogs):
        data = device['data']
        return {'device_id': device['device_id'], 'asset_id': device['legacy_asset_id'],
                'name': data.get('device_name') or 'Chưa ghi tên thiết bị',
                'code': data.get('asset_code'), 'model': data.get('model'),
                'manufacturer': data.get('manufacturer'), 'serial': data.get('serial_number'),
                'site': data.get('site'), 'department_id': data.get('using_department_id'),
                'department': catalogs.get(data.get('using_department_id')) or
                              data.get('source_using_department') or 'Chưa liên kết khoa'}

    def _requests(self, c, actor, active, device_rows, catalogs, filters, *, within_period=None, retain_history=False):
        bridge = {d['legacy_asset_id']: did for did, d in active.items() if d['legacy_asset_id']}
        scope = """r.status<>'VOIDED' AND
            (r.asset_id IS NULL OR r.asset_id='' OR r.asset_id IN (SELECT value FROM json_each(?)))"""
        args = (js(list(bridge)),)
        bindings, first = defaultdict(set), {}
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():
            # Keep only the last decoded payload, within this read transaction.
            decode_event = lru_cache(maxsize=1)(json.loads)
            for request_id, device_id, department_id, raw_payload, kind in c.execute("""
                    SELECT e.request_id,e.device_id,e.department_id,e.payload_json,e.kind
                    FROM department_events e JOIN requests r ON r.id=e.request_id
                    WHERE """ + scope + " ORDER BY e.rowid", args):
                if request_id not in first:
                    payload = decode_event(raw_payload)
                    first[request_id] = (department_id, payload.get('site'), payload.get('category'), kind)
                if device_id and kind in ('problem', 'feedback', 'resolved'):
                    bindings[request_id].add(device_id)
        if within_period is not None and not retain_history:
            # Requests without a legacy asset still need their source checked.
            # Any device claim may need conflict checks even outside the period.
            def inspect_request(asset_id, request_id, created_at):
                return not asset_id or request_id in bindings or within_period(created_at)

            c.create_function('report_inspect_request', 3, inspect_request, deterministic=True)
            scope += ' AND report_inspect_request(r.asset_id,r.id,r.created_at)'
        result, period_requests, event_scopes = [], [], {}
        # Reuse identical decisions only within this read transaction.
        origin_permissions = {}
        for (request_id, asset_id, request_status, created_at, occurred_at, symptom,
             order_id, order_status, repair_revision, wait_json) in c.execute("""
                SELECT r.id,r.asset_id,r.status,r.created_at,r.occurred_at,r.symptom,
                       w.id,w.status,w.repair_revision,w.wait_json
                FROM requests r LEFT JOIN work_orders w ON w.request_id=r.id
                WHERE """ + scope + " ORDER BY r.created_at,r.id", args):
            origin = first.get(request_id)
            if origin and (origin[3] == 'enquiry' or origin[2] in ('support', 'schedule', 'master_change', 'replacement')):
                continue
            claims = bindings.get(request_id, ())
            source = None
            if not asset_id:
                if not origin:
                    continue
                dep, site = origin[:2]
                if actor.get('site') and actor['site'] != site:
                    continue
                source = {'site': site, 'using_department_id': dep}
                source_key = _scope_key(source)
                if source_key not in origin_permissions:
                    try:
                        authorize(c, actor, dep, site=site)
                    except Error as exc:
                        if exc.status != 403:
                            raise
                        origin_permissions[source_key] = False
                    else:
                        origin_permissions[source_key] = True
                if not origin_permissions[source_key]:
                    continue
                if len(claims) > 1:
                    if claims & active.keys():
                        raise Error('Liên kết phiếu và thiết bị mâu thuẫn; cần đối soát', 409)
                    continue
            did = bridge.get(asset_id) if asset_id else next(iter(claims), None)
            if asset_id and not did or did and did not in active:
                continue
            if did and (len(claims) > 1 or claims and did not in claims):
                raise Error('Liên kết phiếu và thiết bị mâu thuẫn; cần đối soát', 409)
            if source is not None:
                event_scopes[source_key] = source
                # A bound request follows the device's current location. The
                # originating scope remains an authorization requirement, but
                # is a filter attribution only while the device is unknown.
                if not did and not self._scope_matches(source, filters):
                    continue
            if did and did not in device_rows:
                continue
            in_period = within_period is None or within_period(created_at)
            if not in_period:
                if not retain_history:
                    continue
                if order_id is None:
                    # BC05 needs the timestamp and source. BC06/BC07 need detail only for work orders.
                    result.append({'order': None, 'source_scope': source, 'row': {
                        'device_id': did, 'request_id': request_id, 'created_at': created_at}})
                    continue
            row = device_rows[did] if did else {
                'device_id': None, 'asset_id': None, 'name': 'Chưa xác định thiết bị', 'code': None,
                'model': None, 'manufacturer': None, 'serial': None, 'site': source['site'],
                'department_id': source['using_department_id'],
                'department': catalogs.get(source['using_department_id'], 'Chưa liên kết khoa')}
            order = ({'id': order_id, 'status': order_status, 'repair_revision': repair_revision, 'wait_json': wait_json}
                     if order_id is not None else None)
            stage = order_status if order else request_status
            item = {'order': order, 'source_scope': source, 'row': {
                **row, 'request_id': request_id, 'wo_id': order_id,
                'created_at': created_at, 'occurred_at': occurred_at,
                'status': STATUS.get(stage, stage), 'stage': stage,
                'description': text(symptom)[:1000], 'source_ref': request_id}}
            result.append(item)
            if retain_history and in_period:
                period_requests.append(item)
        return result, period_requests if retain_history else result, list(event_scopes.values())

    def _maintenance_records(self, c, selected, instant):
        service = Maintenance(self.r, lambda: instant)
        try:
            service.guard(c)
        except Error:
            return [], 'Chưa đủ cấu hình hoặc căn cứ để tổng hợp hồ sơ bảo trì, bảo dưỡng.'
        return service.heads(c, device_ids=selected), None

    @staticmethod
    def _in_period(value, bounds):
        stamp = utc_microseconds(value)
        return stamp is not None and bounds[0] <= stamp < bounds[1]

    @staticmethod
    def _in_dates(value, ctx):
        return valid_date(value) and ctx['first'] <= value <= ctx['last']

    def _utilization(self, ctx):
        rows = []
        for did, device in ctx['devices'].items():
            data = device['data']
            category = ctx['lifecycle'].get(did, {}).get('category', 'UNKNOWN')
            rows.append({**ctx['device_rows'][did], 'registry_state': device['state'],
                         'record_status': 'Đã chốt hồ sơ' if device['state'] in ('CONFIRMED', 'CONFIRMED_SIM') else 'Nháp',
                         'category': category, 'lifecycle_status': LABELS.get(category, LABELS['UNKNOWN']),
                         'recorded_condition': data.get('operating_condition'),
                         'source_ref': device['device_id'] + ' · bản ' + str(device['revision'])})
        rows = matching(rows, ctx['query'])
        counts = Counter(row['category'] for row in rows)
        metrics = [metric('dossiers', 'Hồ sơ thiết bị trong phạm vi', len(rows), 'hồ sơ',
                          'Mỗi mã hồ sơ thiết bị một lần; loại hồ sơ đã hủy. Không thay kiểm kê vật lý.')]
        metrics.extend(metric('lifecycle_' + key.lower(), LABELS[key], counts[key], 'hồ sơ',
                              'Phân loại vòng đời hiện hành của hồ sơ.')
                       for key in ('ACTIVE', 'REPAIR', 'IRREPARABLE', 'PENDING', 'DISPOSED', 'UNKNOWN'))
        missing = [{'label': 'Mức sử dụng, số lượt vận hành và tỷ lệ sẵn sàng',
                    'reason': 'Chưa có nhật ký lượt/giờ sử dụng và lịch vận hành được xác nhận để xác định mẫu số.'}]
        return rows, metrics, missing, [
            'Đây là thực trạng theo hồ sơ tại thời điểm trích xuất; kỳ chọn không dựng lại trạng thái cuối kỳ quá khứ.',
            'Phân loại Hoạt động hoặc ghi nhận Bình thường không xác nhận máy đã được sử dụng hoặc đủ điều kiện lâm sàng.'], \
            BASE_COLUMNS + [('model', 'Model'), ('manufacturer', 'Hãng sản xuất'), ('serial', 'Serial'),
                            ('record_status', 'Hồ sơ'), ('lifecycle_status', 'Phân loại vòng đời'),
                            ('recorded_condition', 'Tình trạng đã ghi'), ('source_ref', 'Nguồn')], \
            'Thực trạng hồ sơ tại thời điểm trích xuất; khoa/cơ sở hiện hành.'

    def _repairs(self, ctx):
        rows = matching([r['row'] for r in ctx['period_requests']], ctx['query'])
        devices = {row['device_id'] for row in rows if row['device_id']}
        closed = sum(row['stage'] == 'DONG' for row in rows)
        conn = ctx['c']
        repaired, checked, no_repair, classified_ids = set(), set(), set(), set()
        if rows:
            ids = js([row['request_id'] for row in rows])
            repaired.update(r[0] for r in conn.execute("""
                SELECT request_id FROM repair_forms WHERE stage='finish'
                AND request_id IN (SELECT value FROM json_each(?))""", (ids,)))
            checked.update(r[0] for r in conn.execute("""
                SELECT request_id FROM inspections WHERE purpose='BAN_DAU'
                AND request_id IN (SELECT value FROM json_each(?))""", (ids,)))
            for rid, kind in conn.execute("""
                    SELECT request_id, kind FROM department_events
                    WHERE request_id IN (SELECT value FROM json_each(?)) AND (
                        (kind='inspection_receipt' AND json_extract(payload_json,'$.accepted')=1) OR
                        (kind='problem' AND json_extract(payload_json,'$.source_event_id') IS NOT NULL))
                    """, (ids,)):
                (classified_ids if kind == 'problem' else no_repair).add(rid)
        for row in rows:
            rid = row['request_id']
            if rid in repaired:
                row['work_result'] = 'Đã ghi kết quả sửa'
            elif rid in no_repair and row['stage'] == 'DONG':
                row['work_result'] = 'Đã kiểm tra – không cần sửa'
            elif row['stage'] in ('CHO_THEO_DOI', 'CHO_XAC_NHAN_KET_QUA', 'CHO_QUYET_DINH_KIEM_TRA'):
                row['work_result'] = STATUS[row['stage']]
            else:
                row['work_result'] = 'Đã kiểm tra ban đầu' if rid in checked else 'Chờ kiểm tra'
        metrics = [metric('reports', 'Phiếu báo hỏng lập trong kỳ', len(rows), 'phiếu',
                          'Mỗi mã phiếu một lần theo ngày tạo phiếu UTC+7; loại phiếu hủy và đề nghị hỗ trợ.'),
                   metric('devices', 'Thiết bị có phiếu trong kỳ', len(devices), 'hồ sơ thiết bị',
                          'Mỗi mã hồ sơ thiết bị một lần trong nhóm phiếu lập trong kỳ; phiếu chưa xác định máy được tách riêng.'),
                   metric('closed', 'Đã đóng tại thời điểm trích xuất', closed, 'phiếu',
                          'Trạng thái hiện tại trong chính nhóm phiếu lập trong kỳ; không phải số hoàn thành trong kỳ.'),
                   metric('open', 'Còn mở tại thời điểm trích xuất', len(rows) - closed, 'phiếu',
                          'Các phiếu thuộc nhóm lập trong kỳ chưa ở trạng thái Đã đóng.'),
                   metric('unidentified', 'Phiếu chưa xác định thiết bị', sum(not r['device_id'] for r in rows), 'phiếu',
                          'Không gán thiết bị bằng tên, model hoặc serial.')]
        # Count intake at the time it was received; a later classification is not another report.
        # A legacy request without intake events contributes its single original report.
        intake_count = len(rows) - len(classified_ids)
        intake_devices = set()
        for did, dep, at, raw in conn.execute("""
                SELECT device_id,department_id,recorded_at,payload_json FROM department_events
                WHERE kind IN ('fault_pending','supplement')
                AND device_id IN (SELECT value FROM json_each(?))""", (js(list(ctx['devices'])),)):
            device = ctx['device_rows'][did]
            if device['department_id'] != dep or not self._in_period(at, ctx['bounds']):
                continue
            info = json.loads(raw)
            if info.get('source_event_id') is not None or info.get('site') != device['site']:
                continue
            if ctx['query'] and not matching([{**device, 'description': info.get('description')}], ctx['query']):
                continue
            intake_count += 1
            intake_devices.add(did)
        ctx['intake_devices'] = intake_devices
        metrics.append(metric('fault_intakes','Lượt báo và bổ sung nhận trong kỳ',intake_count,'lượt',
                              'Theo nguồn xác định được trong phạm vi hiện hành. Gắn lượt chờ sang phiếu không tính lại.'))
        metrics.extend([metric('checked_requests','Phiếu có kiểm tra ban đầu',len(checked),'phiếu','Theo nhóm phiếu lập trong kỳ.'),
                        metric('repaired_requests','Phiếu có kết quả sửa thực tế',len(repaired),'phiếu','Có bản ghi hoàn tất sửa; không cộng lệnh kiểm tra.')])
        return rows, metrics, [{'label': 'Số lần hỏng độc lập và tỷ lệ hỏng theo giờ sử dụng',
                               'reason': 'Cần xác nhận khóa sự cố, xử lý phiếu trùng và có giờ vận hành tương ứng.'}], [
            'Một phiếu được tính một lần; lệnh sửa chữa, đính chính và bước kiểm tra không cộng thành phiếu mới.',
            'Khoa/cơ sở và trạng thái là hiện hành tại thời điểm trích xuất; ngày xảy ra được giữ riêng, không thay ngày tạo phiếu.'], \
            BASE_COLUMNS + [('request_id', 'Mã phiếu'), ('created_at', 'Ngày giờ lập phiếu'),
                            ('occurred_at', 'Ngày giờ sự việc đã ghi'), ('status', 'Trạng thái hiện tại'), ('work_result','Kết quả kỹ thuật'),
                            ('description', 'Nội dung'), ('source_ref', 'Nguồn')], \
            'Nhóm phiếu tạo trong kỳ theo ngày UTC+7; trạng thái và khoa/cơ sở tại thời điểm trích xuất.'

    def _maintenance_plans(self, ctx):
        """Keep the first confirmed plan; a later due-date edit is not erasure."""
        records = {item['record_id']: item for item in ctx['maintenance']}
        plans = {}
        if records:
            instant = utc_microseconds(ctx['instant'].isoformat())
            revisions = {}
            for raw in ctx['c'].execute('''SELECT record_id,device_id,revision,at,payload_json
                    FROM maintenance_revisions WHERE record_id IN (SELECT value FROM json_each(?))
                    ORDER BY record_id,revision''', (js(list(records)),)):
                rid = raw['record_id']
                if rid in plans:
                    continue
                if raw['revision'] != revisions.get(rid, 0) + 1:
                    plans[rid] = {'status': 'unknown', 'due_on': None,
                                  'reason': 'Lịch sử thiếu phiên bản trước kế hoạch; chưa xác định được hạn gốc.'}
                    continue
                revisions[rid] = raw['revision']
                try:
                    payload = json.loads(raw['payload_json'])
                except (TypeError, ValueError):
                    payload = None
                if not isinstance(payload, dict) or raw['device_id'] != records[rid]['device_id']:
                    plans[rid] = {'status': 'unknown', 'due_on': None,
                                  'reason': 'Lịch sử kế hoạch thiếu hoặc mâu thuẫn; chưa xác định được hạn gốc.'}
                    continue
                if payload.get('schedule_confirmed') is not True:
                    continue
                confirmation = payload.get('schedule_confirmation')
                confirmation = confirmation if isinstance(confirmation, dict) else {}
                stamp = utc_microseconds(confirmation.get('at'))
                recorded = utc_microseconds(raw['at'])
                source = text(payload.get('schedule_source')).strip()
                valid = (valid_date(payload.get('due_on')) and bool(source) and
                         bool(text(confirmation.get('actor_id')).strip()) and
                         confirmation.get('source_ref') == source and stamp is not None and
                         recorded is not None and stamp <= recorded <= instant)
                plans[rid] = {'status': 'confirmed' if valid else 'unknown',
                              'due_on': payload.get('due_on'),
                              'source_ref': rid + ' · kế hoạch bản ' + str(raw['revision']),
                              'reason': ('Hạn của kế hoạch đầu tiên có xác nhận và nguồn trong lịch sử.' if valid else
                                         'Có dấu hiệu lịch đã xác nhận nhưng thiếu hoặc mâu thuẫn hạn, người, thời điểm hoặc nguồn xác nhận gốc.')}
        for rid in records:
            plans.setdefault(rid, {'status': 'unconfirmed', 'due_on': None,
                                   'reason': 'Chưa có kế hoạch đã xác nhận trong lịch sử; không đưa vào M.'})
        return plans

    def _maintenance_evidence(self, record, plan, ctx):
        p = record['payload']
        due = plan.get('due_on')
        relevant = self._in_dates(due, ctx) and due < ctx['today']
        unknown = plan['status'] == 'unknown' and (relevant or not valid_date(due))
        eligible = plan['status'] == 'confirmed' and relevant
        result = {'plan_due_on': due, 'plan_source_ref': plan.get('source_ref'),
                  'pm_eligible': eligible, 'pm_plan_unknown': unknown,
                  'due_changed': plan['status'] == 'confirmed' and p.get('due_on') != due,
                  'pm_group': 'Chưa xác định M' if unknown else 'Ngoài M',
                  'pm_basis': plan['reason']}
        if not eligible:
            if plan['status'] == 'confirmed':
                result['pm_basis'] = 'Hạn gốc ngoài kỳ hoặc chưa qua hết ngày đến hạn tại thời điểm trích xuất.'
            return result
        result.update(pm_group='X', pm_basis='Chưa đủ bằng chứng để xếp E, L hoặc U.')
        recorded = utc_microseconds(record.get('at'))
        instant = utc_microseconds(ctx['instant'].isoformat())
        if recorded is None or recorded > instant:
            result['pm_basis'] = 'Thiếu hoặc có thời điểm ghi nhận ở tương lai; chưa xác minh tiến độ tại mốc trích xuất.'
            return result
        completed = p.get('completed_on')
        if p.get('status') in ('PLANNED', 'IN_PROGRESS') and not completed:
            result.update(pm_group='U', pm_basis='Hồ sơ hiện hành ghi chưa hoàn thành; chưa phải kiểm chứng thực tế tại máy.')
            return result
        started = p.get('started_on')
        if (p.get('status') != 'COMPLETED' or not valid_date(completed) or completed > ctx['today'] or
                not text(p.get('work_done')).strip() or not text(p.get('after_result')).strip() or
                (started and (not valid_date(started) or started > completed))):
            result['pm_basis'] = 'Khai báo hoàn thành thiếu hoặc mâu thuẫn ngày, nội dung công việc hoặc kết quả.'
            return result
        check = p.get('check')
        check = check if isinstance(check, dict) else {}
        checked = utc_microseconds(check.get('at'))
        completion_start = utc_microseconds((datetime.combine(date.fromisoformat(completed), datetime.min.time(), ZONE)).isoformat())
        if (check.get('result') != 'PASSED' or not text(check.get('notes')).strip() or checked is None or
                not completion_start <= checked <= min(recorded, instant)):
            result['pm_basis'] = 'Đã khai báo hoàn thành nhưng chưa có kiểm tra đạt với mốc và nội dung đủ căn cứ.'
            return result
        service = Maintenance(self.r, lambda: ctx['instant'])
        if service.check_blocker(ctx['c'], record):
            result['pm_basis'] = 'Kết quả kiểm tra chưa đủ căn cứ hiện hành về người kiểm tra độc lập, phạm vi hoặc tài liệu nguồn.'
            return result
        group = 'E' if completed <= due else 'L'
        result.update(pm_group=group, pm_basis='Có hồ sơ hoàn thành và kiểm tra độc lập đạt còn đủ căn cứ; so với hạn kế hoạch gốc. Không thay quyết định sử dụng lại.')
        return result

    def _maintenance_rows(self, ctx):
        rows = []
        plans = self._maintenance_plans(ctx)
        for record in ctx['maintenance']:
            payload = record['payload']
            due = self._in_dates(payload.get('due_on'), ctx)
            completed = payload.get('status') == 'COMPLETED' and self._in_dates(payload.get('completed_on'), ctx)
            evidence = self._maintenance_evidence(record, plans[record['record_id']], ctx)
            if not (due or completed or evidence['pm_eligible'] or evidence['pm_plan_unknown']):
                continue
            confirmed = payload.get('schedule_confirmed') is True
            late = bool(confirmed and valid_date(payload.get('due_on')) and payload.get('status') == 'COMPLETED'
                        and valid_date(payload.get('completed_on')) and payload['completed_on'] > payload['due_on'])
            overdue = bool(confirmed and valid_date(payload.get('due_on')) and payload['due_on'] < ctx['today']
                           and payload.get('status') != 'COMPLETED')
            rows.append({**ctx['device_rows'][record['device_id']], 'record_id': record['record_id'],
                         'kind': {'MAINTENANCE': 'Bảo trì', 'SERVICING': 'Bảo dưỡng', 'BOTH': 'Bảo trì và bảo dưỡng'}.get(payload.get('kind'), 'Chưa phân loại'),
                         'status': STATUS.get(payload.get('status'), payload.get('status')),
                         'due_on': payload.get('due_on'), 'completed_on': payload.get('completed_on'),
                         'schedule_status': 'Đã xác nhận' if confirmed else 'Chưa xác nhận',
                         'due_in_period': due, 'completed_in_period': completed,
                         'late_completion': late, 'overdue_now': overdue,
                         'work_done': payload.get('work_done') or payload.get('planned_work'),
                         'performer': payload.get('performer_unit'),
                         **evidence,
                         'source_ref': record['record_id'] + ' · bản ' + str(record['revision']) +
                                       (' / ' + evidence['plan_source_ref'] if evidence['plan_source_ref'] else '')})
        return matching(rows, ctx['query'])

    def _maintenance(self, ctx):
        rows = self._maintenance_rows(ctx)
        unavailable = ctx['maintenance_reason'] is not None
        count = lambda predicate: None if unavailable else sum(predicate(row) for row in rows)
        eligible = count(lambda r: r['pm_eligible'])
        unlocated = count(lambda r: r['pm_plan_unknown'])
        on_time = count(lambda r: r['pm_group'] == 'E')
        rate = round(100 * on_time / eligible, 2) if eligible and unlocated == 0 else None
        metrics = [metric('due', 'Lần có hạn trong kỳ', count(lambda r: r['due_in_period']), 'lần',
                          'Bản hiện hành mỗi lần công việc; có ngày đến hạn trong kỳ, kể cả lịch chưa xác nhận.'),
                   metric('completed', 'Lần hoàn thành trong kỳ', count(lambda r: r['completed_in_period']), 'lần',
                          'Đã ghi trạng thái hoàn thành và ngày hoàn thành trong kỳ; có thể có hạn ở ngoài kỳ.'),
                   metric('overdue', 'Trong nhóm đến hạn: còn quá hạn hiện tại', count(lambda r: r['due_in_period'] and r['overdue_now']), 'lần',
                          'Lịch đã xác nhận, chưa hoàn thành, hạn trong kỳ đã qua tại thời điểm trích xuất.'),
                   metric('late', 'Trong nhóm hoàn thành: hoàn thành muộn', count(lambda r: r['completed_in_period'] and r['late_completion']), 'lần',
                          'Chỉ so với ngày đến hạn đã xác nhận; không cộng vào tồn quá hạn chưa hoàn thành.'),
                   metric('unconfirmed', 'Lịch đến hạn chưa xác nhận', count(lambda r: r['due_in_period'] and r['schedule_status'] == 'Chưa xác nhận'), 'lần',
                          'Chưa dùng để kết luận đạt/chậm kế hoạch đã phê duyệt.'),
                   metric('pm_eligible', 'M xác định được: kế hoạch gốc đã đến hạn', eligible, 'lần',
                          'Kế hoạch đầu tiên có xác nhận đủ nguồn; hạn gốc trong kỳ và đã qua hết ngày hạn tại T. M=E+L+U+X; không xóa nghĩa vụ gốc khi dời hạn.'),
                   metric('pm_on_time', 'E: có bằng chứng hoàn thành đúng hạn gốc', on_time, 'lần',
                          'Thuộc M, đủ ngày/nội dung/kết quả hoàn thành và kiểm tra độc lập đạt còn căn cứ; ngày hoàn thành không sau hạn gốc.'),
                   metric('pm_late', 'L: có bằng chứng hoàn thành sau hạn gốc', count(lambda r: r['pm_group'] == 'L'), 'lần',
                          'Cùng điều kiện bằng chứng của E, thuộc chính M, nhưng ngày hoàn thành sau hạn gốc.'),
                   metric('pm_unfinished', 'U: hồ sơ ghi chưa hoàn thành', count(lambda r: r['pm_group'] == 'U'), 'lần',
                          'Thuộc M; trạng thái kế hoạch/đang làm và chưa có ngày hoàn thành. Phản ánh tiến độ khai báo, không tự xác nhận kiểm tra tại máy.'),
                   metric('pm_unverified', 'X: chưa đủ bằng chứng phân loại kết quả', count(lambda r: r['pm_group'] == 'X'), 'lần',
                          'Thuộc M nhưng thiếu/mâu thuẫn mốc hoặc kết quả, thiếu kiểm tra độc lập đạt còn căn cứ; không bỏ khỏi mẫu số.'),
                   metric('pm_on_time_rate', 'Tỷ lệ có bằng chứng đúng hạn kế hoạch gốc', rate, '%',
                          '100×E/M; tử số thuộc chính M. M=0 hoặc còn lịch chưa xác định được mẫu số thì để thiếu, không ghi 0% hoặc 100%.'),
                   metric('pm_plan_unknown', 'Lịch chưa đủ căn cứ xác định M', unlocated, 'lần',
                          'Lịch có dấu hiệu đã xác nhận nhưng thiếu căn cứ gốc; hạn thiếu hoặc có thể thuộc kỳ và đã đến hạn. Chưa đưa vào M xác định được.'),
                   metric('pm_changed_due', 'Hồ sơ có hạn hiện hành khác hạn gốc', count(lambda r: r['due_changed']), 'lần',
                          'So sánh hai hạn của hồ sơ thuộc báo cáo; không mặc định điều chỉnh lịch là sai. Hiển thị riêng và vẫn giữ kế hoạch gốc.')]
        missing = [{'label': 'Bảo trì, bảo dưỡng', 'reason': ctx['maintenance_reason']}] if unavailable else []
        if unlocated:
            missing.append({'label': 'Tỷ lệ đúng hạn theo kế hoạch gốc',
                            'reason': 'Còn lịch thiếu căn cứ xác định đầy đủ mẫu số; giữ số M đã xác định và để trống tỷ lệ.'})
        if not unavailable and not eligible:
            missing.append({'label': 'Tỷ lệ đúng hạn theo kế hoạch gốc',
                            'reason': 'Chưa có nghĩa vụ đủ căn cứ thuộc M tại mốc trích xuất; không tính phần trăm trên mẫu số 0.'})
        if not unavailable and any(r['pm_group'] == 'X' for r in rows):
            missing.append({'label': 'Xác minh kết quả bảo trì',
                            'reason': 'Nhóm X vẫn nằm trong M; khai báo hoàn thành chưa thay kiểm tra độc lập và không chứng minh thiết bị sẵn sàng sử dụng.'})
        return rows, metrics, missing, [
            'Hai nhóm có hạn trong kỳ và hoàn thành trong kỳ được thống kê riêng; không lấy nhóm này làm mẫu số của nhóm kia.',
            'Ngày bảo trì là ngày lịch. Mốc kỳ tiếp theo không được tính thêm thành một lần công việc đã thực hiện.',
            'Tiến độ/hạn hiện hành và bằng chứng E/L/U/X là hai trục riêng; hoàn thành trong kỳ không phải tử số của tập đến hạn trong kỳ.',
            'KPI kế hoạch gốc dùng phiên bản xác nhận đầu tiên trong lịch sử; hạn DATE hết lúc 00:00 ngày kế tiếp UTC+7. Kế hoạch chưa xác nhận và chưa qua hạn không vào M.',
            'Điều chỉnh hạn được ghi riêng; báo cáo không tự phán quyết tính hợp lệ của điều chỉnh, miễn hoặc hủy kế hoạch. Không dùng thay đổi sau hạn để xóa nghĩa vụ gốc.',
            'Tỷ lệ E/M đo phần có bằng chứng hoàn thành đúng hạn gốc; X là phần chưa xác minh. Chưa dùng tỷ lệ này kết luận chất lượng thực tế hoặc so sánh các cơ sở khác độ phủ dữ liệu.',
            'Mỗi lần bảo trì dùng kết quả hiện hành mới nhất; báo cáo không tự xác nhận kiểm tra hoặc cho sử dụng lại.'], \
            BASE_COLUMNS + [('record_id', 'Mã lần thực hiện'), ('kind', 'Loại công việc'), ('due_on', 'Hạn hoàn thành'),
                            ('plan_due_on', 'Hạn kế hoạch gốc'), ('pm_group', 'Nhóm căn cứ M'), ('pm_basis', 'Căn cứ phân loại'),
                            ('schedule_status', 'Căn cứ lịch'), ('completed_on', 'Ngày hoàn thành'),
                            ('status', 'Trạng thái'), ('due_in_period', 'Hạn trong kỳ'),
                            ('completed_in_period', 'Hoàn thành trong kỳ'), ('work_done', 'Nội dung'),
                            ('source_ref', 'Nguồn')], \
            'Lịch có hạn trong kỳ và lần hoàn thành trong kỳ, theo ngày nguồn; trạng thái hiện hành.'

    def _forms(self, ctx):
        if 'repair_forms' in ctx:
            return ctx['repair_forms']
        c = ctx['c']
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='repair_forms'").fetchone():
            ctx['repair_forms'] = {}
            return {}
        grouped = defaultdict(list)
        ids = [r['row']['request_id'] for r in ctx['requests']]
        for row in c.execute("""SELECT * FROM repair_forms
                WHERE request_id IN (SELECT value FROM json_each(?)) AND stage IN ('start','finish')
                ORDER BY event_seq,rowid""", (js(ids),)):
            record = dict(row)
            record['payload'] = json.loads(record.pop('payload_json'))
            grouped[row['wo_id']].append(record)
        ctx['repair_forms'] = grouped
        return grouped

    def _repair_timing(self, item, forms, ctx):
        row = {**item['row'], 'work_type': 'Sửa chữa', 'started_at': None, 'completed_at': None,
               'duration': None, 'duration_display': None, 'duration_unit': 'giờ',
               'duration_note': 'Chưa đủ mốc bắt đầu và hoàn tất cùng lượt sửa.'}
        order = item['order']
        if not order:
            return row
        history = forms.get(order['id'], [])
        finish = next((r for r in reversed(history) if r['stage'] == 'finish'), None)
        if not finish:
            return row
        row['completed_at'] = finish['payload'].get('completed_at')
        row['source_ref'] = finish['id']
        revision = finish.get('repair_revision')
        if (type(revision) is not int or revision != order.get('repair_revision') or
                finish.get('predecessor_id') or order['status'] not in ('CHO_KIEM_TRA', 'CHO_DUYET', 'CHO_BAN_GIAO', 'CHO_HO_SO', 'DONG')):
            row['duration_note'] = 'Bản hoàn tất đã thay đổi hoặc công việc đang xử lý lại; chưa ghép thời gian.'
            return row
        starts = [r for r in history if r['stage'] == 'start' and r.get('repair_revision') == revision - 1
                  and r['event_seq'] < finish['event_seq'] and not r.get('predecessor_id')]
        if len(starts) != 1 or any(r['stage'] == 'start' and r['event_seq'] > finish['event_seq'] for r in history):
            return row
        start = starts[0]
        if any(r.get('predecessor_id') == start['id'] for r in history):
            row['duration_note'] = 'Mốc bắt đầu đã được đính chính; chưa đủ căn cứ ghép cùng lượt sửa.'
            return row
        row['started_at'] = start['payload'].get('started_at')
        first, last = utc_microseconds(row['started_at']), utc_microseconds(row['completed_at'])
        if (first is None or last is None or len(text(row['started_at'])) <= 10 or
                len(text(row['completed_at'])) <= 10 or first > last or last > utc_microseconds(ctx['instant'].isoformat())):
            row['duration_note'] = 'Thiếu hoặc mâu thuẫn mốc thời gian nguồn; cần đối soát.'
            return row
        row['duration'] = round((last - first) / HOUR, 2)
        row['duration_display'] = row['duration']
        row['duration_note'] = 'Khoảng thời gian theo đồng hồ, có thể gồm chờ; không phải giờ công trực tiếp.'
        row['source_ref'] = start['id'] + ' → ' + finish['id']
        return row

    def _timing(self, ctx):
        forms = self._forms(ctx)
        rows = [self._repair_timing(item, forms, ctx) for item in ctx['period_requests']]
        for record in ctx['maintenance']:
            p = record['payload']
            if p.get('status') != 'COMPLETED' or not self._in_dates(p.get('completed_on'), ctx):
                continue
            started, ended = p.get('started_on'), p.get('completed_on')
            duration = (date.fromisoformat(ended) - date.fromisoformat(started)).days if (
                valid_date(started) and valid_date(ended) and started <= ended <= ctx['today']) else None
            rows.append({**ctx['device_rows'][record['device_id']], 'record_id': record['record_id'],
                         'work_type': 'Bảo trì, bảo dưỡng', 'started_at': started, 'completed_at': ended,
                         'duration': duration, 'duration_unit': 'ngày lịch',
                         'duration_display': 'Trong ngày' if duration == 0 else duration,
                         'duration_note': ('Thiếu, ngược hoặc có ngày hoàn thành ở tương lai; chưa đủ căn cứ tính thời gian.'
                                           if duration is None else 'Khoảng cách hai ngày; trong ngày không có nghĩa bằng 0 giờ làm việc.'),
                         'source_ref': record['record_id'] + ' · bản ' + str(record['revision'])})
        rows = matching(rows, ctx['query'])
        # Row durations are rounded for display. Aggregate only validated source intervals.
        repair = [(utc_microseconds(r['completed_at']) - utc_microseconds(r['started_at'])) / HOUR
                  for r in rows if r['work_type'] == 'Sửa chữa' and r['duration'] is not None]
        maintenance = [r['duration'] for r in rows if r['work_type'] != 'Sửa chữa' and r['duration'] is not None]
        metrics = [metric('work_records', 'Hồ sơ công việc', None if ctx['maintenance_reason'] else len(rows), 'hồ sơ',
                          'Phiếu sửa chữa lập trong kỳ và lần bảo trì hoàn thành trong kỳ; hai nhóm có căn cứ chọn riêng.'),
                   metric('repair_duration', 'Khoảng thời gian sửa trung bình', mean(repair), 'giờ',
                          'Chỉ mốc bắt đầu/hoàn tất cùng lượt sửa có đủ căn cứ; có thể gồm thời gian chờ.'),
                   metric('repair_duration_median', 'Khoảng thời gian sửa trung vị', median(repair), 'giờ',
                          'Giá trị giữa của các khoảng cùng lượt sửa đủ mốc; số mẫu chẵn lấy trung bình hai giá trị giữa. Không phải MTTR hoặc giờ công.'),
                   metric('repair_samples', 'Lượt sửa đủ mốc tính', len(repair), 'lượt', 'Số mẫu dùng cho trung bình và trung vị thời gian sửa.'),
                   metric('maintenance_duration', 'Khoảng ngày bảo trì trung bình', mean(maintenance), 'ngày lịch',
                          'Ngày hoàn thành trừ ngày bắt đầu; không đổi ngày lịch thành giờ công.'),
                   metric('maintenance_duration_median', 'Khoảng ngày bảo trì trung vị', median(maintenance), 'ngày lịch',
                          'Trung vị số ngày hoàn thành trừ ngày bắt đầu. Giá trị 0 là trong cùng ngày, không có nghĩa bằng 0 giờ làm việc.'),
                   metric('maintenance_samples', 'Lần bảo trì đủ mốc tính', None if ctx['maintenance_reason'] else len(maintenance), 'lần',
                          'Số mẫu ngày lịch dùng cho trung bình và trung vị bảo trì; không gộp với mẫu sửa chữa.'),
                   metric('missing_time', 'Hồ sơ thiếu căn cứ thời gian', None if ctx['maintenance_reason'] else sum(r['duration'] is None for r in rows), 'hồ sơ',
                          'Không điền 0 khi thiếu hoặc mâu thuẫn mốc thời gian.')]
        missing = [{'label': 'Giờ công trực tiếp, MTTR và thời gian chờ chi tiết',
                    'reason': 'Chưa có tập khoảng làm việc/chờ đã đối soát và quy tắc kết thúc thời gian sửa áp dụng thống nhất.'}]
        if ctx['maintenance_reason']:
            missing.append({'label': 'Thời gian bảo trì', 'reason': ctx['maintenance_reason']})
        return rows, metrics, missing, [
            'Sửa chữa: nhóm phiếu lập trong kỳ, dùng bản hoàn tất hiện hành còn phù hợp; công việc mở/đang xử lý lại giữ thiếu số đo.',
            'Bảo trì: nhóm hoàn thành trong kỳ, đo bằng ngày lịch. Không cộng hoặc lấy trung bình chung với giờ sửa chữa.',
            'Hoàn tất kỹ thuật khác xác nhận khoa nhận máy và khác đóng hồ sơ.'], \
            BASE_COLUMNS + [('work_type', 'Công việc'), ('started_at', 'Mốc bắt đầu'), ('completed_at', 'Mốc hoàn tất'),
                            ('duration_display', 'Khoảng thời gian'), ('duration_unit', 'Đơn vị'),
                            ('duration_note', 'Căn cứ và giới hạn'), ('source_ref', 'Nguồn')], \
            'Sửa chữa chọn theo ngày lập phiếu, bảo trì theo ngày hoàn thành; chỉ tính khoảng thời gian có mốc nguồn, giờ và ngày tách riêng.'

    def _reliability(self, ctx):
        lower, upper = ctx['bounds']
        by_device, prior = defaultdict(list), {}
        ctx['interval_sources'] = {}
        # The request rows are sorted by created_at, so repeated timestamps are adjacent.
        request_stamp = lru_cache(maxsize=1)(utc_microseconds)
        for item in ctx['requests']:
            row = item['row']
            did = row['device_id']
            if not did:
                continue
            created_at = row['created_at']
            stamp = request_stamp(created_at)
            if stamp is None or stamp >= upper:
                continue
            event = (stamp, row['request_id'], created_at)
            if stamp >= lower:
                by_device[did].append(event)
            elif did not in prior or event > prior[did]:
                prior[did] = event
        rows, intervals = [], {}
        for did, base in ctx['device_rows'].items():
            cohort = sorted(by_device[did])
            history = [prior[did], *cohort] if cohort and did in prior else cohort
            gaps = [(right[0] - left[0]) / (24 * HOUR) for left, right in pairwise(history)]
            ctx['interval_sources'][did] = {event[1] for event in history}
            rows.append({**base, 'reports_in_period': len(cohort), 'latest_report_at': history[-1][2] if history else None,
                         'previous_report_at': history[-2][2] if len(history) >= 2 else None,
                         'last_interval_days': round(gaps[-1], 2) if gaps else None, 'intervals_count': len(gaps),
                         'request_id': history[-1][1] if history else None, 'downtime_hours': None,
                         'source_ref': ' → '.join(event[1] for event in history[-2:]) if history else did})
            intervals[did] = gaps
        rows = matching(rows, ctx['query'])
        ctx['interval_sources'] = {row['device_id']: ctx['interval_sources'][row['device_id']] for row in rows}
        gaps = [gap for row in rows for gap in intervals[row['device_id']]]
        metrics = [metric('reports', 'Phiếu có thiết bị lập trong kỳ', sum(r['reports_in_period'] for r in rows), 'phiếu',
                          'Phiếu hợp lệ đã xác định thiết bị; phiếu chưa xác định thiết bị không dùng để ghép khoảng cách.'),
                   metric('observed_intervals', 'Cặp phiếu đủ mốc', len(gaps), 'cặp',
                          'Hai phiếu liên tiếp theo ngày tạo; phiếu sau trong kỳ, phiếu trước có thể trước kỳ.'),
                   metric('mean_interval', 'Khoảng cách lập phiếu trung bình', mean(gaps), 'ngày',
                          'Thời gian lịch giữa các phiếu; chưa xác nhận là các sự cố độc lập.'),
                   metric('downtime', 'Tổng thời gian dừng máy thực tế', None, 'giờ',
                          'Cần mốc ngừng và phục hồi được xác nhận, loại trùng khoảng và cắt đúng kỳ.'),
                   metric('mtbf', 'MTBF', None, 'giờ vận hành/lần hỏng',
                          'Cần giờ vận hành và số sự cố hỏng độc lập đã xác nhận.'),
                   metric('availability', 'Độ sẵn sàng trong lịch đã quan sát', None, '%',
                          'Cần khoảng sẵn sàng và thời gian yêu cầu cùng lịch, cùng đoạn quan sát; chưa đủ dữ liệu để tính.')]
        return rows, metrics, [{'label': 'Downtime, MTBF, tái diễn và tỷ lệ sẵn sàng',
                               'reason': 'Chưa có đủ khoảng ngừng/phục hồi, giờ vận hành, lịch hoạt động, cửa sổ theo dõi và khóa sự cố đã xác nhận.'}], [
            'Khoảng cách lập phiếu là chỉ dấu theo dữ liệu CMMS, không phải chu kỳ hỏng thực tế hoặc MTBF.',
            'Phiếu mở không chứng minh máy dừng toàn thời gian. Không coi ngày nhập phần mềm là ngày bắt đầu vận hành.'], \
            BASE_COLUMNS + [('reports_in_period', 'Phiếu trong kỳ'), ('previous_report_at', 'Phiếu liền trước'),
                            ('latest_report_at', 'Phiếu cuối trong kỳ'), ('last_interval_days', 'Khoảng cách cuối (ngày)'),
                            ('intervals_count', 'Cặp có số đo'), ('downtime_hours', 'Dừng máy thực tế (giờ)'),
                            ('source_ref', 'Nguồn')], \
            'Cặp phiếu cùng hồ sơ thiết bị, phiếu sau lập trong kỳ; không đại diện MTBF hoặc thời gian dừng máy.'

    def _issue_rows(self, ctx):
        if 'issue_rows' in ctx:
            return ctx['issue_rows']
        rows = []
        for item in ctx['requests']:
            order = item['order']
            if not order or order['status'] != 'CHO':
                continue
            wait = json.loads(order.get('wait_json') or '{}')
            rows.append({**item['row'], 'issue_type': 'Công việc đang chờ', 'issue_status': 'Đang chờ',
                         'issue': wait.get('reason') or 'Chưa ghi lý do chờ', 'next_action': wait.get('next_step'),
                         'owner': wait.get('owner'), 'deadline': wait.get('next_at'), 'source_ref': order['id']})
        for record in ctx['maintenance']:
            p = record['payload']
            for finding in p.get('open_findings', []):
                if finding.get('status') != 'OPEN':
                    continue
                rows.append({**ctx['device_rows'][record['device_id']], 'record_id': record['record_id'],
                             'issue_type': 'Tồn tại sau bảo trì', 'issue_status': 'Chưa xử lý',
                             'issue': finding.get('text'), 'next_action': None,
                             'owner': p.get('assignee_id'), 'deadline': None,
                             'source_ref': record['record_id'] + ' / ' + text(finding.get('id'))})
        for did, device in ctx['devices'].items():
            data = device['data']
            gaps = [label for key, label in [('model', 'Model'), ('serial_number', 'Serial'),
                                            ('manufacturer', 'hãng sản xuất'), ('using_department_id', 'liên kết khoa')]
                    if not data.get(key)]
            if gaps:
                rows.append({**ctx['device_rows'][did], 'issue_type': 'Thiếu dữ liệu hồ sơ', 'issue_status': 'Chờ đối soát',
                             'issue': 'Chưa ghi: ' + ', '.join(gaps), 'next_action': None, 'owner': None, 'deadline': None,
                             'source_ref': did + ' · bản ' + str(device['revision'])})
        if ctx['c'].execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone():
            from .department_enquiries import projection, OPEN
            events = []
            for raw in ctx['c'].execute("""SELECT * FROM department_events
                    WHERE device_id IN (SELECT value FROM json_each(?)) AND kind IN ('enquiry','enquiry_update')
                    ORDER BY rowid""", (js(list(ctx['devices'])),)):
                event = dict(raw)
                event['payload'] = json.loads(event.pop('payload_json'))
                events.append(event)
            for enquiry in projection(events):
                device = ctx['devices'][enquiry['device_id']]
                if (enquiry['status'] not in OPEN or enquiry['department_id'] != device['data'].get('using_department_id')
                        or enquiry['payload'].get('site') != device['data'].get('site')):
                    continue
                rows.append({**ctx['device_rows'][enquiry['device_id']], 'issue_type': 'Đề nghị hỗ trợ',
                             'issue_status': STATUS.get(enquiry['status'], enquiry['status']),
                             'issue': enquiry['payload'].get('description'), 'next_action': None,
                             'owner': enquiry.get('owner_id'), 'deadline': None, 'source_ref': enquiry['id']})
        ctx['issue_rows'] = rows
        return rows

    def _issues(self, ctx):
        rows = matching(self._issue_rows(ctx), ctx['query'])
        counts = Counter(row['issue_type'] for row in rows)
        metrics = [metric('issues', 'Mục cần theo dõi hiện tại', None if ctx['maintenance_reason'] else len(rows), 'mục',
                          'Một dòng vấn đề nguồn; một thiết bị có thể có nhiều loại vấn đề.'),
                   metric('waiting', 'Công việc đang chờ', counts['Công việc đang chờ'], 'phiếu', 'Lệnh sửa chữa hiện tại ở trạng thái Chờ.'),
                   metric('findings', 'Tồn tại sau bảo trì đang mở', None if ctx['maintenance_reason'] else counts['Tồn tại sau bảo trì'],
                          'tồn tại', 'Tồn tại chưa xử lý trong bản hiện hành của lần bảo trì.'),
                   metric('data_gaps', 'Hồ sơ thiếu trường cần đối soát', counts['Thiếu dữ liệu hồ sơ'], 'hồ sơ',
                          'Thiếu model, serial, hãng hoặc liên kết khoa; không tự kết luận sai danh tính.')]
        missing = [{'label': 'Tồn tại bảo trì', 'reason': ctx['maintenance_reason']}] if ctx['maintenance_reason'] else []
        return rows, metrics, missing, [
            'Đây là danh sách vấn đề còn tồn tại tại thời điểm trích xuất, gồm cả vấn đề phát sinh trước kỳ chọn.',
            'Chưa có hạn hoặc người phụ trách được thể hiện thiếu dữ liệu; báo cáo không tự giao việc.'], \
            BASE_COLUMNS + [('issue_type', 'Nhóm vấn đề'), ('issue', 'Nội dung'), ('issue_status', 'Trạng thái'),
                            ('next_action', 'Việc tiếp theo đã ghi'), ('owner', 'Mã người phụ trách đã ghi'),
                            ('deadline', 'Mốc theo dõi đã ghi'), ('source_ref', 'Nguồn')], \
            'Tồn tại hiện hành, gồm cả tồn trước kỳ; không phải tồn cuối kỳ lịch sử.'

    def _improvement(self, ctx):
        rows = []
        for record in ctx['maintenance']:
            p = record['payload']
            base = {**ctx['device_rows'][record['device_id']], 'record_id': record['record_id']}
            if p.get('status') == 'COMPLETED' and self._in_dates(p.get('completed_on'), ctx):
                rows.append({**base, 'action_kind': 'Công việc đã ghi nhận', 'action': p.get('work_done'),
                             'result': p.get('after_result'), 'action_at': p.get('completed_on'),
                             'owner': p.get('performer_name') or p.get('assignee_id'), 'deadline': None,
                             'proposal': False, 'source_ref': record['record_id'] + ' · bản ' + str(record['revision'])})
            for finding in p.get('open_findings', []):
                if finding.get('status') == 'RESOLVED' and self._in_period(finding.get('resolved_at'), ctx['bounds']):
                    rows.append({**base, 'action_kind': 'Khắc phục tồn tại đã ghi nhận', 'action': finding.get('resolution'),
                                 'result': finding.get('text'), 'action_at': finding.get('resolved_at'),
                                 'owner': finding.get('resolved_by'), 'deadline': None, 'proposal': False,
                                 'source_ref': record['record_id'] + ' / ' + text(finding.get('id'))})
        forms = self._forms(ctx)
        for item in ctx['requests']:
            order = item['order']
            if not order:
                continue
            finish = next((r for r in reversed(forms.get(order['id'], [])) if r['stage'] == 'finish'), None)
            if not finish or not self._in_period(finish['payload'].get('completed_at'), ctx['bounds']):
                continue
            p = finish['payload']
            rows.append({**item['row'], 'action_kind': 'Nội dung hoàn tất kỹ thuật đã ghi', 'action': p.get('work_done'),
                         'result': p.get('result'), 'action_at': p.get('completed_at'), 'owner': finish['actor_id'],
                         'deadline': None, 'proposal': False, 'source_ref': finish['id']})
        proposals = {'Thiếu dữ liệu hồ sơ': 'Đề xuất đối chiếu nhãn máy và chứng từ nguồn để bổ sung dữ liệu còn thiếu.',
                     'Công việc đang chờ': 'Đề xuất rà soát nguyên nhân chờ, xác nhận đầu mối và mốc xử lý tiếp theo.',
                     'Tồn tại sau bảo trì': 'Đề xuất đánh giá tồn tại và lập phương án khắc phục theo hồ sơ kỹ thuật.',
                     'Đề nghị hỗ trợ': 'Đề xuất tiếp nhận và phân loại yêu cầu theo thẩm quyền hiện hành.'}
        for issue in self._issue_rows(ctx):
            rows.append({key: value for key, value in {**issue, 'action_kind': 'Đề xuất chưa giao/duyệt',
                         'action': proposals[issue['issue_type']], 'result': issue['issue'], 'action_at': None,
                         'owner': None, 'deadline': None, 'proposal': True}.items()
                         if key not in ('issue_type', 'issue_status', 'issue', 'next_action')})
        rows = matching(rows, ctx['query'])
        proposed = sum(row['proposal'] for row in rows)
        metrics = [metric('recorded', 'Nội dung khắc phục đã ghi trong kỳ', None if ctx['maintenance_reason'] else len(rows) - proposed, 'nội dung',
                          'Hoàn tất kỹ thuật, công việc bảo trì hoặc giải quyết tồn tại có mốc nguồn trong kỳ; không phải số sự cố độc lập.'),
                   metric('proposals', 'Đề xuất từ tồn tại hiện hành', None if ctx['maintenance_reason'] else proposed, 'đề xuất',
                          'Gợi ý dự thảo; chưa có người được giao, thời hạn, phê duyệt hoặc xác minh hiệu lực.')]
        missing = [{'label': 'Hiệu quả cải tiến và CAPA đã nghiệm thu',
                    'reason': 'Cần kế hoạch, người phê duyệt, chỉ tiêu trước/sau và bằng chứng đánh giá hiệu lực.'}]
        if ctx['maintenance_reason']:
            missing.append({'label': 'Khắc phục bảo trì', 'reason': ctx['maintenance_reason']})
        return rows, metrics, missing, [
            'Phần đã ghi nhận chọn theo mốc hoàn tất/khắc phục trong kỳ; phần đề xuất dựa trên tồn tại hiện tại, kể cả trước kỳ.',
            'Nội dung hoàn tất kỹ thuật không tự xác nhận máy đủ điều kiện sử dụng hoặc công việc đã đóng.',
            'Đề xuất chưa giao/duyệt không tạo nhiệm vụ, lịch, phê duyệt hoặc thay đổi hồ sơ.'], \
            BASE_COLUMNS + [('action_kind', 'Loại nội dung'), ('action', 'Khắc phục / đề xuất'), ('result', 'Kết quả / vấn đề nguồn'),
                            ('action_at', 'Mốc ghi nhận'), ('owner', 'Người thực hiện đã ghi'),
                            ('deadline', 'Thời hạn đã giao'), ('source_ref', 'Nguồn')], \
            'Nội dung đã ghi có mốc trong kỳ, tách riêng đề xuất từ tồn tại hiện tại.'
