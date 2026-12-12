"""Synthetic, database-free contract tests for the standard logbook renderer.

These test DOCX content and OOXML behavior, not visual pagination or clinical
acceptance. The pinned, approved source template is the only real input.
"""
import copy
import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from PIL import Image
import zxingcpp

from cmms.logbook import (
    DOCUMENT_TYPES,
    HISTORY_COLUMNS,
    TEMPLATE_SHA,
    export_docx,
    qr_png,
)
from cmms.service import Error


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "sources/logbook-template-v1.3.docx"
EXPECTED_TEMPLATE_SHA = "ad5c992a1a4560af9e879fcea0637b82bb2b1b02d65ad13a61abe49acaf2e694"

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
W = "{" + NS["w"] + "}"
R = "{" + NS["r"] + "}"
HEADER = [
    "ĐƠN VỊ SỬ DỤNG",
    "CMMS Community",
    "*****",
]
SECTION_HEADINGS = [
    "HƯỚNG DẪN GHI CHÉP",
    "I. THÔNG TIN VỀ THIẾT BỊ:",
    "II. THÔNG TIN VỀ BỘ PHẬN SỬ DỤNG:",
    "III. LỊCH SỬ BẢO DƯỠNG",
    "IV. LỊCH SỬ SỬA CHỮA",
    "V. LỊCH SỬ BÀN GIAO THIẾT BỊ",
]
SECTION_I_FIELDS = {
    "device_name": "1. Tên thiết bị:",
    "model": "2. Model:",
    "serial_number": "3. Số máy/Serial Number:",
    "manufacturer": "4. Hãng sản xuất:",
    "origin": "5. Xuất xứ:",
    "manufacture_year": "6. Năm sản xuất:",
    "commissioned_at": "7. Thời gian đưa vào sử dụng:",
    "warranty_expires_at": "8. Thời gian hết bảo hành:",
    "accessories": "9. Các thiết bị/phụ kiện kèm theo:",
    "temperature": "- Điều kiện nhiệt độ cho phép:",
    "humidity": "- Điều kiện độ ẩm cho phép:",
    "input_power": "- Nguồn điện đầu vào thiết bị:",
    "power_consumption": "- Công suất sử dụng điện:",
    "continuous_runtime": "- Thời gian sử dụng liên tục cho phép:",
    "maintenance_interval": "- Thời gian bảo dưỡng định kỳ theo quy định:",
    "other_parameters": "- Thông số kỹ thuật khác:",
    "usage_cautions": "12. Những lưu ý khi sử dụng:",
}
SECTION_II_FIELDS = {
    "using_department": "1. Tên Khoa/Phòng sử dụng:",
    "department_head": "2. Tên Trưởng Khoa/Phòng sử dụng thiết bị:",
    "direct_manager": "3. Người quản lý trực tiếp thiết bị:",
    "manager_qualification": "4. Trình độ chuyên môn của người quản lý trực tiếp thiết bị:",
    "manager_position": "5. Chức vụ:",
    "department_received_at": "6. Ngày khoa/phòng tiếp nhận thiết bị:",
    "department_notes": "7. Các nội dung khác:",
}
INTERNAL_SENTINEL = "QA-INTERNAL-PROVENANCE-DO-NOT-PRINT"


def synthetic_data(*, populated=False, qr_url=None, history_count=0):
    """Return fresh, invented detail-shaped data without creating a database."""
    labels = {**SECTION_I_FIELDS, **SECTION_II_FIELDS}
    fields = [
        {
            "key": key,
            "label": label,
            "value": f"QA giá trị {key} 0007" if populated else None,
            "source": INTERNAL_SENTINEL,
            "status": "CHUA_XAC_MINH" if populated else "CHUA_CO_DU_LIEU",
        }
        for key, label in labels.items()
    ]
    documents = [
        {"key": key, "label": label, "document_id": None,
         "document": None, "status": "CHUA_XAC_NHAN"}
        for key, label in DOCUMENT_TYPES.items()
    ]
    histories = {}
    for kind, columns in HISTORY_COLUMNS.items():
        histories[kind] = [
            {
                "id": INTERNAL_SENTINEL + f"-{kind}-{index}",
                "origin": INTERNAL_SENTINEL,
                "source_ref": INTERNAL_SENTINEL,
                "verified": False,
                "values": {
                    key: f"QA-{kind}-{index:03d}-{key}: "
                         + "nội dung giả lập đầy đủ; " * 9
                         + f"END-{kind}-{index:03d}-{key}"
                    for key, _ in columns
                },
            }
            for index in range(history_count)
        ]
    return {
        "device_id": "QA-DEVICE-0001",
        "registry_revision": 17,
        "supplement_revision": 6,
        # Existing business projection labels must not dictate HTTPS captions.
        "mode": "LOCAL_TRIAL",
        "verified": False,
        "template_sha256": EXPECTED_TEMPLATE_SHA,
        "template_version": "v1.3",
        "qr_url": qr_url,
        "qr_is_authentication": False,
        "fields": fields,
        "documents": documents,
        "document_map": {},
        "histories": histories,
        "history_columns": copy.deepcopy(HISTORY_COLUMNS),
        "source": {"flags": [INTERNAL_SENTINEL]},
        "registry": {
            "data": {"asset_code": " 0007-QA/ASSET ",
                     "bhxh_code": "QA-INTERNAL-BHXH",
                     "device_quantity": 1, "source_ref": INTERNAL_SENTINEL,
                     "notes": INTERNAL_SENTINEL},
            "documents": [],
            "links": [{"kind": "QA", "id": INTERNAL_SENTINEL,
                       "reference": {"value": INTERNAL_SENTINEL}}],
            "finance_sources": [{"row": 1, "values": [INTERNAL_SENTINEL]}],
        },
        "flow": {key: [] for key in
                 ("requests", "orders", "inspections", "releases", "handovers")},
        "repair_events": [],
        "maintenance": None,
        "finance_visible": True,
    }


def text_of(node):
    return "".join(node.xpath(".//w:t/text()", namespaces=NS))


def unpack(payload):
    with ZipFile(io.BytesIO(payload)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    return etree.fromstring(files["word/document.xml"]), files


def section_paragraphs(tree, start, end):
    paragraphs = tree.find("w:body", NS).findall("w:p", NS)
    texts = [text_of(p) for p in paragraphs]
    return texts[texts.index(start) + 1:texts.index(end)]


class StandardLogbookExportTests(unittest.TestCase):
    def render(self, data=None):
        return unpack(export_docx(TEMPLATE, data or synthetic_data()))

    def test_neutral_template_is_pinned_and_has_no_logo(self):
        source = TEMPLATE.read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(), EXPECTED_TEMPLATE_SHA)
        self.assertEqual(TEMPLATE_SHA, EXPECTED_TEMPLATE_SHA)
        tree, files = self.render()
        boxes = tree.findall(".//w:txbxContent", NS)
        self.assertTrue(boxes, "Cover text boxes must remain present")
        for box in boxes:
            self.assertEqual([text_of(p) for p in box.findall("w:p", NS)][:3], HEADER)
        self.assertEqual([k for k in files if k.startswith("word/media/")],["word/media/image2.png"])
        self.assertEqual(TEMPLATE.read_bytes(), source, "Export cannot rewrite its source")

    def test_seven_logical_sections_remain_without_generated_appendix(self):
        tree, _ = self.render()
        paragraphs = tree.find("w:body", NS).findall("w:p", NS)
        texts = [text_of(p) for p in paragraphs]
        self.assertIn("SỔ LÝ LỊCH THIẾT BỊ Y TẾ", texts[0])
        self.assertEqual([t for t in texts if t in SECTION_HEADINGS], SECTION_HEADINGS)
        self.assertEqual(len(tree.find("w:body", NS).findall("w:tbl", NS)), 4)
        whole = text_of(tree)
        for forbidden in ("PHỤ LỤC", "Các trường Sổ và căn cứ", INTERNAL_SENTINEL,
                          "QA-INTERNAL-BHXH", "CHUA_XAC_MINH", "CHUA_CO_DU_LIEU",
                          "CO_TAI_LIEU_CHUA_XAC_MINH", "device_id:", "metadata"):
            self.assertNotIn(forbidden, whole)

    def test_missing_main_fields_stay_blank_and_section_ii_is_numbered_one_to_seven(self):
        tree, _ = self.render()
        section_i = section_paragraphs(tree, SECTION_HEADINGS[1], SECTION_HEADINGS[2])
        section_ii = section_paragraphs(tree, SECTION_HEADINGS[2], SECTION_HEADINGS[3])
        for labels, paragraphs in ((SECTION_I_FIELDS, section_i),
                                   (SECTION_II_FIELDS, section_ii)):
            for label in labels.values():
                matches = [p for p in paragraphs if p.startswith(label)]
                self.assertEqual(len(matches), 1, label)
                self.assertEqual(matches[0].strip(), label)
        numbers = [int(re.match(r"^(\d+)\.", p).group(1))
                   for p in section_ii if re.match(r"^\d+\.", p)]
        self.assertEqual(numbers, list(range(1, 8)))

    def test_all_full_long_field_values_are_in_main_sections_not_an_appendix(self):
        data = synthetic_data(populated=True)
        for field in data["fields"]:
            field["value"] = (f"START-{field['key']}: "
                              + "Thông tin thử nghiệm rất dài, giữ nguyên đầy đủ. " * 12
                              + f"END-{field['key']}")
        tree, _ = self.render(data)
        main = {
            "I": section_paragraphs(tree, SECTION_HEADINGS[1], SECTION_HEADINGS[2]),
            "II": section_paragraphs(tree, SECTION_HEADINGS[2], SECTION_HEADINGS[3]),
        }
        for field in data["fields"]:
            section = "I" if field["key"] in SECTION_I_FIELDS else "II"
            self.assertIn(field["value"], "\n".join(main[section]), field["key"])
        cover_paragraphs = [text_of(p) for p in
                            tree.find("w:body", NS)[0].findall(".//w:p", NS)]
        cover_labels = {
            "device_name": "Tên thiết bị:", "model": "Model:",
            "manufacturer": "Hãng sản xuất:", "serial_number": "Số máy/Serial Number:",
            "using_department": "Khoa/Phòng:", "direct_manager": "Người phụ trách:",
        }
        for key, label in cover_labels.items():
            value = next(f["value"] for f in data["fields"] if f["key"] == key)
            section = "I" if key in SECTION_I_FIELDS else "II"
            matching = [p for p in cover_paragraphs if p.startswith(label)]
            self.assertTrue(matching, key)
            for paragraph in matching:
                self.assertTrue(value in paragraph or
                                re.search(r"[Xx]em mục " + section + r"\b", paragraph), key)
        self.assertNotIn("xem phụ lục", text_of(tree).lower())

    def test_document_boxes_use_unicode_and_only_visible_linked_files_are_marked(self):
        data = synthetic_data()
        for item in data["documents"]:
            if item["key"] in ("QUICK_GUIDE", "CQ"):
                document = {"id": "QA-DOC-" + item["key"], "title": "QA file",
                            "classification": "DOCUMENT", "versions": []}
                item.update(document_id=document["id"], document=document,
                            status="CO_TAI_LIEU_CHUA_XAC_MINH")
                data["document_map"][item["key"]] = document["id"]
                data["registry"]["documents"].append(document)
        # A stale mapping or positive status without a visible document is not evidence.
        data["document_map"]["CO"] = "QA-HIDDEN-DOCUMENT"
        data["documents"][1]["status"] = "CO_TAI_LIEU_CHUA_XAC_MINH"
        tree, _ = self.render(data)
        table = tree.find("w:body", NS).findall("w:tbl", NS)[0]
        self.assertFalse(table.findall(".//w:sym", NS), "No Wingdings-only checkbox glyphs")
        cells = table.xpath("./w:tr/w:tc", namespaces=NS)
        self.assertEqual(len(cells), len(data["documents"]))
        for cell, document in zip(cells, data["documents"]):
            expected = "■" if document["document"] is not None else "□"
            glyphs = [c for c in text_of(cell) if c in "□■"]
            self.assertEqual(glyphs, [expected], document["key"])
        self.assertNotIn("QA-HIDDEN-DOCUMENT", text_of(tree))
        self.assertNotIn("đã xác minh", text_of(table).lower())
        self.assertNotIn("đã xác nhận", text_of(table).lower())

    def test_operational_qr_uses_exact_url_image_and_external_hyperlinks(self):
        url = "https://cmms.example.test/so-ly-lich/QA-DEVICE-0001"
        data = synthetic_data(qr_url=url)
        expected_png = qr_png(url)
        with patch("cmms.logbook.qr_png", return_value=expected_png) as generator:
            tree, files = self.render(data)
        generator.assert_called_once_with(url)
        self.assertEqual(files["word/media/image2.png"], expected_png)
        with Image.open(io.BytesIO(files["word/media/image2.png"])) as image:
            decoded = zxingcpp.read_barcode(image)
        self.assertIsNotNone(decoded, "The embedded operational QR must decode")
        self.assertEqual(decoded.text, url)
        relationships = etree.fromstring(files["word/_rels/document.xml.rels"])
        hyperlinks = {rel.get("Id"): rel for rel in relationships
                      if rel.get("Type", "").endswith("/hyperlink")}
        self.assertTrue(hyperlinks, "The QR must have a clickable link to the same record")
        referenced = set(tree.xpath("//@r:id", namespaces=NS))
        self.assertTrue(set(hyperlinks) & referenced)
        for rel in hyperlinks.values():
            self.assertEqual(rel.get("Target"), url)
            self.assertEqual(rel.get("TargetMode"), "External")
        text = text_of(tree).upper()
        for forbidden in ("QR MINH HỌA", "THỬ LOCAL", "CHƯA DÙNG VẬN HÀNH",
                          "PHẦN MỀM THAY BẰNG QR"):
            self.assertNotIn(forbidden, text)

    def test_loopback_qr_is_clearly_trial_and_still_links_to_exact_record(self):
        url = "http://127.0.0.1:8765/kiem-thu/so-ly-lich/QA-DEVICE-0001"
        tree, files = self.render(synthetic_data(qr_url=url))
        self.assertIn("THỬ", text_of(tree).upper())
        self.assertIn("LOCAL", text_of(tree).upper())
        self.assertEqual(files["word/media/image2.png"], qr_png(url))
        with Image.open(io.BytesIO(files["word/media/image2.png"])) as image:
            decoded = zxingcpp.read_barcode(image)
        self.assertIsNotNone(decoded, "The embedded trial QR must decode")
        self.assertEqual(decoded.text, url)
        relationships = etree.fromstring(files["word/_rels/document.xml.rels"])
        hyperlinks = [rel for rel in relationships
                      if rel.get("Type", "").endswith("/hyperlink")]
        self.assertTrue(hyperlinks)
        self.assertTrue(all(rel.get("Target") == url for rel in hyperlinks))

    def test_absent_qr_never_leaves_illustrative_qr_or_clickable_sample(self):
        with ZipFile(TEMPLATE) as archive:
            illustration = archive.read("word/media/image2.png")
        with patch("cmms.logbook.qr_png", side_effect=AssertionError("No URL supplied")):
            tree, files = self.render(synthetic_data(qr_url=None))
        self.assertNotIn(illustration, files.values())
        if "word/media/image2.png" in files:
            with Image.open(io.BytesIO(files["word/media/image2.png"])) as image:
                self.assertTrue(all(low == high for low, high in image.convert("RGB").getextrema()),
                                "An unused image slot must be blank, not an invented QR")
        relationships = etree.fromstring(files["word/_rels/document.xml.rels"])
        self.assertFalse([rel for rel in relationships
                          if rel.get("Type", "").endswith("/hyperlink")])
        self.assertNotIn("QR MINH HỌA", text_of(tree).upper())

    def test_large_histories_keep_every_column_and_allow_growing_continuation_rows(self):
        data = synthetic_data(history_count=35)
        tree, _ = self.render(data)
        tables = tree.find("w:body", NS).findall("w:tbl", NS)[1:]
        self.assertEqual(len(tables), len(HISTORY_COLUMNS))
        for table, (kind, columns) in zip(tables, HISTORY_COLUMNS.items()):
            rows = table.findall("w:tr", NS)
            repeated = rows[0].find("w:trPr/w:tblHeader", NS)
            self.assertIsNotNone(repeated, kind)
            self.assertNotIn(repeated.get(W + "val"), ("0", "false", "off"))
            records = data["histories"][kind]
            self.assertGreaterEqual(len(rows), len(records) + 1)
            for index, record in enumerate(records, 1):
                row = rows[index]
                actual = [text_of(cell) for cell in row.findall("w:tc", NS)]
                expected = [str(index)] + [record["values"][key] for key, _ in columns]
                self.assertEqual(actual, expected, f"{kind} row {index}")
                for height in row.findall("w:trPr/w:trHeight", NS):
                    self.assertNotEqual(height.get(W + "hRule"), "exact", kind)
            # Growth is content-driven; no arbitrary seven-page truncation is allowed.
            self.assertIn(records[-1]["values"][columns[-1][0]], text_of(table))
        self.assertNotIn(INTERNAL_SENTINEL, text_of(tree))

    def test_print_rows_are_black_serif_wrappable_and_ordinary_records_stay_together(self):
        data = synthetic_data(history_count=1)
        for records in data["histories"].values():
            for record in records:
                record["values"] = {key: "QA value" for key in record["values"]}
        tree, _ = self.render(data)
        for table in tree.find("w:body", NS).findall("w:tbl", NS)[1:]:
            row = table.findall("w:tr", NS)[1]
            self.assertIsNotNone(row.find("w:trPr/w:cantSplit", NS))
            self.assertFalse(row.findall(".//w:noWrap", NS))
            for run in row.findall(".//w:r", NS):
                self.assertEqual(run[0].tag, W + "rPr", "Run properties must precede text")
                props = run[0]
                self.assertEqual(props.find("w:rFonts", NS).get(W + "ascii"), "Times New Roman")
                self.assertEqual(props.find("w:color", NS).get(W + "val"), "000000")
                self.assertEqual(props.find("w:sz", NS).get(W + "val"), "26")

    def test_over_page_height_row_can_continue_without_clipping_source_content(self):
        data = synthetic_data(history_count=1)
        value = "START " + "Unusually long record " * 200 + " END"
        data["histories"]["REPAIR"][0]["values"]["result"] = value
        tree, _ = self.render(data)
        row = tree.find("w:body", NS).findall("w:tbl", NS)[2].findall("w:tr", NS)[1]
        self.assertIsNone(row.find("w:trPr/w:cantSplit", NS))
        self.assertIn(value, text_of(row))

    def test_populated_history_transitions_do_not_have_standalone_page_breaks(self):
        tree, _ = self.render(synthetic_data(history_count=1))
        body = tree.find("w:body", NS)
        for table, title in zip(body.findall("w:tbl", NS)[1:3], SECTION_HEADINGS[-2:]):
            heading = next(p for p in body.findall("w:p", NS) if text_of(p) == title)
            self.assertIsNotNone(heading.find("w:pPr/w:pageBreakBefore", NS))
            self.assertEqual(list(body)[body.index(table)+1:body.index(heading)], [])

    def test_rendering_does_not_mutate_business_detail_json_or_open_database(self):
        data = synthetic_data(populated=True, history_count=2)
        before = copy.deepcopy(data)
        before_json = json.dumps(data, ensure_ascii=False, sort_keys=True)
        with patch("cmms.logbook.connect", side_effect=AssertionError("Renderer is pure")):
            self.render(data)
        self.assertEqual(data, before)
        self.assertEqual(json.dumps(data, ensure_ascii=False, sort_keys=True), before_json)

    def test_modified_template_is_rejected_before_rendering(self):
        with tempfile.TemporaryDirectory(prefix="QA_LOGBOOK_TEMPLATE_") as temporary:
            altered = Path(temporary) / "altered.docx"
            altered.write_bytes(TEMPLATE.read_bytes() + b"QA unauthorized template edit")
            with self.assertRaises(Error) as raised:
                export_docx(altered, synthetic_data())
        self.assertEqual(raised.exception.status, 409)
        self.assertIn("SHA", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
