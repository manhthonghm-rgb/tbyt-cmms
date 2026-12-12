"""Excel projections for scoped list views. Columns are explicitly selected."""
import io
import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

from .composition import append_text_row, check_excel_row, check_excel_rows
from .db import connect
from .department import enabled as department_enabled, scope_devices
from .service import Error

MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
VIETNAM = timezone(timedelta(hours=7))

DEVICE = (
    ('Mã tài sản', 'data.asset_code'), ('Mã BHXH', 'data.bhxh_code'), ('Thiết bị', 'data.device_name'),
    ('Model', 'data.model'), ('Serial', 'data.serial_number'), ('Cơ sở', 'data.site'),
)

COLUMNS = {
    'bao-hong-sua-chua': (
        ('Mã phiếu', 'request.id'), ('Mã lệnh', 'order.id'), ('Mã tài sản', 'asset.asset_code'),
        ('Mã BHXH', 'asset.bhxh_code'), ('Thiết bị', 'asset.name'), ('Model', 'asset.model'),
        ('Serial', 'asset.serial'), ('Cơ sở', 'asset.site'), ('Khoa sử dụng', 'asset.using_department_name'),
        ('Hiện tượng', 'request.symptom'), ('Trạng thái phiếu', 'request.status'),
        ('Trạng thái lệnh', 'order.status'), ('Người phụ trách', 'assignee_label'),
        ('Ngày ghi phiếu (UTC+7)', 'request.created_at'),
    ),
    'viec-nhom': (
        ('Mã phiếu', 'request_id'), ('Mã lệnh', 'wo_id'), ('Thiết bị', 'device_name'),
        ('Khoa', 'department_name'), ('Hiện tượng', 'symptom'), ('Người chủ trì', 'lead_name'),
        ('Trạng thái phiếu', 'request_status'), ('Trạng thái lệnh', 'wo_status'),
        ('Ngày giao (UTC+7)', 'assigned_at'), ('Vướng mắc', 'exception'),
    ),
    'bao-tri-bao-duong': (
        ('Mã lần thực hiện', 'record_id'), *[(heading, 'device_snapshot.'+key) for heading, key in DEVICE],
        ('Công việc', 'payload.planned_work'), ('Người phụ trách', 'presentation.fields.assignee_id'),
        ('Đơn vị thực hiện', 'payload.performer_unit'), ('Hạn hoàn thành', 'payload.due_on'),
        ('Ngày hoàn thành', 'payload.completed_on'), ('Ngày kỳ tiếp theo', 'payload.next_schedule.due_on'),
        ('Giờ chạy kỳ tiếp theo', 'payload.next_schedule.due_hours'),
        ('Số lượt kỳ tiếp theo', 'payload.next_schedule.due_cycles'),
        ('Trạng thái công việc', 'payload.status'), ('Kiểm tra', 'state.check'),
        ('Quyết định sử dụng lại', 'state.release'),
    ),
    'kiem-dinh-kiem-thu': (
        *DEVICE, ('Khoa sử dụng', 'using_department_name'), ('Trạng thái', 'label'),
        ('Hạn gần nhất', 'recorded_expiry'), ('Nhóm kiểm định', 'inspection_groups'),
    ),
    'kho-cho-thanh-ly': (
        *DEVICE, ('Khoa sử dụng', 'filter_details.using_department_id.label'),
        ('Tình trạng kỹ thuật', 'lifecycle.technical'), ('Vị trí bảo quản', 'lifecycle.custody_location'),
        ('Người / đơn vị bảo quản', 'lifecycle.custodian'),
    ),
    'tai-san-da-thanh-ly': (
        *DEVICE, ('Khoa sử dụng', 'filter_details.using_department_id.label'),
        ('Quyết định', 'lifecycle.decision_ref'), ('Bàn giao', 'lifecycle.handover_ref'),
        ('Ghi giảm', 'lifecycle.accounting_ref'),
    ),
    'danh-muc-so-ly-lich': (
        *DEVICE, ('Vị trí', 'data.device_location'), ('Khoa sử dụng', 'filter_details.using_department_id.label'),
        ('Tình trạng ghi nhận', 'filter_details.operating_condition.label'), ('Trạng thái hồ sơ', 'state'),
    ),
    'ho-so-lien-thong': (
        *DEVICE, ('Đối soát nguồn', 'source_review.status'), ('Liên kết khoa', 'department_link.status'),
        ('Ghi nhận tại khoa', 'department_state.group_label'),
    ),
    'don-vi-nhan-su': (
        ('Loại', 'kind'), ('Mã', 'code'), ('ID', 'id'), ('Tên', 'name'), ('Chức danh', 'data.title'),
        ('Đơn vị', 'department_name'), ('Loại đơn vị', 'data.unit_type'), ('Nhóm cơ cấu', 'data.structure_group'),
        ('Ngày hiệu lực', 'data.effective_at'), ('Cho phép chọn', 'selectable'),
    ),
    'nhat-ky-thao-tac': (
        ('Số thứ tự', 'seq'), ('Thời điểm (UTC+7)', 'at'), ('Tài khoản', 'actor_id'),
        ('Thao tác', 'action'), ('Định danh đối tượng', 'entity_id'),
    ),
    'tong-quan': (
        ('Mã tài sản', 'code'), ('Thiết bị', 'name'), ('Cơ sở', 'site'),
        ('Khoa sử dụng', 'department'), ('Mã phiếu', 'request_id'), ('Mã lần thực hiện', 'record_id'),
        ('Trạng thái', 'status'), ('Nội dung', 'description'), ('Hạn', 'due_on'),
    ),
    'doi-tuong-kiem-dinh': (
        ('Mã theo dõi', 'code'), ('Tên', 'name'), ('Cơ sở', 'site'), ('Mã đơn vị', 'department_id'),
        ('Nhóm', 'group_id'), ('Loại theo dõi', 'inspection_type'), ('Model', 'model'), ('Serial', 'serial'),
    ),
}
DATE_FIELDS = {'due_on', 'completed_on', 'nearest_expiry', 'recorded_expiry', 'effective_at'}
TIME_FIELDS = {'assigned_at', 'created_at', 'at', 'recorded_at'}
SUPPORT = (
    ('Mã đề nghị', 'id'), ('Mã tài sản', 'asset_code'), ('Thiết bị', 'device_name'), ('Cơ sở', 'site'),
    ('Khoa', 'department_id'), ('Trạng thái', 'status'), ('Nội dung', 'description'),
    ('Thời điểm ghi (UTC+7)', 'recorded_at'),
)

def inspection_fold(value):
    return re.sub(r'[\u0300-\u036f]', '', unicodedata.normalize('NFD',value.lower())).replace('đ','d')


def monthly_sheet(report):
    columns = (*DEVICE, ('Khoa', 'department'), *((day, 'days.'+day) for day in report['dates']))
    rows = [{'data': row['data'], 'department': report['department']['name'],
             'days': {cell['date']: cell['label'] for cell in row['cells'] if cell['code']}}
            for row in report['rows']]
    return columns, rows


def cell_value(row, path):
    for key in path.split('.'):
        if row is None:
            return None
        row = row.get(key)
    if isinstance(row, list):
        return ', '.join(row)
    if isinstance(row, str):
        try:
            if key in DATE_FIELDS:
                return date.fromisoformat(row)
            if key in TIME_FIELDS:
                instant = datetime.fromisoformat(row)
                if instant.tzinfo is None:
                    instant = instant.replace(tzinfo=timezone.utc)
                return instant.astimezone(VIETNAM).replace(tzinfo=None)
        except (ValueError, OverflowError):
            return row
    return row


def workbook(columns, rows, title='Danh sách', additional=()):
    import openpyxl

    tables = ((title, columns, rows), *additional)
    def values(columns, row):
        return [cell_value(row, key) for _, key in columns]
    for _, columns, rows in tables:
        check_excel_rows(len(rows))
        for row in rows:
            check_excel_row(values(columns, row))
    book = openpyxl.Workbook(write_only=True)
    try:
        for title, columns, rows in tables:
            sheet = book.create_sheet(title)
            sheet.freeze_panes = 'A2'
            sheet.auto_filter.ref = f'A1:{openpyxl.utils.get_column_letter(len(columns))}{len(rows)+1}'
            sheet.append([heading for heading, _ in columns])
            for row in rows:
                append_text_row(sheet, values(columns, row))
        with io.BytesIO() as buffer:
            book.save(buffer)
            return buffer.getvalue()
    finally:
        book.close()


def check_scope(service, actor_id, permission, *, device_ids=(), asset_ids=(), scopes=(), department_export=False):
    """Check current scopes after serialization, including records moved since projection."""
    with connect(service.db_path) as conn:
        conn.execute('BEGIN')
        actor = service.actor(conn, actor_id, permission)
        data = list(scopes)
        ids = sorted(set(device_ids))
        for start in range(0, len(ids), 500):
            chunk = ids[start:start+500]
            current = [json.loads(r[0]) for r in conn.execute(
                'SELECT data_json FROM registry_devices WHERE device_id IN ('+','.join('?' for _ in chunk)+')', chunk)]
            if len(current) != len(chunk):
                raise Error('Phạm vi hồ sơ đã đổi; tải lại', 409)
            data.extend(current)
        if actor['site'] and any(row.get('site') != actor['site'] for row in data):
            raise Error('Tài sản ngoài phạm vi cơ sở được cấp', 403)
        scope_devices(conn, actor, data)
        scope_devices(conn, actor, data, permission)
        if department_export and department_enabled(conn):
            scope_devices(conn, actor, data, 'department_export')
        for aid in set(asset_ids):
            service.asset(conn, actor, aid, permission=permission)
