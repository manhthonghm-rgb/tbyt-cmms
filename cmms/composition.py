"""Versioned system components share the root identity, permissions and evidence."""
import json
import re
from decimal import Decimal, InvalidOperation
from math import isfinite
from openpyxl.xml.constants import MAX_ROW
from .registry_schema import internal_id
from .service import Error, identifier

TEXT_FIELDS = {'name', 'model', 'manufacturer', 'country_of_origin', 'unit', 'source_ref', 'change_reason', 'quantity_reconciliation_ref'}
FIELDS = TEXT_FIELDS | {'component_id', 'quantity', 'quantity_raw', 'serials', 'verification_status', 'active'}


def validate(items, previous=()):
    if not isinstance(items, list):raise Error('Cấu thành cần danh sách; không nhận NULL', 422)
    old = {c['component_id']: c for c in previous}
    result, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) - FIELDS:
            raise Error('Thành phần có trường không hợp lệ; không nhập mã tài sản/BHXH', 422)
        c = dict(item)
        cid = c.get('component_id')
        if cid is not None:
            identifier(cid, 'component_id')
            if cid not in old:raise Error('Thành phần không thuộc hồ sơ này', 409)
            c={**old[cid],**c}
        else:cid = internal_id('CMP')
        if cid in seen:raise Error('Trùng định danh thành phần', 409)
        seen.add(cid);c['component_id'] = cid
        for field in TEXT_FIELDS:
            value = c.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > 10000):
                raise Error('Trường thành phần phải là chuỗi nguyên văn: ' + field, 422)
            c.setdefault(field,None)
        if not isinstance(c.get('name'), str) or not c['name'].strip():raise Error('Thiếu tên thành phần', 422)
        quantity = c.get('quantity')
        if quantity is not None and (type(quantity) is not int or quantity < 1):
            raise Error('Số lượng thành phần cần số nguyên dương hoặc chưa xác nhận', 422)
        raw = c.get('quantity_raw')
        if raw is not None and (type(raw) not in (str, int, float) or isinstance(raw, float) and not isfinite(raw)):
            raise Error('Số lượng nguồn cần chuỗi/số nguyên văn hữu hạn', 422)
        serials = c.get('serials', [])
        if not isinstance(serials, list) or any(not isinstance(s, str) or len(s) > 10000 for s in serials):
            raise Error('Serial cần danh sách chuỗi nguyên văn', 422)
        c['serials'] = serials
        status = c.get('verification_status', 'PENDING')
        if status not in ('PENDING', 'VERIFIED'):raise Error('Trạng thái đối soát không hợp lệ', 422)
        active = c.get('active', True)
        if type(active) is not bool:raise Error('Trạng thái thành phần cần boolean', 422)
        if not active and not (c.get('change_reason') or '').strip():raise Error('Ngừng thành phần cần lý do', 422)
        if cid in old:
            former = old[cid]
            if former.get('active', True) is False and active:raise Error('Không tái dùng thành phần đã ngừng', 409)
            evidence_fields = TEXT_FIELDS - {'change_reason'} | {'quantity', 'quantity_raw', 'serials'}
            if any(c.get(k) != former.get(k) for k in evidence_fields):status = 'PENDING'
        c.update(verification_status=status, active=active)
        result.append(c)
    if set(old) - seen:raise Error('Không xóa thành phần; ghi ngừng theo dõi với lý do', 409)
    return result


def problems(data):
    if data.get('record_kind') != 'SYSTEM':return []
    result = []
    if not isinstance(data.get('composition_source_ref'), str) or not data['composition_source_ref'].strip():
        result.append('Thiếu căn cứ quan hệ hệ thống–thành phần')
    active = [c for c in data.get('components', []) if c.get('active') is True]
    if not active:result.append('Chưa có thành phần hiện hành được ghi nhận')
    for c in active:
        if (c.get('verification_status') != 'VERIFIED' or c.get('quantity') is None
                or not isinstance(c.get('source_ref'), str) or not c['source_ref'].strip()
                or not isinstance(c.get('unit'), str) or not c['unit'].strip()):
            result.append('Thành phần chưa đủ nguồn/số lượng/đối soát: ' + c['name'])
        try:
            raw = Decimal(str(c.get('quantity_raw')).strip())
            consistent = raw.is_finite() and raw == c.get('quantity')
        except (InvalidOperation, TypeError):consistent = False
        if not consistent and not (c.get('quantity_reconciliation_ref') or '').strip():
            result.append('Số lượng nguồn thiếu/mâu thuẫn cần căn cứ đối soát: ' + c['name'])
        if c.get('quantity') is not None and len(c.get('serials', [])) > c['quantity']:
            result.append('Số serial vượt số lượng khai báo: ' + c['name'])
    return result


def scope(data, ids):
    if data.get('record_kind') != 'SYSTEM' or problems(data):raise Error('Cấu thành chưa đủ căn cứ', 409)
    if not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        raise Error('Cần chọn thành phần rõ ràng, không trùng', 422)
    by_id = {c['component_id']: c for c in data['components'] if c['active']}
    if any(cid not in by_id for cid in ids):raise Error('Thành phần không hiện hành trong hệ thống', 409)
    return [by_id[cid] for cid in ids]


def search_text(data):
    return ' '.join(str(c.get(k) or '') for c in data.get('components') or []
                    for k in ('name', 'model', 'serials'))


def operation(data, selection, revision):
    if data.get('record_kind') != 'SYSTEM':
        if selection is not None:raise Error('Phạm vi thành phần chỉ dùng cho hệ thống', 422)
        return None
    if not isinstance(selection, dict) or set(selection) != {'kind', 'component_ids'}:
        raise Error('Chọn rõ toàn hệ thống hoặc các dòng thành phần theo nguồn', 422)
    kind, ids = selection['kind'], selection['component_ids']
    if kind == 'SYSTEM':
        if ids != []:raise Error('Toàn hệ thống không kèm danh sách thành phần', 422)
        if problems(data):raise Error('Cấu thành chưa đủ căn cứ', 409)
        selected = [c for c in data['components'] if c['active']]
    elif kind == 'COMPONENTS':selected = scope(data, ids)
    else:raise Error('Phạm vi công việc không hợp lệ', 422)
    return {'kind':kind, 'component_ids':[c['component_id'] for c in selected],
            'registry_revision':revision, 'composition_source_ref':data.get('composition_source_ref'), 'components':selected}


def request_scope(conn, request_id):
    """A technician may clarify a missing report scope at initial acceptance."""
    row=conn.execute("""SELECT json_extract(payload_json,'$.composition_scope_snapshot')
        FROM repair_forms WHERE request_id=? AND stage IN ('report','accept')
        AND json_type(payload_json,'$.composition_scope_snapshot')='object'
        ORDER BY rowid DESC LIMIT 1""",(request_id,)).fetchone()
    return json.loads(row[0]) if row else None


def current_scope(data, snapshot):
    """Evidence covers the captured configuration only; edits require reconciliation."""
    if data.get('record_kind') != 'SYSTEM':return True
    if not isinstance(snapshot, dict) or problems(data):return False
    if snapshot.get('composition_source_ref') != data.get('composition_source_ref'):return False
    by_id = {c['component_id']:c for c in data.get('components', []) if c['active']}
    captured = snapshot.get('components', [])
    if not captured or any(by_id.get(c['component_id']) != c for c in captured):return False
    return snapshot.get('kind') != 'SYSTEM' or set(snapshot.get('component_ids', [])) == set(by_id)


EXCEL_FIELDS = ['component_id', 'name', 'model', 'manufacturer', 'country_of_origin', 'unit',
                'quantity', 'quantity_raw', 'source_ref', 'quantity_reconciliation_ref',
                'verification_status', 'active', 'change_reason']


def workbook_rows(book, root_sheet, header_row):
    if 'Thanh_phan' not in book.sheetnames:
        if 'Serial_thanh_phan' in book.sheetnames and book['Serial_thanh_phan'].max_row>1:raise Error('Serial thiếu bảng thành phần liên kết; cần đối soát',422)
        return {}
    sheet = book['Thanh_phan']
    if sheet.max_row > 100000 or sheet.max_column > 30:raise Error('Bảng thành phần vượt giới hạn', 413)
    headers = [c.value for c in sheet[1]]
    allowed = set(EXCEL_FIELDS) | {'device_id', 'system_row', 'quantity_raw_json'}
    if (len(set(h for h in headers if h)) != len([h for h in headers if h])
            or set(h for h in headers if h) - allowed
            or not {'system_row','name'} <= set(headers)):
        raise Error('Tiêu đề bảng Thanh_phan không hợp lệ; không nhận mã tài sản/BHXH', 422)
    root_headers = [c.value for c in root_sheet[header_row]]
    id_col = root_headers.index('device_id') + 1 if 'device_id' in root_headers else None
    result, by_row = {}, {}
    for cells in sheet.iter_rows(min_row=2):
        row = dict(zip(headers, ['' if c.value is None and c.data_type in ('s','inlineStr') else c.value for c in cells]))
        if not any(v is not None for v in row.values()):continue
        parent = row.get('system_row')
        if type(parent) is not int or not header_row < parent <= root_sheet.max_row:
            raise Error('Thành phần thiếu dòng hệ thống rõ ràng trong cùng workbook', 422)
        root_id = root_sheet.cell(parent,id_col).value if id_col else None
        if row.get('device_id') != root_id:raise Error('device_id thành phần không khớp dòng hệ thống', 409)
        if any(c.data_type == 'f' for c in cells):raise Error('Thành phần có công thức chưa xác minh; giữ nguồn để đối soát', 422)
        item = {k:row[k] for k in EXCEL_FIELDS if k in row}
        if item.get('component_id') is None:item.pop('component_id',None)
        if row.get('quantity_raw_json') is not None:
            try:raw = json.loads(row['quantity_raw_json'])
            except (ValueError,TypeError):raise Error('Số lượng nguồn JSON không hợp lệ', 422)
            if str(raw) != str(item.get('quantity_raw')):raise Error('Hai giá trị số lượng nguồn mâu thuẫn', 422)
            item['quantity_raw'] = raw
        if 'active' not in item or item['active'] is None:item['active'] = True
        if item.get('verification_status') is None:item.pop('verification_status',None)
        if 'Serial_thanh_phan' in book.sheetnames:item['serials'] = []
        result.setdefault(parent, []).append(item);by_row[cells[0].row] = item
    if 'Serial_thanh_phan' in book.sheetnames:
        serial_sheet = book['Serial_thanh_phan']
        if serial_sheet.max_row > 200000 or serial_sheet.max_column != 3:
            raise Error('Bảng serial vượt giới hạn hoặc sai cột', 413)
        if [c.value for c in serial_sheet[1]] != ['component_row','serial_index','serial']:
            raise Error('Tiêu đề bảng serial không hợp lệ', 422)
        for cells in serial_sheet.iter_rows(min_row=2):
            rid, index, serial = [c.value for c in cells]
            if rid is None and index is None and serial is None:continue
            if type(rid) is not int or rid not in by_row or type(index) is not int or index != len(by_row[rid]['serials']) + 1:
                raise Error('Serial không có dòng thành phần hoặc thứ tự rõ ràng', 422)
            if any(c.data_type == 'f' for c in cells) or serial is not None and not isinstance(serial,str):
                raise Error('Serial cần Text nguyên văn, không dùng công thức', 422)
            by_row[rid]['serials'].append(serial if serial is not None else '')
    return result


def check_excel_rows(count):
    # Every data sheet also needs its header row.
    if count+1>MAX_ROW:raise Error('Excel vượt giới hạn số dòng; xuất JSON để giữ đủ dữ liệu',413)


def check_excel_row(values):
    for value in values:
        if (isinstance(value,str) and (len(value)>32767 or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]',value))
                or type(value) is int and abs(value)>999999999999999):
            raise Error('Excel không thể giữ nguyên vẹn dữ liệu ô; xuất JSON để đối soát',413)


def append_text_row(sheet, values):
    from openpyxl.cell import WriteOnlyCell
    values=list(values)
    check_excel_row(values)
    cells=[]
    for value in values:
        if isinstance(value,str):
            cell=WriteOnlyCell(sheet,value=value)
            cell.data_type='s';cell.number_format='@'
            cells.append(cell)
        else:cells.append(value)
    sheet.append(cells)


def excel_component_rows(values):
    keys=['device_id','system_row',*EXCEL_FIELDS,'quantity_raw_json']
    component_count=serial_count=0
    for root_row,root in enumerate(values,2):
        for c in root.get('components') or []:
            component_count+=1;serial_count+=len(c.get('serials',[]))
            check_excel_rows(component_count);check_excel_rows(serial_count)
            item={'device_id':root['device_id'],'system_row':root_row,**c,
                  'quantity_raw_json':json.dumps(c.get('quantity_raw'),ensure_ascii=False)}
            if type(item.get('quantity_raw')) in (int,float):item['quantity_raw']=str(item['quantity_raw'])
            cells=[item.get(k) for k in keys]
            check_excel_row(cells)
            yield cells,c.get('serials',[])


def export_workbook(book, values):
    from openpyxl.utils import get_column_letter
    sheet = book.create_sheet('Thanh_phan')
    keys = ['device_id','system_row',*EXCEL_FIELDS,'quantity_raw_json']
    serial = book.create_sheet('Serial_thanh_phan')
    for tab,width in ((sheet,len(keys)),(serial,3)):
        tab.freeze_panes='A2'
        for index in range(1,width+1):tab.column_dimensions[get_column_letter(index)].width=24
    append_text_row(sheet,keys);append_text_row(serial,['component_row','serial_index','serial'])
    component_row=serial_row=1
    for cells,serials in excel_component_rows(values):
        append_text_row(sheet,cells);component_row+=1
        for index,value in enumerate(serials,1):
            append_text_row(serial,[component_row,index,value]);serial_row+=1
    sheet.auto_filter.ref=f'A1:{get_column_letter(len(keys))}{component_row}'
    serial.auto_filter.ref=f'A1:C{serial_row}'


def install(c):
    # Older binaries cannot safely write system records or their workflows.
    for table in ('registry_devices','registry_versions'):
        for action in ('INSERT','UPDATE'):
            condition="json_extract(NEW.data_json,'$.record_kind')='SYSTEM'"
            if table=='registry_devices' and action=='UPDATE':condition += " OR json_extract(OLD.data_json,'$.record_kind')='SYSTEM'"
            c.execute(f"CREATE TRIGGER IF NOT EXISTS system_writer_{table}_{action.lower()} BEFORE {action} ON {table} WHEN {condition} BEGIN SELECT CASE WHEN system_asset_writer()<>1 THEN RAISE(ABORT,'system asset writer required') END; END")
    for table, key in (('assets','id'),('requests','asset_id'),('work_orders','asset_id')):
        for action in ('INSERT','UPDATE'):
            c.execute(f"CREATE TRIGGER IF NOT EXISTS system_writer_{table}_{action.lower()} BEFORE {action} ON {table} WHEN EXISTS(SELECT 1 FROM registry_devices WHERE legacy_asset_id=NEW.{key} AND json_extract(data_json,'$.record_kind')='SYSTEM') BEGIN SELECT CASE WHEN system_asset_writer()<>1 THEN RAISE(ABORT,'system asset writer required') END; END")
    for table in ('certification_records','certification_confirmations','maintenance_revisions','maintenance_readings','registry_links','department_events'):
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():continue
        for action in ('INSERT','UPDATE'):
            c.execute(f"CREATE TRIGGER IF NOT EXISTS system_writer_{table}_{action.lower()} BEFORE {action} ON {table} WHEN EXISTS(SELECT 1 FROM registry_devices WHERE device_id=NEW.device_id AND json_extract(data_json,'$.record_kind')='SYSTEM') BEGIN SELECT CASE WHEN system_asset_writer()<>1 THEN RAISE(ABORT,'system asset writer required') END; END")
