"""Explicit pending-account provisioning from stable catalog IDs, never name matching.

Previews do not create accounts. Commit creates unusable-password accounts without
identity attestations or grants; activation and verified identity remain separate.
"""
import base64
import hashlib
import io
import json
import re
import sqlite3
import zipfile
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from xml.etree.ElementTree import ParseError, iterparse

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.comments import Comment
from openpyxl.utils.cell import column_index_from_string
from openpyxl.utils.exceptions import InvalidFileException

from .auth import actor, check_write, has_global_permission, validate_username
from .db import audit, connect, js, now
from .registry_schema import fingerprint
from .service import Error, identifier, new_id, required

from .file_limits import MAX_FILE_BYTES as MAX_BYTES
MAX_ROWS = 500
MAX_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
PREVIEW_MINUTES = 30
SHEET_NAME = 'Accounts'
HEADERS = ('person_id', 'username', 'department_id', 'suggested_role', 'suggested_site')
SUGGESTED_ROLES = ('viewer', 'reporter', 'dispatcher', 'technician', 'inspector', 'releaser')
SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS auth_account_bulk_previews (
        id TEXT PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES actors(id),
        revision INTEGER NOT NULL DEFAULT 1, request_json TEXT NOT NULL,
        snapshot_json TEXT NOT NULL, fingerprint TEXT NOT NULL,
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        commit_hash TEXT, result_json TEXT)''',
)


def ensure_schema(conn):
    """Additive and transaction-bound; never rewrite any existing account."""
    from .account_activation import ensure_schema as activation_schema
    activation_schema(conn)
    for statement in SCHEMA:
        conn.execute(statement)


def _authorize(conn, operator):
    actor(conn, operator, 'auth_manage')
    if not has_global_permission(conn, operator, 'auth_manage'):
        raise Error('Cần quyền quản trị tài khoản toàn hệ thống.', 403)


def _has_table(conn, table):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def _identity_accounts(conn):
    result = {}
    for row in conn.execute('SELECT actor_id,person_id FROM actor_identities ORDER BY actor_id'):
        result.setdefault(row['person_id'], []).append(row['actor_id'])
    return result


def _provisioning_accounts(conn):
    if not _has_table(conn, 'auth_account_provisioning'):
        return {}
    return {r['person_id']: r['actor_id'] for r in conn.execute('SELECT actor_id,person_id FROM auth_account_provisioning')}


def _text(value, field, errors, required_value=False, limit=128):
    if value in (None, ''):
        if required_value:
            errors.append(field + ': còn thiếu; cần chọn đúng mã danh mục.')
        return None
    if not isinstance(value, str) or len(value) > limit or any(ord(ch) < 32 for ch in value):
        errors.append(field + ': cần văn bản hợp lệ, tối đa ' + str(limit) + ' ký tự.')
        return None
    if not value.strip():
        errors.append(field + ': không được chỉ gồm khoảng trắng.')
        return None
    # Formulas are never evaluated, even if supplied as text instead of Excel's
    # formula cell type. Do not echo or persist their contents.
    if value.lstrip().startswith('='):
        errors.append(field + ': không chấp nhận công thức.')
        return None
    return value


def _normalize_row(raw, key, number, cell_errors=None):
    if not isinstance(raw, dict) or set(raw) - set(HEADERS):
        raise Error('Mỗi dòng chỉ nhận person_id, username, department_id và các cột gợi ý; không nhận mật khẩu hoặc quyền.')
    errors = list(cell_errors or [])
    data = {field: _text(raw.get(field), field, errors, field in HEADERS[:3],
                         100 if field == 'suggested_site' else 128) for field in HEADERS}
    if data['username'] is not None:
        try:
            validate_username(data['username'])
        except Error:
            errors.append('username: cần 3–64 chữ thường không dấu, chữ số, dấu chấm, gạch dưới hoặc gạch ngang.')
    if data['suggested_role'] is not None and data['suggested_role'] not in SUGGESTED_ROLES:
        errors.append('suggested_role: không thuộc danh sách vai trò gợi ý; không dùng owner_admin, admin hoặc policy_approver.')
    return {'key': key, 'row': number, 'data': data, 'input_errors': errors}


def read_workbook(payload):
    """Read a bounded, values-only workbook; return sanitized rows, never bytes."""
    filename = payload.get('filename')
    if (not isinstance(filename, str) or len(filename) > 180 or not filename.lower().endswith('.xlsx')
            or re.search(r'[\\/:*?"<>|\x00-\x1f]', filename)):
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
    book = None
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if (len(entries) > 1000 or len(set(names)) != len(names)
                    or sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES):
                raise Error('Nội dung giải nén vượt giới hạn an toàn hoặc có mục trùng.', 413)
            xml_nodes = 0
            for entry in entries:
                name = entry.filename.lower()
                if (entry.flag_bits & 1 or 'vbaproject' in name or name.startswith('xl/externallinks/')
                        or name.startswith('/') or '..' in name.split('/')):
                    raise Error('Không nhận workbook có macro, mã hóa, liên kết ngoài hoặc đường dẫn không an toàn.')
                if name.endswith(('.xml', '.rels')):
                    # Cap a single XML part as well as the complete archive. A
                    # tiny compressed file must not inflate an enormous shared
                    # string/style tree before row limits can be checked.
                    if entry.file_size > 8 * 1024 * 1024:
                        raise Error('Một thành phần XML vượt giới hạn an toàn.', 413)
                    raw = archive.read(entry)
                    # XML auto-detects UTF-16/32. A raw ASCII byte scan alone
                    # misses their NUL-separated DOCTYPE/ENTITY declarations.
                    # This value-only template accepts UTF-8 XML exclusively.
                    try:
                        xml_text = raw.decode('utf-8-sig')
                    except UnicodeDecodeError:
                        raise Error('Workbook chỉ nhận XML UTF-8; mở và lưu lại tệp theo mẫu.')
                    declaration = re.match(r"\s*<\?xml\b[^?]*?\bencoding\s*=\s*['\"]([^'\"]+)['\"]", xml_text, re.IGNORECASE)
                    if '\x00' in xml_text or (declaration and declaration[1].lower() not in ('utf-8', 'utf8')):
                        raise Error('Workbook chỉ nhận XML UTF-8; không nhận UTF-16, UTF-32 hoặc mã hóa khác.')
                    if '<!DOCTYPE' in xml_text.upper() or '<!ENTITY' in xml_text.upper():
                        raise Error('Không chấp nhận định nghĩa thực thể XML trong workbook.')
                    worksheet = name.startswith('xl/worksheets/') and name.endswith('.xml')
                    physical_rows, depth = 0, 0
                    # Bound every XML tree, including styles and shared strings,
                    # before openpyxl constructs its in-memory objects.
                    for event, element in iterparse(io.BytesIO(raw), events=('start', 'end')):
                        if event == 'end':
                            depth -= 1
                            element.clear()
                            continue
                        depth += 1
                        xml_nodes += 1
                        if xml_nodes > 50000 or depth > 64:
                            raise Error('Workbook có quá nhiều thành phần XML hoặc cấu trúc quá sâu.', 413)
                        tag = element.tag.rsplit('}', 1)[-1]
                        if worksheet and tag == 'row':
                            physical_rows += 1
                            number = element.get('r', str(physical_rows))
                            if not number.isdigit() or not 1 <= int(number) <= MAX_ROWS + 1 or physical_rows > MAX_ROWS + 1:
                                raise Error('Workbook vượt giới hạn 500 dòng dữ liệu.', 413)
                        if worksheet and tag == 'c':
                            # Inspect actual coordinates before openpyxl can
                            # allocate a giant sparse row from forged dimensions.
                            coordinate = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', element.get('r', ''))
                            if (not coordinate or column_index_from_string(coordinate[1]) > len(HEADERS)
                                    or int(coordinate[2]) > MAX_ROWS + 1):
                                raise Error('Workbook có ô ngoài phạm vi 500 dòng và 5 cột.', 413)
        book = openpyxl.load_workbook(io.BytesIO(content), data_only=False, read_only=True, keep_links=False)
        if book.sheetnames != [SHEET_NAME]:
            raise Error('Cần đúng một sheet Accounts theo mẫu tạo tài khoản.')
        sheet = book[SHEET_NAME]
        if ((sheet.max_row is not None and sheet.max_row > MAX_ROWS + 1)
                or (sheet.max_column is not None and sheet.max_column > len(HEADERS))):
            raise Error('Mỗi tệp tối đa 500 dòng dữ liệu và 5 cột theo mẫu; không nhận cột mật khẩu.', 413)
        # Reset dimensions: the worksheet XML can contain cells beyond a forged
        # small dimension. Stream all real rows, enforcing our own bounds below.
        sheet.reset_dimensions()
        iterator = sheet.iter_rows()
        header_cells = next(iterator, ())
        if len(header_cells) > len(HEADERS) or any(cell.data_type == 'f' for cell in header_cells):
            raise Error('Tiêu đề workbook không đúng mẫu; không nhận cột mật khẩu hoặc công thức.')
        headers = [cell.value for cell in header_cells]
        while headers and headers[-1] is None:
            headers.pop()
        if (headers[:3] != list(HEADERS[:3]) or len(headers) != len(set(str(h) for h in headers))
                or any(header not in HEADERS for header in headers)):
            raise Error('Ba cột đầu cần là person_id, username, department_id; chỉ thêm suggested_role và suggested_site. Không nhận cột mật khẩu.')
        rows = []
        for number, cells in enumerate(iterator, 2):
            if number > MAX_ROWS + 1 or len(cells) > len(HEADERS):
                raise Error('Workbook vượt giới hạn 500 dòng hoặc 5 cột.', 413)
            if any(cell.value is not None for cell in cells[len(headers):]):
                raise Error('Không nhận dữ liệu ngoài cột có tiêu đề theo mẫu.')
            if all(cell.value in (None, '') for cell in cells):
                continue
            raw, errors = {}, []
            for index, header in enumerate(headers):
                cell = cells[index] if index < len(cells) else None
                if cell is not None and cell.data_type == 'f':
                    raw[header] = None
                    errors.append(header + ': không chấp nhận công thức; thay bằng giá trị văn bản.')
                else:
                    raw[header] = cell.value if cell is not None else None
            rows.append(_normalize_row(raw, SHEET_NAME + ':' + str(number), number, errors))
        if not rows:
            raise Error('Workbook chưa có dòng dữ liệu; mẫu tải xuống là mẫu trắng.')
        return {'source': 'excel', 'filename': filename, 'sha256': hashlib.sha256(content).hexdigest(), 'rows': rows}
    except Error:
        raise
    except (ValueError, TypeError, zipfile.BadZipFile, KeyError, OSError, ParseError,
            IndexError, InvalidFileException, OverflowError, SyntaxError, RuntimeError, NotImplementedError, zlib.error):
        raise Error('Không đọc được workbook .xlsx hợp lệ. Kiểm tra tệp rồi xem trước lại.')
    finally:
        if book is not None:
            book.close()


def _request(payload):
    if not isinstance(payload, dict):
        raise Error('Cần dữ liệu JSON cho bản xem trước.')
    allowed = {'source', 'rows', 'filename', 'content_base64', 'operational_ack', 'simulation_ack', 'request_key', 'reason'}
    if set(payload) - allowed:
        raise Error('Bản xem trước chỉ nhận danh sách hoặc Excel theo mẫu; không nhận mật khẩu hay quyền.')
    source = payload.get('source')
    if source == 'excel':
        if 'rows' in payload:
            raise Error('Chỉ chọn một nguồn cho bản xem trước.')
        return read_workbook(payload)
    if source != 'catalog' or 'filename' in payload or 'content_base64' in payload:
        raise Error('Chọn nguồn catalog hoặc excel, không kết hợp hai nguồn.')
    rows = payload.get('rows')
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise Error('Chọn từ 1 đến 500 dòng nhân sự.')
    return {'source': 'catalog', 'rows': [_normalize_row(raw, 'catalog:' + str(index), index)
                                        for index, raw in enumerate(rows, 1)]}


def evaluate(conn, request):
    """Re-evaluable snapshot with explicit IDs, revisions and conflict evidence."""
    catalogs = {row['id']: dict(row) for row in conn.execute('SELECT * FROM catalog_records')}
    identities = _identity_accounts(conn)
    proposals = _provisioning_accounts(conn)
    users = {row['username']: row['actor_id'] for row in conn.execute('SELECT actor_id,username FROM auth_users')}
    people_count = Counter(row['data']['person_id'] for row in request['rows'] if row['data']['person_id'])
    usernames_count = Counter(row['data']['username'] for row in request['rows'] if row['data']['username'])
    result = []
    for original in request['rows']:
        data = original['data']
        errors, conflicts, warnings = list(original['input_errors']), [], []
        row = {'key': original['key'], 'row': original['row'], 'data': data,
               'person_name': None, 'department_name': None, 'person_revision': None,
               'department_revision': None, 'person_department_id': None}
        person, department = catalogs.get(data['person_id']), catalogs.get(data['department_id'])
        if not person or person['kind'] != 'person':
            errors.append('person_id: không tìm thấy đúng mã nhân sự trong danh mục; không đối chiếu bằng họ tên.')
        else:
            row.update(person_name=person['name'], person_revision=person['revision'],
                       person_department_id=person['department_id'])
            if not person['selectable']:
                errors.append('person_id: nhân sự đã ngừng cho phép chọn.')
            if person['department_id'] != data['department_id']:
                errors.append('department_id: không khớp đơn vị của nhân sự trong danh mục hiện tại.')
        if not department or department['kind'] != 'department':
            errors.append('department_id: không tìm thấy đúng mã đơn vị trong danh mục.')
        else:
            row.update(department_name=department['name'], department_revision=department['revision'])
            if not department['selectable']:
                errors.append('department_id: đơn vị đã ngừng cho phép chọn.')
        if data['person_id'] and people_count[data['person_id']] > 1:
            conflicts.append({'type': 'DUPLICATE_PERSON'})
            errors.append('person_id: lặp trong danh sách; mỗi nhân sự chỉ được đề xuất một tài khoản.')
        if data['username'] and usernames_count[data['username']] > 1:
            conflicts.append({'type': 'DUPLICATE_USERNAME'})
            errors.append('username: lặp trong danh sách; cần tự chọn tên duy nhất, không tự thêm hậu tố.')
        if data['username'] in users:
            conflicts.append({'type': 'USERNAME_EXISTS', 'actor_ids': [users[data['username']]]})
            errors.append('username: đã có tài khoản sử dụng; không ghi đè hoặc tự đổi tên.')
        linked = identities.get(data['person_id'], [])
        if linked:
            conflicts.append({'type': 'IDENTITY_EXISTS', 'actor_ids': linked})
            errors.append('person_id: đã liên kết danh tính với tài khoản; cần rà soát riêng, không tạo thêm.')
        if data['person_id'] in proposals:
            conflicts.append({'type': 'PROVISIONING_EXISTS', 'actor_ids': [proposals[data['person_id']]]})
            errors.append('person_id: đã có tài khoản được đề xuất/kích hoạt; không tạo thêm.')
        if data['suggested_role'] or data['suggested_site']:
            warnings.append('Vai trò/cơ sở chỉ là gợi ý, không tạo quyền truy cập khi ghi nhận.')
        row.update(errors=errors, conflicts=conflicts, warnings=warnings,
                   status='CONFLICT' if errors else 'READY', selectable=not errors)
        result.append(row)
    return result


class AccountBulk:
    def __init__(self, db_path):
        self.db_path = db_path

    def catalog(self, operator):
        with connect(self.db_path) as conn:
            _authorize(conn, operator)
            identities, proposals = _identity_accounts(conn), _provisioning_accounts(conn)
            records = [dict(row) for row in conn.execute('SELECT id,kind,name,code,department_id,revision,selectable FROM catalog_records ORDER BY name,id')]
            departments = [{key: row[key] for key in ('id', 'name', 'code', 'revision', 'selectable')}
                           for row in records if row['kind'] == 'department']
            selectable_departments = {row['id'] for row in departments if row['selectable']}
            people = []
            for row in records:
                if row['kind'] != 'person':
                    continue
                people.append({key: row[key] for key in ('id', 'name', 'department_id', 'revision', 'selectable')})
                people[-1].update(account_actor_ids=identities.get(row['id'], []),
                                  provisioning_actor_id=proposals.get(row['id']),
                                  available=bool(row['selectable'] and row['department_id'] in selectable_departments
                                                 and row['id'] not in identities and row['id'] not in proposals))
            return {'people': people, 'departments': departments,
                    'suggested_roles': list(SUGGESTED_ROLES), 'max_rows': MAX_ROWS}

    def template(self, operator):
        with connect(self.db_path) as conn:
            _authorize(conn, operator)
        book = openpyxl.Workbook()
        try:
            sheet = book.active
            sheet.title = SHEET_NAME
            sheet.append(list(HEADERS))
            sheet.freeze_panes = 'A2'
            sheet.auto_filter.ref = 'A1:E1'
            for cell in sheet[1]:
                cell.font = Font(bold=True, color='FFFFFF')
                cell.fill = PatternFill('solid', fgColor='254F73')
                sheet.column_dimensions[cell.column_letter].width = 30
                explanation = ('Chỉ là gợi ý, không cấp quyền.' if cell.value.startswith('suggested_') else
                               'Nhập đúng mã nhân sự/đơn vị đã có hoặc username duy nhất. Không dùng họ tên thay cho mã.')
                cell.comment = Comment(explanation + ' Không nhập mật khẩu hoặc công thức.', 'CMMS')
            output = io.BytesIO()
            book.save(output)
            return output.getvalue()
        finally:
            book.close()

    def preview(self, operator, payload):
        # Reject unauthenticated readers before processing an uploaded workbook.
        with connect(self.db_path) as conn:
            _authorize(conn, operator)
            check_write(conn, payload)
        request = _request(payload)
        with connect(self.db_path) as conn:
            conn.execute('BEGIN IMMEDIATE')
            _authorize(conn, operator)
            check_write(conn, payload)
            ensure_schema(conn)
            rows = evaluate(conn, request)
            preview_id = new_id('ABULK')
            created = now()
            expires = (datetime.now(timezone.utc) + timedelta(minutes=PREVIEW_MINUTES)).isoformat()
            digest = fingerprint({'request': request, 'rows': rows})
            result = {'preview_id': preview_id, 'revision': 1, 'fingerprint': digest,
                      'source': request['source'], 'filename': request.get('filename'),
                      'sha256': request.get('sha256'), 'rows': rows,
                      'counts': {'READY': sum(row['selectable'] for row in rows),
                                 'CONFLICT': sum(not row['selectable'] for row in rows)},
                      'created_at': created, 'expires_at': expires, 'accounts_created': 0,
                      'created_without_grants': True, 'identity_verified': False}
            conn.execute('''INSERT INTO auth_account_bulk_previews
                (id,actor_id,revision,request_json,snapshot_json,fingerprint,created_at,expires_at)
                VALUES(?,?,1,?,?,?,?,?)''', (preview_id, operator, js(request), js(rows), digest, created, expires))
            audit(conn, operator, 'AUTH_BULK_PREVIEW', preview_id, None,
                  {'source': request['source'], 'sha256': request.get('sha256'), 'rows': len(rows),
                   'counts': result['counts'], 'accounts_created': 0})
            return result

    def commit(self, operator, payload):
        if not isinstance(payload, dict):
            raise Error('Cần dữ liệu JSON để ghi nhận tài khoản.')
        allowed = {'preview_id', 'expected_revision', 'expected_fingerprint', 'selected_rows',
                   'reason', 'request_key', 'operational_ack', 'simulation_ack'}
        if set(payload) - allowed:
            raise Error('Chỉ ghi nhận đúng các dòng của bản xem trước; không nhận dữ liệu tài khoản mới hoặc mật khẩu.')
        key = identifier(payload.get('request_key'), 'request_key')
        preview_id = identifier(payload.get('preview_id'), 'preview_id')
        required(payload, 'reason')
        if len(payload['reason']) > 1000:
            raise Error('Lý do tối đa 1.000 ký tự.')
        selected = payload.get('selected_rows')
        if (not isinstance(selected, list) or not selected or len(selected) > MAX_ROWS
                or any(not isinstance(value, str) or len(value) > 128 for value in selected)
                or len(set(selected)) != len(selected)):
            raise Error('Cần chọn tường minh các dòng hợp lệ, không lặp.')
        if type(payload.get('expected_revision')) is not int or payload['expected_revision'] < 1:
            raise Error('Cần phiên bản bản xem trước chính xác.')
        if not isinstance(payload.get('expected_fingerprint'), str) or not re.fullmatch(r'[0-9a-f]{64}', payload['expected_fingerprint']):
            raise Error('Cần dấu kiểm tra chính xác của bản xem trước.')
        selected = sorted(selected)
        digest = fingerprint(['AUTH_BULK_COMMIT', {field: payload[field] for field in
                              ('preview_id', 'expected_revision', 'expected_fingerprint', 'reason')}, selected])
        with connect(self.db_path) as conn:
            conn.execute('BEGIN IMMEDIATE')
            _authorize(conn, operator)
            check_write(conn, payload)
            ensure_schema(conn)
            receipt = conn.execute('SELECT * FROM mutation_receipts WHERE actor_id=? AND request_key=?', (operator, key)).fetchone()
            if receipt:
                if receipt['request_hash'] != digest:
                    raise Error('Mã yêu cầu đã dùng cho nội dung khác; không ghi đè.', 409)
                return json.loads(receipt['result_json'])
            saved = conn.execute('SELECT * FROM auth_account_bulk_previews WHERE id=?', (preview_id,)).fetchone()
            if saved is None:
                raise Error('Không tìm thấy bản xem trước; tạo lại bản xem trước.', 404)
            if saved['actor_id'] != operator:
                raise Error('Bản xem trước thuộc tài khoản khác.', 403)
            if saved['revision'] != payload['expected_revision'] or saved['fingerprint'] != payload['expected_fingerprint']:
                raise Error('Bản xem trước không khớp phiên bản/dấu kiểm tra; xem trước lại.', 409)
            if saved['result_json']:
                if saved['commit_hash'] != digest:
                    raise Error('Bản xem trước đã được ghi nhận với lựa chọn khác; xem trước lại phần còn lại.', 409)
                result = json.loads(saved['result_json'])
            else:
                if datetime.fromisoformat(saved['expires_at']) <= datetime.now(timezone.utc):
                    raise Error('Bản xem trước đã hết hạn; xem trước lại.', 409)
                request = json.loads(saved['request_json'])
                rows = evaluate(conn, request)
                if fingerprint({'request': request, 'rows': rows}) != saved['fingerprint']:
                    raise Error('Danh mục hoặc liên kết tài khoản đã đổi; xem trước lại để kiểm tra xung đột.', 409)
                by_key = {row['key']: row for row in rows}
                if any(value not in by_key or not by_key[value]['selectable'] for value in selected):
                    raise Error('Có dòng lỗi hoặc không thuộc bản xem trước; chỉ chọn dòng hợp lệ.', 409)
                from .account_activation import UNUSABLE_PASSWORD_HASH
                results = []
                try:
                    for row in rows:
                        if row['key'] not in selected:
                            continue
                        data = row['data']
                        aid = new_id('USR')
                        conn.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)', (aid, row['person_name'], 'viewer', None, None))
                        conn.execute('INSERT INTO auth_users(actor_id,username,password_hash,active) VALUES(?,?,?,1)',
                                     (aid, data['username'], UNUSABLE_PASSWORD_HASH))
                        conn.execute('''INSERT INTO auth_account_provisioning
                            (actor_id,person_id,department_id,state,created_at,created_by,activated_at)
                            VALUES(?,?,?,'pending_activation',?,?,NULL)''',
                            (aid, data['person_id'], data['department_id'], now(), operator))
                        item = {'key': row['key'], 'actor_id': aid, 'username': data['username'],
                                'person_id': data['person_id'], 'department_id': data['department_id'],
                                'state': 'pending_activation', 'created_without_grants': True, 'identity_verified': False}
                        audit(conn, operator, 'AUTH_BULK_CREATE_PENDING', aid, None,
                              {**item, 'preview_id': preview_id, 'reason': payload['reason'],
                               'suggested_role': data['suggested_role'], 'suggested_site': data['suggested_site']})
                        results.append(item)
                except sqlite3.IntegrityError:
                    # The surrounding connection rolls the complete batch back.
                    raise Error('Xung đột danh tính hoặc tên đăng nhập; không có dòng nào được ghi nhận, cần xem trước lại.', 409)
                result = {'preview_id': preview_id, 'selected_rows': selected, 'accounts_created': len(results),
                          'results': results, 'created_without_grants': True, 'identity_verified': False}
                conn.execute('UPDATE auth_account_bulk_previews SET commit_hash=?,result_json=? WHERE id=?',
                             (digest, js(result), preview_id))
                audit(conn, operator, 'AUTH_BULK_COMMIT', preview_id, None,
                      {'selected_rows': selected, 'actor_ids': [row['actor_id'] for row in results],
                       'accounts_created': len(results), 'created_without_grants': True,
                       'identity_verified': False, 'reason': payload['reason']})
            conn.execute('INSERT INTO mutation_receipts VALUES(?,?,?,?,?)', (operator, key, digest, js(result), now()))
            return result
