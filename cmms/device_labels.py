"""Print existing device QR codes on two-column 50 x 70 mm labels. Read-only."""
import io
from pathlib import Path
from PIL import Image
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from .logbook import qr_png
from .service import Error,identifier

FONT_ROOT=Path(__file__).resolve().parents[1]/'assets'/'label-fonts'

def validate_ids(ids):
    if not isinstance(ids,list) or not 1<=len(ids)<=30:
        raise Error('Chọn 1-30 định danh thiết bị khác nhau, đúng định dạng', 422)
    for did in ids:identifier(did,'device_id')
    if len(set(ids))!=len(ids):raise Error('Không chọn trùng định danh thiết bị',422)
    return ids


def geometry(paper_width_mm=104, gap_mm=2):
    if any(type(v) not in (int, float) for v in (paper_width_mm, gap_mm)):
        raise Error('Khổ giấy và khe ngang phải là số', 422)
    if not (0 <= gap_mm <= 5.7 and 100 + gap_mm <= paper_width_mm <= 105.7):
        raise Error('Khổ đế phải từ 100 + khe ngang đến 105,7 mm; khe ngang từ 0 đến 5,7 mm', 422)
    return paper_width_mm, gap_mm


def _fonts():
    for suffix in ('Regular', 'Bold'):
        name = 'LabelNoto-' + suffix
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(FONT_ROOT / ('NotoSans-' + suffix + '.ttf'))))


def _wrap(value, font, size, width, missing='Chưa cập nhật', prefix=''):
    value = missing if value is None or value == '' else value
    if not isinstance(value, str) or len(value) > 4096:
        raise Error('Nội dung tem phải là văn bản, tối đa 4096 ký tự mỗi trường', 422)
    value = value.replace('\r\n', '\n')
    if any((ord(ch) < 32 and ch != '\n') or ord(ch) == 127 for ch in value):
        raise Error('Nội dung tem có ký tự điều khiển; cần đối soát dữ liệu', 422)
    glyphs = pdfmetrics.getFont(font).face.charToGlyph
    if any(ch != '\n' and ord(ch) not in glyphs for ch in value):
        raise Error('Nội dung tem có ký tự phông in chưa hỗ trợ', 422)
    value = prefix + value
    lines = []
    for paragraph in value.split('\n'):
        if pdfmetrics.stringWidth(paragraph, font, size) <= width:
            lines.append(paragraph)
            continue
        line = ''
        for ch in paragraph:
            while line and pdfmetrics.stringWidth(line + ch, font, size) > width:
                # Break words when possible while retaining every original space/code character.
                split = line.rfind(' ') + 1
                if split and line[split:].strip():
                    lines.append(line[:split]); line = line[split:]
                else:
                    lines.append(line); line = ''
            line += ch
        lines.append(line)
    return lines


def _layout(row, modules):
    """Fit complete text first, then use every available whole 300 dpi QR dot.

    Keep a 2 mm inset and at least 1 mm between text and the QR's quiet zone.
    Never truncate identifiers or reduce type below 6 pt to force an export.
    """
    width = 46 * mm
    for name_size, size in ((10, 6.5), (8, 6.25), (6.5, 6)):
        lines = []
        for label, key in ((None, 'device_name'), ('Model', 'model'),
                           ('Hãng sản xuất', 'manufacturer'), ('Số máy/Serial Number', 'serial_number'),
                           ('Mã tài sản', 'asset_code'), ('Mã BHXH', 'bhxh_code'),
                           ('Đơn vị sử dụng', 'department')):
            font = 'LabelNoto-Bold'
            text_size = name_size if label is None else size
            wrapped = _wrap(row.get(key), font, text_size, width,
                            missing='' if key == 'serial_number' else 'Chưa cập nhật',
                            prefix=label + ': ' if label else '')
            lines.extend((line, font, text_size, text_size * 1.25) for line in wrapped)
        text_height = sum(line[3] for line in lines)
        available = min(width, 66 * mm - text_height - 1 * mm)
        dots = int(available / (modules * 72 / 300))
        qr_size = modules * dots * 72 / 300
        if dots >= 3 and qr_size >= 22 * mm:
            return lines, qr_size
    raise Error('Nội dung vượt vùng tem 50 x 70 mm ở cỡ chữ tối thiểu 6 pt; '
                'không cắt nội dung. Cần đối soát nội dung trước khi in', 422)


def label_pdf(rows, paper_width_mm=104, gap_mm=2):
    """One PDF page per physical row; the printer driver feeds the vertical gap."""
    geometry(paper_width_mm, gap_mm)
    if not 1 <= len(rows) <= 30:
        raise Error('Mỗi lượt in cần 1-30 tem', 422)
    _fonts()
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=(paper_width_mm * mm, 70 * mm), pageCompression=1)
    canvas.setTitle('Tem thiết bị QR - 2 cột 50 x 70 mm')
    for i, row in enumerate(rows):
        if i and i % 2 == 0:
            canvas.showPage()
        x = ((paper_width_mm - 100 - gap_mm) / 2 + (i % 2) * (50 + gap_mm) + 2) * mm
        width = 46 * mm
        # Use the existing QR encoder and payload; align modules to whole dots at 300 dpi.
        png=qr_png(row['qr_url'])
        image=Image.open(io.BytesIO(png))
        modules=image.width//8
        lines, size = _layout(row, modules)
        y = 68 * mm
        for line, font, text_size, leading in lines:
            if font == 'LabelNoto-Bold':
                # Apply the same additional weight to every printed data line.
                canvas.saveState()
                canvas.setLineWidth(.18)
                text = canvas.beginText(x, y - text_size)
                text.setFont(font, text_size)
                text.setTextRenderMode(2)  # Fill and stroke the existing bold glyphs.
                text.textLine(line)
                canvas.drawText(text)
                canvas.restoreState()
            else:
                canvas.setFont(font, text_size)
                canvas.drawString(x, y - text_size, line)
            y -= leading
        canvas.drawImage(ImageReader(image.convert('L')),x+(width-size)/2,2*mm,width=size,height=size)
    canvas.save()
    return out.getvalue()
