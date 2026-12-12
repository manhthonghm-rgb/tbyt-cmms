"""Explicit, additive catalog import. Source coordinates are replay keys, never person IDs."""
import base64
import hashlib
import io
import json
import re
import unicodedata
import zipfile
from collections import Counter
from datetime import datetime, timezone, timedelta
from xml.etree.ElementTree import ParseError

import openpyxl

from .db import audit, connect, js, now
from .registry_schema import fingerprint, internal_id
from .service import Error, identifier, required

from .file_limits import MAX_FILE_BYTES as MAX_BYTES
MAX_ROWS = 2000
HEADERS = {
    'Don_vi': ['STT', 'Mã đơn vị', 'Tên khoa/phòng/trung tâm hoặc nhóm', 'Loại', 'Nhóm cơ cấu'],
    'Nhan_su': ['STT', 'Họ và tên', 'Chức vụ', 'Mã đơn vị', 'Khoa/phòng/trung tâm hoặc nhóm'],
}
SCHEMA = (
    'CREATE TABLE IF NOT EXISTS catalog_import_previews (id TEXT PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES actors(id), sha256 TEXT NOT NULL, preview_json TEXT NOT NULL, catalog_hash TEXT NOT NULL, created_at TEXT NOT NULL, result_json TEXT)',
    'CREATE TABLE IF NOT EXISTS catalog_import_rows (sha256 TEXT NOT NULL, sheet TEXT NOT NULL, source_row INTEGER NOT NULL, catalog_id TEXT NOT NULL REFERENCES catalog_records(id), source_hash TEXT NOT NULL, PRIMARY KEY(sha256,sheet,source_row))',
)


def ensure_schema(conn):
    # Additive and transaction-bound. Existing catalog, accounts and IDs are untouched.
    for statement in SCHEMA:
        conn.execute(statement)


def catalog_hash(conn):
    return fingerprint([dict(row) for row in conn.execute('SELECT * FROM catalog_records ORDER BY id')])


def name_key(value):
    # Comparison signal only. Never used as an identity or saved over the original text.
    return ' '.join(unicodedata.normalize('NFC', value or '').casefold().split())


def text_cell(cell, cached, errors, label, required_value=False, formula_ok=False):
    value = cell.value
    if cell.data_type == 'f':
        if not formula_ok:
            errors.append(label + ': cần giá trị văn bản, không dùng công thức.')
        value = cached.value
    if value is None:
        if required_value:
            errors.append(label + ': còn thiếu; bổ sung trong Excel rồi xem trước lại.')
        return None
    if not isinstance(value, str) or len(value) > 1000 or any(ord(ch) < 32 and ch not in '\t\n\r' for ch in value):
        errors.append(label + ': cần văn bản tối đa 1.000 ký tự.')
        return None
    if required_value and not value.strip():
        errors.append(label + ': không được rỗng.')
    return value


def read_workbook(payload):
    filename = payload.get('filename')
    if not isinstance(filename, str) or len(filename) > 180 or not filename.lower().endswith('.xlsx') or re.search(r'[\\/:*?"<>|\x00-\x1f]', filename):
        raise Error('Chọn tệp .xlsx có tên hợp lệ.')
    encoded = payload.get('content_base64')
    if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
        raise Error('Tệp Excel tối đa 8 MiB.', 413)
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise Error('Nội dung tệp Excel không hợp lệ.')
    if not content or len(content) > MAX_BYTES:
        raise Error('Tệp Excel rỗng hoặc lớn hơn 8 MiB.', 413)
    formula = cache = None
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 1000 or sum(e.file_size for e in entries) > 32 * 1024 * 1024:
                raise Error('Nội dung giải nén vượt giới hạn an toàn.', 413)
            if any(e.flag_bits & 1 or 'vbaproject' in e.filename.lower() or e.filename.startswith('xl/externalLinks/') for e in entries):
                raise Error('Không nhận workbook có macro, mã hóa hoặc liên kết workbook ngoài.')
        formula = openpyxl.load_workbook(io.BytesIO(content), data_only=False, read_only=True, keep_links=False)
        cache = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True, keep_links=False)
        if not set(HEADERS) <= set(formula.sheetnames):
            raise Error('Cần đủ hai sheet Don_vi và Nhan_su, tiêu đề tại dòng 5.')
        rows = []
        for sheet_name, expected in HEADERS.items():
            source, cached = formula[sheet_name], cache[sheet_name]
            if source.max_row > MAX_ROWS + 5 or source.max_column > 20:
                raise Error('Mỗi sheet tối đa 2.000 dòng dữ liệu và 20 cột.', 413)
            headers = [source.cell(5, col).value for col in range(1, 6)]
            if headers != expected:
                raise Error(sheet_name + ': tiêu đề A5:E5 không đúng mẫu. Cần: ' + ' | '.join(expected))
            for source_cells, cached_cells in zip(source.iter_rows(min_row=6, max_col=5), cached.iter_rows(min_row=6, max_col=5)):
                if all(cell.value in (None, '') for cell in source_cells):
                    continue
                number = source_cells[0].row
                errors, warnings = [], []
                def value(index, label, needed=False, formula_ok=False):
                    return text_cell(source_cells[index], cached_cells[index], errors, label, needed, formula_ok)
                if sheet_name == 'Don_vi':
                    data = {'code': value(1, 'Mã đơn vị', True), 'name': value(2, 'Tên đơn vị', True),
                            'unit_type': value(3, 'Loại', True), 'structure_group': value(4, 'Nhóm cơ cấu', True)}
                    kind = 'department'
                else:
                    data = {'name': value(1, 'Họ và tên', True), 'title': value(2, 'Chức vụ'),
                            'source_department_code': value(3, 'Mã đơn vị', True),
                            'source_department_name': value(4, 'Tên đơn vị', False, True)}
                    kind = 'person'
                    if source_cells[4].data_type == 'f' and cached_cells[4].value is None:
                        warnings.append('Cột tên đơn vị có công thức chưa có giá trị lưu. Liên kết theo mã ở cột D; kiểm tra tên đơn vị được đối chiếu bên dưới.')
                    elif not data['source_department_name']:
                        warnings.append('Thiếu tên đơn vị tham khảo; liên kết theo mã ở cột D.')
                rows.append({'key': sheet_name + ':' + str(number), 'sheet': sheet_name, 'row': number,
                             'kind': kind, 'data': data, 'errors': errors, 'warnings': warnings,
                             'requires_review': False, 'status': 'READY', 'existing_id': None})
        if not rows:
            raise Error('Workbook không có dòng dữ liệu; chưa tạo bản xem trước.')
        return filename, hashlib.sha256(content).hexdigest(), rows
    except Error:
        raise
    except (ValueError, TypeError, zipfile.BadZipFile, KeyError, OSError, ParseError, IndexError):
        raise Error('Không đọc được workbook .xlsx. Mở và lưu lại bằng Excel, rồi thử lại.')
    finally:
        if formula is not None:
            formula.close()
        if cache is not None:
            cache.close()


def evaluate(conn, sha, rows):
    catalogs = [dict(r) for r in conn.execute('SELECT * FROM catalog_records')]
    departments = [r for r in catalogs if r['kind'] == 'department']
    people = [r for r in catalogs if r['kind'] == 'person']
    source_units = [r for r in rows if r['kind'] == 'department']
    counts = Counter(r['data'].get('code') for r in source_units)
    unit_map = {r['data'].get('code'): r for r in source_units if counts[r['data'].get('code')] == 1}
    person_names = Counter(name_key(r['data'].get('name')) for r in rows if r['kind'] == 'person')
    imported = {(r['sheet'], r['source_row']): dict(r) for r in conn.execute('SELECT * FROM catalog_import_rows WHERE sha256=?', (sha,))}
    for row in source_units:
        data, errors = row['data'], row['errors']
        code = data.get('code')
        if code is not None and counts[code] > 1:
            errors.append('Mã đơn vị trùng trong workbook; sửa tất cả dòng trùng trước khi nhập.')
        matches = [r for r in departments if r['code'] == code] if code else []
        if len(matches) > 1:
            errors.append('Mã đơn vị đang trùng trong danh mục; cần xử lý danh mục trước.')
        elif matches:
            existing = matches[0]
            previous = json.loads(existing['data_json'])
            row['existing_id'] = existing['id']
            if not existing['selectable']:
                errors.append('Đơn vị đã ngừng chọn mới; không tự kích hoạt lại.')
            if existing['name'] != data['name']:
                errors.append('Mã đã có nhưng tên đơn vị khác; sửa nguồn hoặc danh mục trước, không ghi đè.')
            for field, label in [('unit_type', 'Loại'), ('structure_group', 'Nhóm cơ cấu')]:
                if previous.get(field) != data.get(field):
                    errors.append(label + ' của mã đã có chưa khớp nguồn. Kiểm tra/cập nhật danh mục riêng trước khi nhập; không ghi đè tự động.')
            row['status'] = 'EXISTING'
    for row in rows:
        data, errors = row['data'], row['errors']
        if row['kind'] == 'person':
            code = data.get('source_department_code')
            unit = unit_map.get(code)
            if unit is None:
                errors.append('Mã đơn vị không có hoặc trùng trong Don_vi; bổ sung/sửa mã nguồn.')
            elif unit['errors']:
                errors.append('Đơn vị liên kết có lỗi ở Don_vi dòng ' + str(unit['row']) + '; xử lý đơn vị trước.')
            else:
                row['unit_key'] = unit['key']
                row['department_name'] = unit['data']['name']
                row['department_id'] = unit['existing_id']
                if data.get('source_department_name') and data['source_department_name'] != unit['data']['name']:
                    errors.append('Tên đơn vị tham khảo không khớp mã ở Don_vi; kiểm tra công thức/tên nguồn.')
            similar = [p for p in people if name_key(p['name']) == name_key(data.get('name'))]
            if data.get('name') and (person_names[name_key(data['name'])] > 1 or similar):
                row['requires_review'] = True
                row['warnings'].append('Họ tên trùng trong tệp hoặc danh mục. Không có mã nhân sự nguồn: chỉ chọn khi đã xác minh đây là một cá nhân/hồ sơ nhân sự riêng; không tự gộp theo họ tên, chức vụ hay STT.')
                row['existing_matches'] = [{'id': p['id'], 'name': p['name'], 'department_id': p['department_id'], 'title': json.loads(p['data_json']).get('title')} for p in similar]
        receipt = imported.get((row['sheet'], row['row']))
        if receipt:
            if receipt['source_hash'] != fingerprint(data):
                errors.append('Dấu vết nguồn không khớp; cần kiểm tra quản trị.')
            row['existing_id'] = receipt['catalog_id']
            row['status'] = 'IMPORTED'
            row['requires_review'] = False
        if errors:
            row['status'] = 'CONFLICT'
    return rows


def preview_import(registry, actor_id, payload):
    if not isinstance(payload, dict):
        raise Error('Dữ liệu xem trước phải là đối tượng.')
    # Reject unauthorized parsing, including malformed or oversized uploads.
    with connect(registry.db_path) as conn:
        registry.cmms.actor(conn, actor_id, 'catalog_edit')
        from .auth import check_write
        check_write(conn, payload)
    filename, sha, rows = read_workbook(payload)
    def preview(conn, actor):
        ensure_schema(conn)
        evaluate(conn, sha, rows)
        pid = internal_id('CIMP')
        result = {'preview_id': pid, 'filename': filename, 'sha256': sha, 'rows': rows,
                  'counts': dict(Counter(r['status'] for r in rows)), 'created_at': now(),
                  'expires_at': (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                  'accounts_created': 0}
        conn.execute('INSERT INTO catalog_import_previews VALUES(?,?,?,?,?,?,NULL)',
                     (pid, actor_id, sha, js(result), catalog_hash(conn), now()))
        audit(conn, actor_id, 'CATALOG_IMPORT_PREVIEW', pid, None, {'sha256': sha, 'rows': len(rows), 'counts': result['counts']})
        return result
    return registry._write(actor_id, 'catalog_edit', 'CATALOG_IMPORT_PREVIEW', payload, preview)


def selection(payload, field, required_selection=False):
    values = payload.get(field, [])
    if not isinstance(values, list) or (required_selection and not values) or any(not isinstance(k, str) for k in values) or len(set(values)) != len(values):
        raise Error('Cần chọn tường minh các dòng hợp lệ, không lặp: ' + field)
    return set(values)


def commit_import(registry, actor_id, payload):
    def commit(conn, actor):
        ensure_schema(conn)
        identifier(payload.get('preview_id'), 'preview_id')
        saved = conn.execute('SELECT * FROM catalog_import_previews WHERE id=?', (payload['preview_id'],)).fetchone()
        if saved is None:
            raise Error('Không tìm thấy bản xem trước; chọn lại tệp.', 404)
        if saved['actor_id'] != actor_id:
            raise Error('Bản xem trước thuộc tài khoản khác.', 403)
        selected = selection(payload, 'selected_keys', True)
        reviewed = selection(payload, 'reviewed_keys')
        if not reviewed <= selected:
            raise Error('Chỉ xác nhận rà soát những dòng đã chọn.')
        required(payload, 'reason')
        if not isinstance(payload['reason'], str) or len(payload['reason']) > 1000:
            raise Error('Lý do nhập tối đa 1.000 ký tự.')
        if saved['result_json']:
            old = json.loads(saved['result_json'])
            if set(old['selected_keys']) != selected or set(old['reviewed_keys']) != reviewed or old['reason'] != payload['reason']:
                raise Error('Bản xem trước đã dùng cho lựa chọn khác. Xem trước lại để nhập phần còn lại.', 409)
            return old
        preview = json.loads(saved['preview_json'])
        if datetime.fromisoformat(preview['expires_at']) < datetime.now(timezone.utc):
            raise Error('Bản xem trước đã hết hạn; xem trước lại tệp.', 409)
        if saved['catalog_hash'] != catalog_hash(conn):
            raise Error('Danh mục đã đổi sau khi xem trước. Xem trước lại để kiểm tra trùng và liên kết.', 409)
        by_key = {r['key']: r for r in preview['rows']}
        if selected - set(by_key):
            raise Error('Có dòng không thuộc bản xem trước.', 409)
        chosen = [r for r in preview['rows'] if r['key'] in selected]
        for row in chosen:
            # Another preview can consume a matching existing department without
            # changing catalog rows/hash. Check the replay ledger under the same
            # write lock before any catalog write rather than leaking a PK error.
            if conn.execute('SELECT 1 FROM catalog_import_rows WHERE sha256=? AND sheet=? AND source_row=?',
                            (saved['sha256'], row['sheet'], row['row'])).fetchone():
                raise Error(row['key'] + ': đã được nhập từ bản xem trước khác. Xem trước lại tệp.', 409)
            if row['errors'] or row['status'] in ('CONFLICT', 'IMPORTED'):
                raise Error(row['key'] + ': dòng lỗi/đã nhập không được nhập lại.', 409)
            if row['requires_review'] and row['key'] not in reviewed:
                raise Error(row['key'] + ': cần xác minh và xác nhận riêng trường hợp trùng họ tên.', 409)
            if row['kind'] == 'person' and not row.get('department_id') and row.get('unit_key') not in selected:
                raise Error(row['key'] + ': cần chọn đơn vị mới tương ứng trong Don_vi trước.', 409)
        unit_ids = {r['key']: r['existing_id'] for r in preview['rows'] if r['kind'] == 'department' and r['existing_id']}
        results = []
        # Source order is explicit: create/link departments before personnel in one transaction.
        for row in sorted(chosen, key=lambda r: (r['kind'] != 'department', r['row'])):
            data = row['data']
            if row['kind'] == 'department' and row['existing_id']:
                result = {'id': row['existing_id'], 'no_op': True}
            else:
                values = data if row['kind'] == 'department' else {'name': data['name'], 'title': data['title'], 'department_id': unit_ids[row['unit_key']]}
                result = registry._save_catalog_record(conn, actor, {'kind': row['kind'], 'data': values,
                    'different_person_ack': row['key'] in reviewed, 'reason': payload['reason']})
            if row['kind'] == 'department':
                unit_ids[row['key']] = result['id']
            conn.execute('INSERT INTO catalog_import_rows VALUES(?,?,?,?,?)',
                (saved['sha256'], row['sheet'], row['row'], result['id'], fingerprint(data)))
            results.append({'key': row['key'], 'kind': row['kind'], **result})
        result = {'preview_id': saved['id'], 'results': results, 'selected_keys': sorted(selected),
                  'reviewed_keys': sorted(reviewed), 'reason': payload['reason'],
                  'applied': sum(not r.get('no_op') for r in results),
                  'no_op': sum(bool(r.get('no_op')) for r in results), 'accounts_created': 0}
        conn.execute('UPDATE catalog_import_previews SET result_json=? WHERE id=?', (js(result), saved['id']))
        audit(conn, actor_id, 'CATALOG_IMPORT_COMMIT', saved['id'], None,
              {'sha256': saved['sha256'], 'selected_keys': sorted(selected), 'catalog_ids': [r['id'] for r in results], 'applied': result['applied'], 'accounts_created': 0})
        return result
    return registry._write(actor_id, 'catalog_edit', 'CATALOG_IMPORT_COMMIT', payload, commit)
