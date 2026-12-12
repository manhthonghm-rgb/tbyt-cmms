"""Scoped department projection only; no event payloads, personnel or finance."""
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import openpyxl

from .service import Error
from .composition import check_excel_row,check_excel_rows

HEADERS=('Mã hồ sơ','Mã tài sản','Mã BHXH','Tên thiết bị','Model','Serial',
         'Đơn vị sử dụng','Cơ sở','Vị trí','Tình trạng tại khoa',
         'Điều kiện ghi trong hồ sơ tài sản','Thời điểm quan sát gần nhất',
         'Mã quan sát','Thời điểm sự việc nguồn gần nhất','Thời điểm ghi nhận nguồn',
         'Mã nguồn ghi nhận','Loại ghi nhận nguồn','Ngày theo dõi','Thời điểm xem lịch sử',
         'Múi giờ xuất','Thiếu cập nhật trong ngày','Trạng thái hồ sơ tài sản',
         'Chờ đối soát liên kết tài sản','Hồ sơ kiểm định','Có hạn chế sử dụng','Đề nghị hỗ trợ đang mở')


def local_time(value):
    if value in (None,''):return None
    parsed=datetime.fromisoformat(value)
    if parsed.tzinfo is None:raise Error('Nguồn thời gian chưa có múi giờ; không thể xuất Excel',409)
    return parsed.astimezone(ZoneInfo('Asia/Ho_Chi_Minh')).isoformat(timespec='seconds')


def literal_row(sheet,values):
    # Same openpyxl literal-string policy as registry XLSX; never execute source formulas.
    check_excel_row(values)
    sheet.append(values)
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value,str):cell.data_type='s';cell.number_format='@'


def workbook(result):
    check_excel_rows(len(result['rows']))
    book=openpyxl.Workbook();sheet=book.active;sheet.title='Tinh_trang_tai_khoa'
    try:
        day=datetime.fromisoformat(result['as_of']).astimezone(ZoneInfo(result['timezone'])).date().isoformat() if result.get('as_of') and result.get('timezone') else result.get('today')
        literal_row(sheet,list(HEADERS))
        for row in result['rows']:
            data=row['data'];observation=row.get('observation') or {};source=row.get('record_source') or {}
            cert=row.get('certification') or {}
            values=[row['device_id'],*[data.get(k) for k in ('asset_code','bhxh_code','device_name','model','serial_number')],
                    row.get('using_department_name'),data.get('site'),data.get('device_location'),row['group_label'],data.get('operating_condition'),
                    local_time(observation.get('occurred_at')),observation.get('id'),local_time(source.get('occurred_at')),local_time(source.get('recorded_at')),
                    source.get('id'),source.get('kind'),day,local_time(result.get('as_of')),'Asia/Ho_Chi_Minh',
                    'Chưa cập nhật hôm nay' if row['group']=='missing' else 'Chưa xác định' if row['group']=='unknown' else None,
                    row.get('record_state'),'Chờ đối soát' if row.get('pending_reconciliation') else None,
                    cert.get('label_text') or row.get('certification_unavailable'),bool(row.get('restrictions')),row.get('enquiry_count',0)]
            literal_row(sheet,values)
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        from openpyxl.utils import get_column_letter
        for index in range(1,len(HEADERS)+1):sheet.column_dimensions[get_column_letter(index)].width=25
        metadata=book.create_sheet('Pham_vi')
        for values in [('Phạm vi','Đúng bộ lọc và quyền hiện hành của danh sách thiết bị tại khoa'),
                       ('Diễn giải','Ghi nhận tại khoa và trạng thái hồ sơ tài sản không xác nhận an toàn sử dụng lâm sàng.'),
                       ('Thiếu dữ liệu','Ô trống là chưa có dữ liệu; thiếu cập nhật trong ngày khác bình thường.'),
                       ('Hàng đợi','Báo máy chưa xác định không có trong bảng thiết bị này.'),
                       ('Ngày theo dõi','Theo múi giờ chính sách khoa: '+str(result.get('timezone') or 'chưa xác định')),
                       ('Giờ nguồn xuất','Asia/Ho_Chi_Minh (UTC+07:00)')]:literal_row(metadata,list(values))
        metadata.column_dimensions['A'].width=25;metadata.column_dimensions['B'].width=95
        buffer=io.BytesIO();book.save(buffer);return buffer.getvalue()
    finally:book.close()
