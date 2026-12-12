"""Fill the approved blank report using OOXML; never manufacture sign-off.

The caller supplies one permission-filtered summary projection and rechecks
permissions after serialization. Only explicit presentation fields enter DOCX.
"""
import copy
import hashlib
import io
import re
from datetime import date, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as E

from .report_exports import export_context, summary_sections
from .service import Error


W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
NS = {'w': W[1:-1]}
XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'
TEMPLATE = Path(__file__).resolve().parents[1] / 'sources' / 'report-template-v2.docx'
TEMPLATE_SHA = '66d9b57bdb7f3738e1df3d9da6ed70005b1169f0ba33c9b87e9a9ae043a22d10'
INVALID_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


def _text(node):
    return ''.join(node.xpath('.//w:t/text()', namespaces=NS))


def _write_paragraph(paragraph, value, *, prefix='', bold=None):
    """Preserve paragraph typography; write literal text, including XML metacharacters."""
    value = str(value)
    if INVALID_XML.search(value) or INVALID_XML.search(prefix):
        raise Error('Word không thể giữ nguyên ký tự nguồn; xuất JSON để đối soát', 413)
    sample = paragraph.find('./w:r/w:rPr', NS)
    props = copy.deepcopy(sample) if sample is not None else E.Element(W + 'rPr')
    for child in list(paragraph):
        if child.tag != W + 'pPr':
            paragraph.remove(child)

    def run(text, is_bold):
        node = E.SubElement(paragraph, W + 'r')
        style = copy.deepcopy(props)
        if is_bold is not None:
            for item in style.findall(W + 'b'):
                style.remove(item)
            E.SubElement(style, W + 'b', {W + 'val': '1' if is_bold else '0'})
        node.append(style)
        for index, line in enumerate(text.replace('\r\n', '\n').replace('\r', '\n').split('\n')):
            if index:
                E.SubElement(node, W + 'br')
            E.SubElement(node, W + 't', {XML_SPACE: 'preserve'}).text = line

    if prefix:
        run(prefix, True)
    run(value, False if prefix else bold)


def _write_cell(cell, value):
    paragraphs = cell.findall(W + 'p')
    _write_paragraph(paragraphs[0], value)
    for paragraph in paragraphs[1:]:
        cell.remove(paragraph)
    for no_wrap in cell.findall('./w:tcPr/w:noWrap', NS):
        no_wrap.getparent().remove(no_wrap)


def _xml(node):
    return E.tostring(node, encoding='UTF-8', xml_declaration=True, standalone=True)


def _core_properties(source, report, instant):
    root = E.fromstring(source)
    namespaces = {
        'dc': 'http://purl.org/dc/elements/1.1/',
        'cp': 'http://schemas.openxmlformats.org/package/2006/metadata/core-properties',
        'dcterms': 'http://purl.org/dc/terms/',
    }
    values = {
        'dc:title': report['title'],
        'dc:subject': 'Bản tổng hợp bảy nhóm trên cùng ảnh dữ liệu được cấp quyền',
        'dc:creator': '', 'cp:lastModifiedBy': '',
        'cp:keywords': 'BCTH; BC01–BC07; dự thảo; chưa xác nhận nhận định và kế hoạch',
        'dc:description': 'Số liệu từ phân hệ Báo cáo. Đơn vị ban hành, nhận định, kiến nghị, '
                          'kinh phí, nguồn, chủ trì, hạn và người ký cần được hoàn thiện theo hồ sơ.',
        'cp:revision': '1',
        'dcterms:created': instant.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'dcterms:modified': instant.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
    }
    for key, value in values.items():
        node = root.find(key, namespaces)
        if node is not None:
            if INVALID_XML.search(value):
                raise Error('Word không thể giữ nguyên ký tự nguồn; xuất JSON để đối soát', 413)
            node.text = value
    return _xml(root)


def report_document(report, filters=None):
    """Return a draft DOCX of the seven-group summary without altering the source."""
    summary_sections(report)
    context = export_context(report, filters)
    source = TEMPLATE.read_bytes()
    if hashlib.sha256(source).hexdigest() != TEMPLATE_SHA:
        raise Error('Mẫu báo cáo không khớp nguồn đã xác nhận; chặn xuất Word', 409)
    first, last = (date.fromisoformat(report['period'][key]).strftime('%d/%m/%Y')
                   for key in ('from', 'to'))
    period = f'từ {first} đến {last}'
    scope = f"cơ sở: {context['site']}; khoa: {context['department']}"
    if context['query']:
        scope += '; từ khóa: ' + context['query']

    with ZipFile(io.BytesIO(source)) as original:
        document = E.fromstring(original.read('word/document.xml'))
        body = document.find(W + 'body')
        paragraphs = body.findall(W + 'p')
        tables = body.findall(W + 'tbl')
        if len(tables) != 4 or len(tables[1].findall(W + 'tr')) != 8:
            raise Error('Cấu trúc mẫu báo cáo không khớp; chặn xuất Word', 409)

        def paragraph_starting(prefix):
            return next(p for p in paragraphs if _text(p).startswith(prefix))

        # The blank two-page form starts section II on a fresh page. A populated
        # summary can flow naturally; that fixed break would leave a mostly empty
        # intervening page when the expanded limitations spill from page one.
        for paragraph in paragraphs:
            for page_break in paragraph.findall('./w:pPr/w:pageBreakBefore', NS):
                page_break.getparent().remove(page_break)

        _write_paragraph(paragraph_starting('Tình hình quản lý,'),
                         'Tình hình quản lý, sử dụng thiết bị y tế kỳ ' + period)
        _write_paragraph(paragraph_starting('[Đơn vị báo cáo] báo cáo kỳ'),
                         f"[Đơn vị báo cáo] báo cáo kỳ {period}; phạm vi {scope}. "
                         f"Số liệu trích xuất lúc {context['extracted_at']} (UTC+7); "
                         f"nguồn: BCTH, phiên bản {report['report_version']}, các nhóm BC01–BC07 "
                         'trong phân hệ Báo cáo. Bản dự thảo cần hoàn thiện nhận định và thẩm quyền.')

        for source_row, target_row in zip(report['rows'], tables[1].findall(W + 'tr')[1:]):
            cells = target_row.findall(W + 'tc')
            _write_cell(cells[0], source_row['content'])
            _write_cell(cells[1], source_row['result'])
            # A very long supplied result must be allowed to flow, never be clipped.
            if len(source_row['result']) > 1600:
                for keep in target_row.findall('./w:trPr/w:cantSplit', NS):
                    keep.getparent().remove(keep)
            for height in target_row.findall('./w:trPr/w:trHeight', NS):
                height.set(W + 'hRule', 'atLeast')

        limits = [report['basis'], *report.get('notes', [])]
        # Keep the authoritative overall notes intact. Detailed metric definitions
        # and per-group missing-source reasons remain in the companion workbook.
        _write_paragraph(paragraph_starting('Giới hạn số liệu:'),
                         ' '.join(dict.fromkeys(note for note in limits if note)),
                         prefix='Giới hạn số liệu: ')
        _write_paragraph(paragraph_starting('Đánh giá chung:'),
                         '[Chưa có nhận định được xác nhận; bổ sung mức đáp ứng nhiệm vụ, '
                         'tồn tại và căn cứ so sánh nếu có].', prefix='Đánh giá chung: ')
        _write_paragraph(paragraph_starting('Cần xử lý ngay:'),
                         '[Chưa xác định từ hồ sơ đã đối soát; bổ sung thiết bị/khoa, nguy cơ, '
                         'biện pháp tạm thời và nội dung cần quyết định].', prefix='Cần xử lý ngay: ')
        _write_paragraph(paragraph_starting('Tổng kinh phí đề nghị:'),
                         '[Chưa xác định]; nguồn [chưa xác định]. '
                         'Chưa có hồ sơ đủ căn cứ để tự điền kinh phí.', prefix='Tổng kinh phí đề nghị: ')
        _write_paragraph(paragraph_starting('Hồ sơ kèm theo:'),
                         '[Chỉ liệt kê phụ lục/hồ sơ thực tế gửi kèm; chưa tự xác nhận đính kèm].',
                         prefix='Hồ sơ kèm theo: ')

        # Remove stale author/statistics and thumbnail from the blank source package.
        # The blank template itself is immutable and hash checked on every export.
        app = E.fromstring(original.read('docProps/app.xml'))
        for child in list(app):
            if E.QName(child).localname in ('Pages', 'Words', 'Characters', 'CharactersWithSpaces',
                                          'Lines', 'Paragraphs', 'TotalTime', 'Company', 'Manager'):
                app.remove(child)
        root_rels = E.fromstring(original.read('_rels/.rels'))
        for relation in list(root_rels):
            if relation.get('Type', '').endswith('/metadata/thumbnail'):
                root_rels.remove(relation)
        replacements = {
            'word/document.xml': _xml(document),
            'docProps/core.xml': _core_properties(original.read('docProps/core.xml'), report, context['instant']),
            'docProps/app.xml': _xml(app),
            '_rels/.rels': _xml(root_rels),
        }
        output = io.BytesIO()
        with ZipFile(output, 'w', ZIP_DEFLATED) as result:
            for entry in original.infolist():
                if entry.filename != 'docProps/thumbnail.jpeg':
                    result.writestr(entry, replacements.get(entry.filename, original.read(entry.filename)))
        return output.getvalue()
