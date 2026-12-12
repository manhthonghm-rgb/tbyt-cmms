"""Signed-contract and device-warranty prototype; explicit fixture-only schema setup."""
from __future__ import annotations

import io
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .auth import active_grants, has_global_permission
from .db import audit, connect, js, now
from .query import page_rows
from .registry import optional_date, optional_text, safe_name
from .registry_schema import internal_id, fingerprint
from .service import Error, required, identifier

TABLES = ('cw_contract_versions', 'cw_warranty_versions', 'cw_contract_documents')
WARRANTY_FIELDS = {'provider', 'starts_on', 'expires_on', 'scope', 'contact', 'source_ref'}
SCHEMA = '''
CREATE TABLE cw_contract_versions (
 contract_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 payload_json TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
 reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(contract_id,revision));
CREATE TABLE cw_warranty_versions (
 warranty_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 device_id TEXT NOT NULL REFERENCES registry_devices(device_id), contract_id TEXT,
 contract_revision INTEGER, payload_json TEXT NOT NULL,
 actor_id TEXT NOT NULL REFERENCES actors(id), reason TEXT NOT NULL, at TEXT NOT NULL,
 PRIMARY KEY(warranty_id,revision),
 FOREIGN KEY(contract_id,contract_revision) REFERENCES cw_contract_versions(contract_id,revision));
CREATE INDEX cw_warranty_device ON cw_warranty_versions(device_id,warranty_id,revision);
CREATE TABLE cw_contract_documents (
 contract_id TEXT NOT NULL, contract_revision INTEGER NOT NULL,
 document_id TEXT NOT NULL REFERENCES asset_documents(id),
 version_id TEXT NOT NULL REFERENCES document_versions(id),
 PRIMARY KEY(contract_id,contract_revision,document_id,version_id),
 FOREIGN KEY(contract_id,contract_revision) REFERENCES cw_contract_versions(contract_id,revision));
'''


def enabled(c):
    present = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'cw_%'")}
    if not set(TABLES) <= present:
        return False
    version = c.execute("SELECT value FROM registry_meta WHERE key='contracts_schema_version'").fetchone()
    return bool(version and version[0] == '1')


def fixture_path_allowed(path):
    path = Path(path).resolve()
    return (path.name == 'cmms.sqlite3' and Path('/tmp').resolve() in path.parent.parents
            and path.parent.name.startswith(('CMMS_OP_FIXTURE_CONTRACTS_', 'CMMS_UI_FIXTURE_CONTRACTS_')))


def initialize_fixture(path):
    """Never a production migration, never called by startup or a request."""
    path = Path(path).resolve()
    if not fixture_path_allowed(path):
        raise Error('Chỉ khởi tạo trong DB giả Hợp đồng & Bảo hành tách biệt', 403)
    with connect(path) as c:
        marker = c.execute("SELECT value FROM registry_meta WHERE key='test_fixture_only'").fetchone()
        if not marker or marker[0] != 'OPERATIONAL_AUTH_FIXTURE_V1':
            raise Error('Thiếu marker DB giả; không tạo schema', 403)
        for row in c.execute('SELECT data_json FROM registry_devices'):
            if not str(json.loads(row[0]).get('device_name', '')).startswith('QA '):
                raise Error('Có dữ liệu ngoài QA; không tạo schema', 403)
        from .contracts_migration import install_schema
        c.execute('BEGIN IMMEDIATE')
        install_schema(c)


def manager(c, actor_id):
    return has_global_permission(c, actor_id, 'asset_edit') and has_global_permission(c, actor_id, 'read')


def is_contract_document(c, document_id):
    return enabled(c) and bool(c.execute('SELECT 1 FROM cw_contract_documents WHERE document_id=? LIMIT 1', (document_id,)).fetchone())


def require_contract_file_access(c, actor_id, write=False):
    permissions = ['files_read', 'finance_read'] + (['files_write'] if write else [])
    if not manager(c, actor_id) or not all(has_global_permission(c, actor_id, p) for p in permissions):
        raise Error('Tệp hợp đồng đầy đủ cần đầu mối có quyền tệp/tài chính toàn phạm vi đang hiệu lực', 403)


def protect_contract_document(c, actor, document, links):
    """Also protect old generic file routes; hiding a link in the new UI is insufficient."""
    if not enabled(c) or not c.execute('SELECT 1 FROM cw_contract_documents WHERE document_id=? LIMIT 1', (document['id'],)).fetchone():
        return
    if not manager(c, actor['id']):
        raise Error('Tệp hợp đồng đầy đủ chỉ dành cho đầu mối quản lý có quyền', 403)
    if not links:
        require_contract_file_access(c, actor['id'])
    if document['classification'] == 'FINANCIAL':
        from .department import scope_device
        for link in links:
            row = c.execute('SELECT data_json FROM registry_devices WHERE device_id=?', (link['device_id'],)).fetchone()
            scope_device(c, actor, json.loads(row[0]), 'finance_read')


def _text(value, name, mandatory=False):
    optional_text(value, name, 2000)
    value = value.strip() if isinstance(value, str) else ''
    if mandatory and not value:
        raise Error('Cần nhập ' + name, 422)
    return value


def _fields(value, base=None, source=''):
    if not isinstance(value, dict) or set(value) - WARRANTY_FIELDS:
        raise Error('Trường bảo hành không hợp lệ', 422)
    out = dict(base or dict.fromkeys(WARRANTY_FIELDS, ''))
    for key, val in value.items():
        out[key] = optional_date(val, key) if key in ('starts_on', 'expires_on') else _text(val, key)
    if not out.get('source_ref'):
        out['source_ref'] = source
    if out.get('starts_on') and out.get('expires_on') and out['expires_on'] < out['starts_on']:
        raise Error('Ngày hết hạn không được trước ngày bắt đầu', 422)
    return out


def warranty_status(fields, today):
    start, end = fields.get('starts_on'), fields.get('expires_on')
    if not start or not end:
        return 'UNKNOWN'
    if today < start:
        return 'NOT_STARTED'
    return 'EXPIRED' if today > end else 'ACTIVE'


class Contracts:
    def __init__(self, registry, clock=None):
        self.r = registry
        self.clock = clock or (lambda: datetime.now(timezone(timedelta(hours=7))).date().isoformat())

    def _ready(self, c):
        if not enabled(c):
            raise Error('Bản thử Hợp đồng & Bảo hành chưa có schema; không tự khởi tạo', 503)

    def _writer(self, c, actor):
        self._ready(c)
        if not manager(c, actor['id']):
            raise Error('Chỉ đầu mối quản lý có quyền toàn phạm vi được nhập/sửa', 403)

    def _contract(self, c, cid):
        row = c.execute('SELECT * FROM cw_contract_versions WHERE contract_id=? ORDER BY revision DESC LIMIT 1', (cid,)).fetchone()
        if not row:
            raise Error('Không tìm thấy hợp đồng', 404)
        return dict(row) | {'data': json.loads(row['payload_json'])}

    def _warranties(self, c):
        return [dict(r) | {'fields': json.loads(r['payload_json'])} for r in c.execute('SELECT w.* FROM cw_warranty_versions w WHERE revision=(SELECT MAX(x.revision) FROM cw_warranty_versions x WHERE x.warranty_id=w.warranty_id) ORDER BY device_id,warranty_id')]

    def _warranty(self, c, wid):
        row = c.execute('SELECT * FROM cw_warranty_versions WHERE warranty_id=? ORDER BY revision DESC LIMIT 1', (wid,)).fetchone()
        if not row:
            raise Error('Không tìm thấy điều khoản bảo hành', 404)
        return dict(row) | {'fields': json.loads(row['payload_json'])}

    def _guard(self, actor_id, ids, observed, write=False):
        with connect(self.r.db_path) as c:
            actor = self.r.cmms.actor(c, actor_id)
            if active_grants(c, actor_id) != observed:
                raise Error('Phạm vi quyền đã thay đổi; tải lại', 403)
            if write:
                self._writer(c, actor)
            expected = set(ids)
            if {raw['device_id'] for raw, _ in self.r._visible_records(c, actor, expected)} != expected:
                raise Error('Phạm vi hồ sơ đã đổi; tải lại', 403)

    def _device_label(self, device):
        x = device['data']
        return {'device_id': device['device_id'], 'device_revision': device['revision'],
                'device_name': x.get('device_name'), 'asset_code': x.get('asset_code'),
                'model': x.get('model'), 'serial_number': x.get('serial_number'),
                'site': x.get('site'), 'department_id': x.get('using_department_id'),
                'quantity': x.get('device_quantity')}

    def _visible(self, c, actor):
        out = {}
        for raw, data in self.r._visible_records(c, actor):
            out[raw['device_id']] = {**dict(raw), 'data': data}
        return out

    def _document(self, c, actor, document_id):
        doc, links = self.r._document_access(c, actor, document_id)
        if doc['classification'] == 'FINANCIAL':
            from .department import scope_device
            for link in links:
                scope_device(c, actor, self.r._device(c, actor, link['device_id'])['data'], 'finance_read')
        return doc, links

    def options(self, actor_id):
        with connect(self.r.db_path) as c:
            c.execute('BEGIN'); actor = self.r.cmms.actor(c, actor_id); self._writer(c, actor)
            observed = active_grants(c, actor_id); devices = self._visible(c, actor)
            can_upload = all(has_global_permission(c, actor_id, p) for p in ('files_read', 'files_write', 'finance_read'))
            rows = [self._device_label(x) for x in devices.values() if x['state'] != 'CANCELLED']
            contracts = [self._contract(c, r[0]) for r in c.execute('SELECT DISTINCT contract_id FROM cw_contract_versions')]
            documents = []
            for row in c.execute('SELECT id FROM asset_documents ORDER BY title,id'):
                try:
                    doc, _ = self._document(c, actor, row[0])
                except Error:
                    continue
                for v in c.execute('SELECT id,revision,file_name FROM document_versions WHERE document_id=? ORDER BY revision DESC', (doc['id'],)):
                    documents.append({'document_id': doc['id'], 'version_id': v['id'], 'title': doc['title'], 'file_name': v['file_name'], 'revision': v['revision']})
        self._guard(actor_id, devices, observed, True)
        return {'devices': rows, 'contracts': [{'id': x['contract_id'], 'number': x['data']['number']} for x in contracts],
                'suppliers': sorted({x['data']['supplier'] for x in contracts}), 'documents': documents,
                'can_upload': can_upload}

    def contract_detail(self, actor_id, cid):
        with connect(self.r.db_path) as c:
            c.execute('BEGIN'); actor = self.r.cmms.actor(c, actor_id); self._writer(c, actor)
            observed = active_grants(c, actor_id); contract = self._contract(c, cid)
            linked = [w for w in self._warranties(c) if w['contract_id'] == cid]
            ids = {w['device_id'] for w in linked}
            for did in ids:
                self.r._device(c, actor, did)
            versions = [{'revision': r['revision'], 'data': json.loads(r['payload_json']), 'reason': r['reason'], 'at': r['at']} for r in c.execute('SELECT * FROM cw_contract_versions WHERE contract_id=? ORDER BY revision', (cid,))]
            documents = [dict(r) for r in c.execute('SELECT document_id,version_id FROM cw_contract_documents WHERE contract_id=? AND contract_revision=?', (cid, contract['revision']))]
        self._guard(actor_id, ids, observed, True)
        return {'id': cid, 'revision': contract['revision'], **contract['data'], 'warranties': [{'id': w['warranty_id'], 'revision': w['revision'], 'device_id': w['device_id'], 'fields': w['fields']} for w in linked], 'versions': versions, 'documents': documents}

    def _list(self, actor_id, filters, kind, unpaged=False):
        filters = filters or {}; today = self.clock()
        first = optional_date(filters.get('expiry_from'), 'expiry_from'); last = optional_date(filters.get('expiry_to'), 'expiry_to')
        if first and last and first > last:
            raise Error('Khoảng ngày hết hạn không hợp lệ', 422)
        if filters.get('tracked') not in (None, '', '0', '1'):
            raise Error('Phạm vi theo dõi bảo hành không hợp lệ', 422)
        if filters.get('status') not in (None, '', 'UNKNOWN', 'NOT_STARTED', 'ACTIVE', 'EXPIRED'):
            raise Error('Trạng thái bảo hành không hợp lệ', 422)
        with connect(self.r.db_path) as c:
            c.execute('BEGIN'); self._ready(c); actor = self.r.cmms.actor(c, actor_id)
            can_manage = manager(c, actor_id); observed = active_grants(c, actor_id)
            if kind == 'contracts':
                self._writer(c, actor)
            devices = self._visible(c, actor); current = self._warranties(c)
            contracts = {r[0]: self._contract(c, r[0]) for r in c.execute('SELECT DISTINCT contract_id FROM cw_contract_versions')}
            departments = {r['id']: r['name'] for r in c.execute("SELECT id,name FROM catalog_records WHERE kind='department'")}
            rows = []
            if kind == 'contracts':
                for cid, con in contracts.items():
                    linked = [w for w in current if w['contract_id'] == cid]
                    ids = {w['device_id'] for w in linked}
                    if not ids <= set(devices):
                        continue
                    rows.append({'id': cid, 'revision': con['revision'], **con['data'], 'device_count': len(ids), 'device_ids': sorted(ids), 'warranty_count': len(linked)})
            else:
                grouped = {}
                for w in current:
                    if w['device_id'] in devices:
                        grouped.setdefault(w['device_id'], []).append(w)
                ids = grouped.keys() if filters.get('tracked') == '1' else devices.keys()
                legacy_by_device = {r['device_id']: (json.loads(r['data_json']).get('warranty_expires_at'), r['source_ref'])
                                    for r in c.execute('''SELECT device_id,data_json,source_ref FROM logbook_supplements
                                        WHERE device_id IN (SELECT value FROM json_each(?))''', (js(list(ids)),))}
                for did in ids:
                    device = devices[did]
                    legacy_text, legacy_source = legacy_by_device.get(did, (None, None))
                    own = grouped.get(did) or [{'warranty_id': ('LEGACY-' if legacy_text else 'NONE-') + did, 'revision': 0, 'device_id': did, 'contract_id': None, 'fields': _fields({})}]
                    for w in own:
                        con = contracts.get(w['contract_id']); fields = w['fields']
                        old_iso = legacy_text if isinstance(legacy_text, str) and len(legacy_text) == 10 else None
                        try:
                            old_iso = optional_date(old_iso, 'legacy')
                        except Error:
                            old_iso = None
                        rows.append({'id': w['warranty_id'], 'revision': w['revision'], **self._device_label(device),
                                     'department_name': departments.get(device['data'].get('using_department_id')),
                                     'contract_id': w['contract_id'] if can_manage else None,
                                     'contract_number': con['data']['number'] if con else None,
                                     'fields': fields, 'status': warranty_status(fields, today),
                                     'legacy_text': legacy_text, 'legacy_source': legacy_source,
                                     'legacy_conflict': bool(old_iso and fields.get('expires_on') and old_iso != fields['expires_on']),
                                     'legacy_needs_review': bool(legacy_text and not old_iso)})
            scoped_total = len(rows); q = str(filters.get('q', '')).casefold()
            if kind == 'contracts':
                rows = [r for r in rows if (not q or q in ' '.join(str(r.get(k) or '') for k in ('number', 'supplier', 'contact')).casefold()) and (not filters.get('supplier') or r['supplier'] == filters['supplier'])]
                rows.sort(key=lambda r: (r['signed_on'], r['number'], r['id']), reverse=True)
            else:
                rows = [r for r in rows if (not q or q in ' '.join(str(r.get(k) or '') for k in ('device_name', 'asset_code', 'serial_number', 'contract_number', 'department_name')) .casefold() or q in ' '.join(str(r['fields'].get(k) or '') for k in ('provider', 'contact', 'scope')).casefold())
                        and (not filters.get('site') or r['site'] == filters['site'])
                        and (not filters.get('department_id') or r['department_id'] == filters['department_id'])
                        and (not filters.get('status') or r['status'] == filters['status'])
                        and (filters.get('linked') not in ('0', '1') or bool(r['contract_number']) == (filters['linked'] == '1'))
                        and (not first or r['fields'].get('expires_on') and r['fields']['expires_on'] >= first)
                        and (not last or r['fields'].get('expires_on') and r['fields']['expires_on'] <= last)]
                rows.sort(key=lambda r: ((r['device_name'] or '').casefold(), r['device_id'], r['id']))
            page = page_rows(rows, filters, None if unpaged else 50)
            result = {**page, 'scoped_total': scoped_total, 'can_manage': can_manage, 'can_export': 'registry_export' in actor['permissions'], 'today': today,
                      'sites': sorted({x['data'].get('site') for x in devices.values() if x['data'].get('site')}),
                      'departments': [{'id': did, 'name': departments.get(did) or did} for did in sorted({x['data'].get('using_department_id') for x in devices.values() if x['data'].get('using_department_id')})],
                      'filtered_device_count': len({r['device_id'] for r in rows}) if kind != 'contracts' else None}
        self._guard(actor_id, devices, observed, kind == 'contracts')
        return result, (set(devices), observed, kind == 'contracts')

    def list(self, actor_id, filters=None, kind='warranties'):
        return self._list(actor_id, filters, kind)[0]

    def history(self, actor_id, wid):
        with connect(self.r.db_path) as c:
            c.execute('BEGIN'); self._ready(c); actor = self.r.cmms.actor(c, actor_id); observed = active_grants(c, actor_id)
            w = self._warranty(c, wid); self.r._device(c, actor, w['device_id'])
            rows = [{'revision': r['revision'], 'fields': json.loads(r['payload_json']), 'reason': r['reason'], 'at': r['at']} for r in c.execute('SELECT * FROM cw_warranty_versions WHERE warranty_id=? ORDER BY revision', (wid,))]
        self._guard(actor_id, [w['device_id']], observed)
        return {'id': wid, 'device_id': w['device_id'], 'versions': rows}

    def _append_warranty(self, c, actor, did, fields, cid=None, crev=None, wid=None, revision=1, reason='Ghi nhận bảo hành'):
        self.r._require_active(self.r._device(c, actor, did)); wid = wid or internal_id('WAR')
        c.execute('INSERT INTO cw_warranty_versions VALUES(?,?,?,?,?,?,?,?,?)', (wid, revision, did, cid, crev, js(fields), actor['id'], reason, now()))
        return wid

    def save_contract(self, actor_id, payload):
        if 'upload' in payload:
            raise Error('Tệp cần gửi cùng nội dung hợp đồng qua luồng lưu tệp', 422)
        return self._save_contract(actor_id, payload)

    def save_file(self, actor_id, payload, stream, length):
        """One receipt/transaction for metadata and file; no independently saved upload."""
        if not self.r.storage:
            raise Error('Storage chưa sẵn sàng', 503)
        if not isinstance(payload, dict) or not isinstance(payload.get('upload'), dict):
            raise Error('Thiếu thông tin tệp hợp đồng', 422)
        meta = payload['upload']
        if (set(meta) != {'file_name', 'bytes', 'sha256'} or type(meta['bytes']) is not int
                or meta['bytes'] != length or not isinstance(meta['sha256'], str)
                or not re.fullmatch(r'[0-9a-f]{64}', meta['sha256'])):
            raise Error('Thông tin tệp không khớp yêu cầu đang gửi', 422)
        safe_name(meta['file_name']); identifier(payload.get('request_key'), 'request_key')
        with connect(self.r.db_path) as c:
            from .auth import check_write
            check_write(c, payload); actor = self.r.cmms.actor(c, actor_id, 'asset_edit')
            self._writer(c, actor); require_contract_file_access(c, actor_id, True)
        if not self.r.storage.request_slots.acquire(timeout=5):
            raise Error('Đang nhận tệp; thử lại sau', 429)
        try:
            stage = self.r.storage.stage(stream, length, meta['file_name'])
            try:
                if stage['source_sha'] != meta['sha256']:
                    raise Error('Tệp khác bản đã chọn; giữ yêu cầu để đối soát', 409)
                # Same validator as the worker. Reject invalid content before a
                # contract is committed; worker still applies the current policy.
                self.r.storage._parse(self.r.storage.path(stage['temp_key']), meta['file_name'])
                return self._save_contract(actor_id, payload, stage)
            finally:
                self.r.storage.discard_unbound(stage['upload_id'])
        finally:
            self.r.storage.request_slots.release()

    def result(self, actor_id, key, payload=None):
        identifier(key, 'request_key')
        with connect(self.r.db_path) as c:
            c.execute('BEGIN'); actor = self.r.cmms.actor(c, actor_id); self._writer(c, actor)
            observed = active_grants(c, actor_id)
            row = c.execute('SELECT result_json,request_hash FROM mutation_receipts WHERE actor_id=? AND request_key=?', (actor_id, key)).fetchone()
            if not row:
                return {'result': None}
            if payload is not None and row['request_hash'] != fingerprint(['CW_CONTRACT_SAVE', payload]):
                raise Error('Receipt thuộc nội dung khác; giữ yêu cầu đang đối soát', 409)
            result = json.loads(row[0]); cid = result.get('id') if isinstance(result, dict) else None
            if not isinstance(cid, str) or not cid.startswith('CTR-'):
                raise Error('Receipt không phải kết quả lưu hợp đồng', 409)
            self._contract(c, cid)
            ids = [w['device_id'] for w in self._warranties(c) if w['contract_id'] == cid]
            if result.get('uploaded'):
                self._document(c, actor, result['uploaded']['document_id'])
        self._guard(actor_id, ids, observed, True)
        return {'result': result}

    def _save_contract(self, actor_id, payload, stage=None):
        def guard(c, actor):
            self._writer(c, actor)
            if stage:
                require_contract_file_access(c, actor_id, True)
            cid = payload.get('contract_id')
            if cid:
                self._contract(c, cid)
                for w in self._warranties(c):
                    if w['contract_id'] == cid:
                        self.r._device(c, actor, w['device_id'])
        def change(c, actor):
            guard(c, actor)
            old = self._contract(c, payload['contract_id']) if payload.get('contract_id') else None
            revision = old['revision'] if old else 0
            if type(payload.get('expected_revision')) is not int or payload['expected_revision'] != revision:
                raise Error('Hợp đồng đã đổi phiên bản; nội dung đang nhập được giữ', 409)
            data = {'number': _text(payload.get('number'), 'số hợp đồng', True), 'signed_on': optional_date(payload.get('signed_on'), 'ngày ký'),
                    'supplier': _text(payload.get('supplier'), 'bên cung cấp', True), 'contact': _text(payload.get('contact'), 'liên hệ')}
            if not data['signed_on']:
                raise Error('Cần nhập ngày ký hợp đồng', 422)
            common = _fields(payload.get('common', {}), source='Hợp đồng ' + data['number'])
            if not common['provider']:
                common['provider'] = data['supplier']
            if not common['contact']:
                common['contact'] = data['contact']
            data['common_template'] = common
            devices = payload.get('devices', []); overrides = payload.get('overrides', {})
            if not isinstance(devices, list) or len(devices) > 1000 or any(not isinstance(x, dict) for x in devices) or len({x.get('device_id') for x in devices}) != len(devices):
                raise Error('Danh sách thiết bị trùng hoặc không hợp lệ', 422)
            if not isinstance(overrides, dict) or set(overrides) - {x.get('device_id') for x in devices}:
                raise Error('Ngoại lệ cần thuộc thiết bị đã chọn', 422)
            cid = old['contract_id'] if old else internal_id('CTR'); new_rev = revision + 1
            selected = []
            existing = {w['device_id'] for w in self._warranties(c) if w['contract_id'] == cid}
            for item in devices:
                device = self.r._device(c, actor, item.get('device_id'))
                if item.get('expected_revision') != device['revision']:
                    raise Error('Thiết bị đã đổi phiên bản; tải lại lựa chọn', 409)
                if device['device_id'] not in existing:
                    selected.append((device['device_id'], _fields(overrides.get(device['device_id'], {}), common)))
            documents = payload.get('documents', [])
            if not isinstance(documents, list) or len(documents) + bool(stage) > 10:
                raise Error('Danh sách tệp không hợp lệ', 422)
            refs = []
            for ref in documents:
                if not isinstance(ref, dict) or set(ref) != {'document_id', 'version_id'}:
                    raise Error('Cần chọn đúng phiên bản tệp đã lưu', 422)
                self._document(c, actor, ref['document_id'])
                if not c.execute('SELECT 1 FROM document_versions WHERE id=? AND document_id=?', (ref['version_id'], ref['document_id'])).fetchone():
                    raise Error('Phiên bản tệp không thuộc tài liệu', 409)
                refs.append((ref['document_id'], ref['version_id']))
            if len(set(refs)) != len(refs):
                raise Error('Tệp liên kết trùng', 422)
            c.execute('INSERT INTO cw_contract_versions VALUES(?,?,?,?,?,?)', (cid, new_rev, js(data), actor['id'], _text(payload.get('reason'), 'lý do') or 'Ghi nhận hợp đồng', now()))
            uploaded = None
            if stage:
                name = payload['upload']['file_name']; _, mime = safe_name(name)
                doc, ver = internal_id('DOC'), internal_id('DOCVER')
                c.execute('INSERT INTO asset_documents VALUES(?,?,?,?,?)', (doc, 'Hợp đồng ' + data['number'], 'FINANCIAL', 1, now()))
                c.execute('INSERT INTO document_versions VALUES(?,?,?,?,?,?,?,?)', (ver, doc, 1, None, name, js({'source_ref': 'Hợp đồng ' + data['number'], 'document_date': data['signed_on']}), actor_id, now()))
                self.r.storage.attach(c, ver, stage, mime, self.r.storage.scope('FINANCIAL', []))
                refs.append((doc, ver))
                uploaded = {'document_id': doc, 'version_id': ver, 'revision': 1, 'sha256': stage['source_sha'], 'bytes': stage['source_bytes'], 'process_status': 'CHECKING'}
            for did, fields in selected:
                self._append_warranty(c, actor, did, fields, cid, new_rev)
            for doc, ver in refs:
                c.execute('INSERT INTO cw_contract_documents VALUES(?,?,?,?)', (cid, new_rev, doc, ver))
            audit(c, actor_id, 'CW_CONTRACT_SAVE', cid, {'revision': revision}, {'revision': new_rev, 'new_warranties': len(selected)})
            return {'id': cid, 'revision': new_rev, 'new_warranties': len(selected), **({'uploaded': uploaded} if uploaded else {})}
        return self.r._write(actor_id, 'asset_edit', 'CW_CONTRACT_SAVE', payload, change, guard)

    def save_warranty(self, actor_id, payload):
        def guard(c, actor):
            self._writer(c, actor); self.r._device(c, actor, payload.get('device_id'))
        def change(c, actor):
            guard(c, actor); device = self.r._device(c, actor, payload.get('device_id'))
            if payload.get('expected_device_revision') != device['revision']:
                raise Error('Thiết bị đã đổi phiên bản', 409)
            cid = payload.get('contract_id') or None; contract = self._contract(c, cid) if cid else None
            fields = _fields(payload.get('fields', {}), source='Hợp đồng ' + contract['data']['number'] if contract else '')
            if not fields.get('source_ref'):
                raise Error('Cần ghi nguồn/căn cứ ghi nhận; không bắt buộc tệp', 422)
            wid = self._append_warranty(c, actor, device['device_id'], fields, cid, contract['revision'] if contract else None)
            audit(c, actor_id, 'CW_WARRANTY_SAVE', wid, None, {'device_id': device['device_id'], 'revision': 1})
            return {'id': wid, 'revision': 1}
        return self.r._write(actor_id, 'asset_edit', 'CW_WARRANTY_SAVE', payload, change, guard)

    def amend(self, actor_id, payload):
        items = payload.get('items')
        if not isinstance(items, list) or not 1 <= len(items) <= 1000 or any(not isinstance(x, dict) for x in items) or len({x.get('id') for x in items}) != len(items):
            raise Error('Chọn các điều khoản khác nhau cần điều chỉnh', 422)
        def guard(c, actor):
            self._writer(c, actor)
            for item in items:
                w = self._warranty(c, item.get('id')); self.r._device(c, actor, w['device_id'])
        def change(c, actor):
            guard(c, actor); changes = []
            for item in items:
                w = self._warranty(c, item.get('id'))
                if type(item.get('expected_revision')) is not int or item['expected_revision'] != w['revision']:
                    raise Error('Bảo hành đã đổi phiên bản; không ghi đè, giữ nội dung đang nhập', 409)
                fields = _fields(payload.get('fields', {}), w['fields'])
                if not fields.get('source_ref'):
                    raise Error('Cần căn cứ điều chỉnh; không bắt buộc tệp', 422)
                changes.append((w, fields))
            for w, fields in changes:
                self._append_warranty(c, actor, w['device_id'], fields, w['contract_id'], w['contract_revision'], w['warranty_id'], w['revision'] + 1, _text(payload.get('reason'), 'lý do') or 'Gia hạn/điều chỉnh')
                audit(c, actor_id, 'CW_WARRANTY_AMEND', w['warranty_id'], {'revision': w['revision']}, {'revision': w['revision'] + 1})
            return {'updated': [{'id': w['warranty_id'], 'revision': w['revision'] + 1} for w, _ in changes]}
        return self.r._write(actor_id, 'asset_edit', 'CW_WARRANTY_AMEND', payload, change, guard)

    def _xlsx(self, rows, kind):
        import openpyxl
        from .composition import check_excel_row,check_excel_rows
        table=[]
        for row in rows:
            if kind == 'contracts':
                values = [row['id'], row['number'], row['signed_on'], row['supplier'], row['device_count']]
            else:
                f = row['fields']; values = [row['id'], row['device_name'], row['asset_code'], row['serial_number'], row['department_name'], row['site'], row['contract_number'], f.get('provider'), f.get('starts_on'), f.get('expires_on'), f.get('scope'), f.get('contact'), f.get('source_ref'), row['legacy_text']]
            values=['' if value is None else str(value) for value in values]
            check_excel_row(values);table.append(values)
        check_excel_rows(len(table))
        workbook = openpyxl.Workbook(); sheet = workbook.active; sheet.title = 'Hợp đồng' if kind == 'contracts' else 'Bảo hành'
        try:
            headers = ['ID', 'Số hợp đồng', 'Ngày ký', 'Bên cung cấp', 'Số thiết bị'] if kind == 'contracts' else ['ID', 'Thiết bị', 'Mã tài sản', 'Serial', 'Khoa', 'Cơ sở', 'Hợp đồng', 'Bên bảo hành', 'Bắt đầu', 'Hết ngày', 'Phạm vi', 'Liên hệ', 'Nguồn', 'Dữ liệu cũ']
            sheet.append(headers)
            for values in table:
                sheet.append([None] * len(values))
                for cell, value in zip(sheet[sheet.max_row], values):
                    cell.value = value; cell.data_type = 's'
            output = io.BytesIO(); workbook.save(output); return output.getvalue()
        finally:workbook.close()

    def export(self, actor_id, filters=None, kind='warranties', fmt='json'):
        filters = {k: v for k, v in (filters or {}).items() if k not in ('offset', 'limit', 'format')}
        result, guard = self._list(actor_id, filters, kind, unpaged=True)
        ids = {did for row in result['rows'] for did in (row['device_ids'] if kind == 'contracts' else [row['device_id']])}
        self._export_guard(actor_id, ids)
        # No page arguments means the shared helper retains all filtered rows.
        payload = {'scope': 'ALL_FILTERED_ROWS', 'kind': kind, 'today': result['today'], 'count': result['total'], 'rows': result['rows']}
        if fmt == 'json':
            content = json.dumps(payload, ensure_ascii=False, indent=2).encode(); mime = 'application/json; charset=utf-8'
        elif fmt == 'xlsx':
            content = self._xlsx(result['rows'], kind); mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        else:
            raise Error('Chỉ hỗ trợ JSON hoặc Excel', 422)
        self._guard(actor_id, *guard[:2], write=guard[2])
        self._export_guard(actor_id, ids)
        return content, mime

    def _export_guard(self, actor_id, ids):
        from .department import scope_device
        with connect(self.r.db_path) as c:
            actor = self.r.cmms.actor(c, actor_id, 'registry_export')
            for did in ids:
                scope_device(c, actor, self.r._device(c, actor, did)['data'], 'registry_export')
