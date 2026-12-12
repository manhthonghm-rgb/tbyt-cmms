"""Word/Excel summary contracts on generated data, without hospital records."""
import copy
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree as E
import openpyxl

from cmms import report_document as document_module
from cmms.report_exports import report_document, report_workbook
from cmms.service import Error


NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
W = '{' + NS['w'] + '}'


def summary_fixture():
    """Synthetic values exercise known zero, unknown, scope and escaping."""
    groups = [
        ('utilization', 'Thực trạng sử dụng', 'Hồ sơ hiện tại: 0. Chưa có giờ khai thác đã đối soát.'),
        ('repairs', 'Hỏng hóc, sửa chữa', 'Phiếu lập trong kỳ: 0; còn mở: 0. Không thay cho tồn cuối toàn bộ.'),
        ('maintenance', 'Bảo trì, bảo dưỡng', 'Kế hoạch gốc đã đến hạn: Chưa đủ dữ liệu; E/L/U/X chưa đủ căn cứ.'),
        ('timing', 'Thời gian thực hiện', 'Sửa chữa: Chưa đủ dữ liệu giờ; bảo trì: Chưa đủ dữ liệu ngày lịch.'),
        ('reliability', 'Chu kỳ hỏng, thời gian ngừng', 'MTBF, downtime: Chưa đủ dữ liệu. Không lấy khoảng cách phiếu làm MTBF.'),
        ('issues', 'Vấn đề liên quan', 'Mục cần theo dõi: 0. Không phải kết luận đã xác minh an toàn.'),
        ('improvement', 'Khắc phục, cải tiến', 'Đề xuất chưa giao hoặc duyệt; chưa xác minh hiệu quả.'),
    ]
    sections, rows = [], []
    for index, (report, title, result) in enumerate(groups, 1):
        code = f'BC{index:02d}'
        rows.append({'content': code + ' · ' + title, 'result': result})
        sections.append({
            'report': report, 'report_code': code, 'title': title,
            'basis': f'Nguồn kiểm thử {code}; hiện trạng hoặc sự kiện theo từng nhóm.',
            'metrics': [{'id': report + '_count', 'label': 'Chỉ tiêu ' + code,
                         'value': 0 if index in (1, 2, 6) else None, 'unit': 'hồ sơ',
                         'definition': 'Cách tính kiểm thử ' + code + '; không phải số liệu bệnh viện.'}],
            'notes': ['Ghi chú riêng ' + code],
            'missing_metrics': [{'label': 'Chỉ tiêu chưa đủ ' + code, 'reason': 'Thiếu nguồn ' + code}],
            'total': 0,
        })
    return {
        'report': 'summary', 'report_code': 'BCTH', 'report_version': '1.1',
        'title': 'Báo cáo quản lý và sử dụng thiết bị y tế',
        'generated_at': '2026-11-25T18:30:00Z', 'timezone': 'Asia/Ho_Chi_Minh',
        'period': {'from': '2026-11-01', 'to': '2026-11-26'},
        'options': {'sites': ['QA-SITE'], 'departments': [{'id': 'QA-DEP', 'name': 'Khoa QA <A & B>'}]},
        'basis': 'Dữ liệu sinh tự động để kiểm thử; không phải dữ liệu bệnh viện.',
        'metrics': [], 'sections': sections, 'rows': rows, 'total': 7,
        'columns': [{'key': 'content', 'label': 'Nội dung'}, {'key': 'result', 'label': 'Kết quả và giới hạn'}],
        'notes': ['Chưa có nhận định được xác nhận. Không tự giao việc hoặc phê duyệt.',
                  'Ngưỡng < 5 & ký tự > 0 là nội dung kiểm thử nguyên văn.'],
        'missing_metrics': [{'label': 'Thiếu nguồn', 'reason': 'Dữ liệu chưa được xác nhận'}],
        'export_scopes': [{'site': 'PRIVATE_SCOPE_MARKER', 'using_department_id': 'PRIVATE_DEPARTMENT_MARKER'}],
        'export_device_ids': ['PRIVATE_DEVICE_MARKER'],
        'findings': [{'text': 'UNSUPPORTED_FINDING_MUST_NOT_BE_PUBLISHED'}],
        'actions': [{'owner': 'UNSUPPORTED_PERSON_MUST_NOT_BE_ASSIGNED'}],
    }


class ReportDocumentTests(unittest.TestCase):
    def setUp(self):
        self.report = summary_fixture()
        self.filters = {'site': 'QA-SITE', 'department_id': 'QA-DEP', 'q': '<needle>&"quoted"'}

    def document(self, report=None, filters=None):
        raw = report_document(report or self.report, self.filters if filters is None else filters)
        package = ZipFile(io.BytesIO(raw))
        self.addCleanup(package.close)
        return package, E.fromstring(package.read('word/document.xml'))

    def test_all_seven_groups_remain_source_literal_and_traceable(self):
        self.report['rows'][0]['result'] += ' =HYPERLINK("https://invalid", "literal") <w:instrText>DDE</w:instrText>'
        package, root = self.document()
        text = '\n'.join(root.xpath('//w:t/text()', namespaces=NS))
        for row in self.report['rows']:
            self.assertIn(row['content'], text)
            self.assertIn(row['result'], text)
        self.assertIn('Khoa QA <A & B>', text)
        self.assertIn('<needle>&"quoted"', text)
        self.assertIn('01/11/2026', text)
        self.assertIn('26/11/2026 01:30:00 (UTC+7)', text)
        self.assertIn('Hồ sơ hiện tại: 0', text)
        self.assertIn('Chưa đủ dữ liệu', text)
        self.assertEqual(root.xpath('count(//w:instrText | //w:hyperlink)', namespaces=NS), 0)
        self.assertIsNone(package.testzip())

    def test_draft_uses_no_unsourced_metadata_actions_or_export_grants(self):
        package, root = self.document()
        all_xml = '\n'.join(package.read(name).decode() for name in package.namelist() if name.endswith('.xml'))
        text = '\n'.join(root.xpath('//w:t/text()', namespaces=NS))
        for placeholder in ('[CƠ QUAN CHỦ QUẢN]', '[ĐƠN VỊ BÁO CÁO]', '[Địa danh]',
                            '[CHỨC VỤ NGƯỜI KÝ CÓ THẨM QUYỀN]', '[Họ và tên]',
                            'Chưa có nhận định được xác nhận', 'Tổng kinh phí đề nghị: ', '[Chưa xác định]'):
            self.assertIn(placeholder, text)
        for hidden in ('PRIVATE_SCOPE_MARKER', 'PRIVATE_DEVICE_MARKER', 'PRIVATE_DEPARTMENT_MARKER',
                       'UNSUPPORTED_FINDING_MUST_NOT_BE_PUBLISHED', 'UNSUPPORTED_PERSON_MUST_NOT_BE_ASSIGNED',
                       'PRIVATE_ORG_MARKER', '2013-12-23T23:15:00Z'):
            self.assertNotIn(hidden, all_xml)
        self.assertNotIn('docProps/thumbnail.jpeg', package.namelist())
        for name in package.namelist():
            if name.endswith('.rels'):
                relations = E.fromstring(package.read(name))
                self.assertFalse(any(r.get('TargetMode') == 'External' for r in relations))

    def test_form_preserves_three_sections_two_content_tables_and_a4_tnr13(self):
        package, root = self.document()
        body = root.find('w:body', NS)
        headings = [''.join(p.xpath('.//w:t/text()', namespaces=NS)) for p in body.findall('w:p', NS)]
        for heading in ('I. TÌNH HÌNH VÀ KẾT QUẢ THỰC HIỆN',
                        'II. VẤN ĐỀ TRỌNG TÂM VÀ PHƯƠNG ÁN ĐỀ XUẤT',
                        'III. KẾ HOẠCH THỰC HIỆN VÀ KIẾN NGHỊ'):
            self.assertIn(heading, headings)
        tables = body.findall('w:tbl', NS)
        self.assertEqual(len(tables), 4)  # Two layout tables, two content tables.
        self.assertEqual(len(tables[1].findall('w:tr', NS)), 8)
        self.assertEqual(len(tables[2].findall('w:tr', NS)), 3)
        for table in tables[1:3]:
            self.assertIsNotNone(table.find('./w:tr/w:trPr/w:tblHeader', NS))
        size = root.find('.//w:sectPr/w:pgSz', NS)
        self.assertEqual((size.get(W + 'w'), size.get(W + 'h')), ('11906', '16838'))
        styles = E.fromstring(package.read('word/styles.xml'))
        normal = styles.find("w:style[@w:styleId='Normal']", NS)
        self.assertEqual(normal.find('w:rPr/w:rFonts', NS).get(W + 'ascii'), 'Times New Roman')
        self.assertEqual(normal.find('w:rPr/w:sz', NS).get(W + 'val'), '26')

    def test_incomplete_or_wrong_group_summary_is_rejected_by_both_exports(self):
        for mutate in (lambda r: r['rows'].pop(), lambda r: r['sections'].pop(),
                       lambda r: r['sections'][1].update(report='utilization'),
                       lambda r: r['sections'][3].update(report_code='BC05'),
                       lambda r: r.update(report='utilization')):
            report = copy.deepcopy(self.report)
            mutate(report)
            for export in (report_document, report_workbook) if report['report'] == 'summary' else (report_document,):
                with self.subTest(export=export.__name__, report=report['report']):
                    with self.assertRaises(Error) as raised:
                        export(report)
                    self.assertEqual(raised.exception.status, 422)

    def test_invalid_xml_text_rejected_and_long_rows_are_not_forced_to_clip(self):
        self.report['rows'][0]['result'] = 'Giới hạn nguồn. ' * 140
        _, root = self.document()
        row = root.findall('w:body/w:tbl', NS)[1].findall('w:tr', NS)[1]
        self.assertIsNone(row.find('w:trPr/w:cantSplit', NS))
        self.report['rows'][0]['result'] = 'invalid\x00value'
        with self.assertRaises(Error) as raised:
            report_document(self.report)
        self.assertEqual(raised.exception.status, 413)

    def test_template_is_immutable_and_hash_checked(self):
        before = document_module.TEMPLATE.read_bytes()
        report_document(self.report)
        self.assertEqual(before, document_module.TEMPLATE.read_bytes())
        self.assertEqual(hashlib.sha256(before).hexdigest(), document_module.TEMPLATE_SHA)
        with tempfile.TemporaryDirectory() as directory:
            wrong = Path(directory) / 'wrong.docx'
            wrong.write_bytes(b'wrong source')
            with patch.object(document_module, 'TEMPLATE', wrong), self.assertRaises(Error) as raised:
                report_document(self.report)
            self.assertEqual(raised.exception.status, 409)

    def test_summary_workbook_keeps_metrics_definitions_unknowns_and_source_limits(self):
        book = openpyxl.load_workbook(io.BytesIO(report_workbook(self.report, self.filters)))
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames, ['Thông tin', 'Chỉ tiêu', 'Chi tiết', 'Cách tính và giới hạn'])
        metrics = list(book['Chỉ tiêu'].values)[1:]
        self.assertEqual(len(metrics), 7)
        self.assertEqual(metrics[0][4], 0)
        self.assertEqual(metrics[2][4], 'Chưa đủ dữ liệu')
        cells = [value for sheet in book for row in sheet.values for value in row if value is not None]
        for section in self.report['sections']:
            self.assertIn(section['report_code'], cells)
            self.assertIn(section['metrics'][0]['definition'], cells)
            self.assertIn(section['basis'], cells)
            self.assertIn(section['notes'][0], cells)
            self.assertIn(section['missing_metrics'][0]['reason'], cells)
        for row in self.report['rows']:
            self.assertIn(row['result'], cells)
        self.assertIn('26/11/2026 01:30:00', cells)
        self.assertIn('[ĐƠN VỊ BÁO CÁO]', cells)
        self.assertIn('Khoa QA <A & B>', cells)
        self.assertIn('Dữ liệu chưa được xác nhận', cells)
        self.assertNotIn('PRIVATE_SCOPE_MARKER', cells)
        self.assertNotIn('PRIVATE_ORG_MARKER', cells)

    def test_summary_excel_formula_like_metric_and_scope_are_literal_text(self):
        self.report['sections'][0]['metrics'][0]['definition'] = '=HYPERLINK("https://invalid","literal")'
        filters = {'q': '=1+1'}
        book = openpyxl.load_workbook(io.BytesIO(report_workbook(self.report, filters)))
        self.addCleanup(book.close)
        matches = [cell for sheet in book for row in sheet for cell in row
                   if isinstance(cell.value, str) and cell.value.startswith('=')]
        self.assertEqual(len(matches), 2)
        self.assertTrue(all(cell.data_type == 's' for cell in matches))


if __name__ == '__main__':
    unittest.main()
