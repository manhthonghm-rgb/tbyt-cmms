"""Readable, text-safe exports for the internal reports and their summary."""
import io
from datetime import date, datetime, timezone
from math import ceil

from .composition import append_text_row, check_excel_rows
from .list_excel import VIETNAM
from .service import Error


SUMMARY_REPORTS = ('utilization', 'repairs', 'maintenance', 'timing',
                   'reliability', 'issues', 'improvement')
UNKNOWN = 'Chưa đủ dữ liệu'


def summary_sections(report):
    """Reject a partial/paginated summary rather than publish missing groups."""
    sections, rows = report.get('sections', []), report.get('rows', [])
    if (report.get('report') != 'summary' or len(sections) != 7 or len(rows) != 7
            or tuple(section.get('report') for section in sections) != SUMMARY_REPORTS
            or any(section.get('report_code') != f'BC{index:02d}'
                   for index, section in enumerate(sections, 1))
            or any(not isinstance(row.get(key), str) for row in rows
                   for key in ('content', 'result'))):
        raise Error('Báo cáo tổng hợp cần đủ bảy nhóm trên cùng ảnh dữ liệu', 422)
    return sections


def export_context(report, filters=None):
    """Only presentation fields are allowed into file metadata, never export grants."""
    filters = filters if filters is not None else report.get('filters') or {}
    selected_department = filters.get('department_id')
    department_label = 'Chưa liên kết khoa' if selected_department == '__MISSING__' else selected_department
    department = next((item['name'] for item in report['options']['departments']
                       if item['id'] == selected_department), department_label)
    instant = datetime.fromisoformat(report['generated_at'].replace('Z', '+00:00'))
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return {
        'site': filters.get('site') or 'Tất cả trong phạm vi được cấp',
        'department': department or 'Tất cả trong phạm vi được cấp',
        'query': filters.get('q') or '',
        'extracted_at': instant.astimezone(VIETNAM).strftime('%d/%m/%Y %H:%M:%S'),
        'instant': instant,
    }


def detail_value(row, key):
    value = row.get(key)
    if value is None:
        return UNKNOWN
    if isinstance(value, str) and (key.endswith(('_at', '_on')) or key == 'deadline'):
        try:
            if len(value) == 10:
                return date.fromisoformat(value).strftime('%d/%m/%Y')
            instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
            return instant.astimezone(VIETNAM).strftime('%d/%m/%Y %H:%M:%S')
        except (ValueError, OverflowError):
            return value
    return value


def report_workbook(report, filters=None):
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    context = export_context(report, filters)
    is_summary = report['report'] == 'summary'
    sections = summary_sections(report) if is_summary else []
    metadata = [
        ['Đơn vị', '[ĐƠN VỊ BÁO CÁO]'],
        ['Báo cáo', report['title']],
        ['Mã mẫu', report.get('report_code', report['report'])],
        ['Phiên bản mẫu', report['report_version']],
        ['Từ ngày', report['period']['from']], ['Đến ngày', report['period']['to']],
        ['Thời điểm trích xuất (UTC+7)', context['extracted_at']],
        ['Múi giờ dữ liệu ngày giờ', 'UTC+7; trường chỉ có ngày giữ nguyên ngày nguồn'],
        ['Cơ sở', context['site']], ['Khoa', context['department']],
        ['Từ khóa', context['query']],
        ['Phạm vi số liệu', report['basis']],
        ['Số nhóm tổng hợp' if is_summary else 'Số dòng chi tiết', report['total']],
        ['Loại mẫu', 'Mẫu báo cáo quản trị nội bộ'],
        ['Người lập', ''], ['Người kiểm tra', ''],
    ]
    metrics = [[m['label'], m['value'] if m['value'] is not None else UNKNOWN,
                m.get('unit', ''), m.get('definition', '')] for m in report['metrics']]
    columns = report['columns']
    details = [[detail_value(row, col['key']) for col in columns] for row in report['rows']]
    notes = [['Phạm vi và cách tính', note] for note in report.get('notes', [])]
    notes.extend([[m['label'], m['reason']] for m in report.get('missing_metrics', [])])
    metric_headings = ['Chỉ tiêu', 'Giá trị', 'Đơn vị', 'Cách tính']
    metric_widths = [40, 22, 18, 95]
    note_headings, note_widths = ['Nội dung', 'Giải thích'], [36, 110]
    if is_summary:
        metadata.extend([
            ['Trạng thái văn bản', 'Dự thảo; chưa có nhận định và quyết định được xác nhận'],
            ['Kế hoạch thực hiện', 'Chưa xác định chủ trì, hạn, kinh phí, nguồn và kiểm hiệu quả'],
            ['Người ký có thẩm quyền', '[CHỨC VỤ NGƯỜI KÝ CÓ THẨM QUYỀN]'],
        ])
        metrics = [[section['report_code'], section['title'], m.get('id', ''), m['label'],
                    m['value'] if m['value'] is not None else UNKNOWN,
                    m.get('unit', ''), m.get('definition', '')]
                   for section in sections for m in section['metrics']]
        metric_headings = ['Mã nhóm', 'Nhóm báo cáo', 'Mã chỉ tiêu', 'Chỉ tiêu', 'Giá trị', 'Đơn vị', 'Cách tính']
        metric_widths = [12, 30, 22, 34, 18, 14, 60]
        notes = [['BCTH', 'Phạm vi số liệu', report['basis']]]
        notes.extend(['BCTH', 'Phạm vi và cách tính', note] for note in report.get('notes', []))
        for section in sections:
            code = section['report_code']
            notes.append([code, 'Phạm vi và nguồn', section['basis']])
            notes.append([code, 'Số dòng chi tiết nguồn', section['total']])
            notes.extend([code, 'Phạm vi và cách tính', note] for note in section.get('notes', []))
            notes.extend([code, gap['label'], gap['reason']] for gap in section.get('missing_metrics', []))
        projected_gaps = {(section['report_code'] + ' · ' + gap['label'], gap['reason'])
                          for section in sections for gap in section.get('missing_metrics', [])}
        notes.extend(['BCTH', gap['label'], gap['reason']] for gap in report.get('missing_metrics', [])
                     if (gap['label'], gap['reason']) not in projected_gaps)
        note_headings, note_widths = ['Mã nhóm', 'Nội dung', 'Giải thích'], [12, 42, 110]
    tables = [
        ('Thông tin', ['Nội dung', 'Giá trị'], metadata, [31, 95]),
        ('Chỉ tiêu', metric_headings, metrics, metric_widths),
        ('Chi tiết', [col['label'] for col in columns], details,
         [38, 115] if is_summary else [min(44, max(18, len(col['label']) + 2)) for col in columns]),
        ('Cách tính và giới hạn', note_headings, notes, note_widths),
    ]
    book = openpyxl.Workbook()
    book.remove(book.active)
    line = Side(style='thin', color='D9E2EF')
    try:
        for name, headings, rows, widths in tables:
            check_excel_rows(len(rows))
            sheet = book.create_sheet(name)
            sheet.sheet_view.showGridLines = False
            sheet.freeze_panes = 'A2'
            sheet.auto_filter.ref = f'A1:{get_column_letter(len(headings))}{len(rows) + 1}'
            sheet.print_title_rows = '1:1'
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
            sheet.page_setup.orientation = 'landscape'
            sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
            sheet.page_setup.fitToWidth = 1
            sheet.page_setup.fitToHeight = 0
            sheet.oddFooter.center.text = 'Trang &P / &N'
            for index, width in enumerate(widths, 1):
                sheet.column_dimensions[get_column_letter(index)].width = width
            append_text_row(sheet, headings)
            for values in rows:
                append_text_row(sheet, values)
            for index, row in enumerate(sheet.iter_rows(), 1):
                height = 1
                for column, cell in enumerate(row):
                    header = index == 1
                    cell.font = Font(name='Arial', size=11, bold=header, color='FFFFFF' if header else '172B4D')
                    cell.fill = PatternFill('solid', fgColor='1759B7' if header else ('F2F6FC' if index % 2 == 0 else 'FFFFFF'))
                    cell.alignment = Alignment(vertical='center', wrap_text=True,
                                               horizontal='left' if isinstance(cell.value, str) else 'center')
                    cell.border = Border(left=line, right=line, top=line, bottom=line)
                    text = '' if cell.value is None else str(cell.value)
                    height = max(height, sum(max(1, ceil(len(part) / max(12, widths[column] - 2)))
                                             for part in text.split('\n')))
                sheet.row_dimensions[index].height = min(409, max(26, 16 * height + 10))
            sheet.print_options.horizontalCentered = True
        with io.BytesIO() as buffer:
            book.save(buffer)
            return buffer.getvalue()
    finally:
        book.close()


def report_document(report, filters=None):
    """Keep the public route interface together without adding a DOCX dependency."""
    from .report_document import report_document as build_document
    return build_document(report, filters)
