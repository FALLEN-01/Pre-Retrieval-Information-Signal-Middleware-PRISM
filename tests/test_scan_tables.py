from contextlib import closing
from io import BytesIO

from PIL import Image, ImageDraw
import pypdfium2
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

import prism
from prism import ocr
from prism._scan_tables import find_borderless_grids, find_grids


def test_grid_keeps_boundaries_and_horizontal_header_spans():
    with Image.new("L", (500, 400), "white") as image:
        draw = ImageDraw.Draw(image)
        for y in (60, 110, 160, 210):
            draw.line((60, y, 440, y), fill=0, width=3)
        draw.line((60, 60, 60, 210), fill=0, width=3)
        draw.line((440, 60, 440, 210), fill=0, width=3)
        draw.line((240, 110, 240, 210), fill=0, width=3)
        grids, issue = find_grids(image)
    assert issue is None
    assert len(grids) == 1
    assert grids[0][0] == [(60, 60, 440, 110), None]
    assert grids[0][1] == [(60, 110, 240, 160), (240, 110, 440, 160)]


def test_parallel_fragments_do_not_create_rows_or_columns():
    with Image.new("L", (500, 400), "white") as image:
        draw = ImageDraw.Draw(image)
        for y in (60, 110, 160, 210):
            draw.line((60, y, 440, y), fill=0, width=1)
        for x in (60, 240, 440):
            draw.line((x, 60, x, 210), fill=0, width=1)
        draw.line((170, 113, 400, 113), fill=0, width=1)
        draw.line((260, 137, 260, 164), fill=0, width=1)
        grids, issue = find_grids(image)
    assert issue is None
    assert len(grids) == 1
    assert all(len(row) == 2 for row in grids[0])
    assert len(grids[0]) == 3


def _scanned_grading_table():
    original = BytesIO()
    native = canvas.Canvas(original, pagesize=(600, 800))
    native.grid([60, 235, 400, 540], [500, 545, 590, 635])
    native.setFont("Helvetica", 16)
    for y, row in [
        (605, ("Category", "Internal", "Final")),
        (560, ("Remember", "20", "20")),
        (515, ("Apply", "60", "60")),
    ]:
        for x, value in zip((75, 250, 415), row):
            native.drawString(x, y, value)
    native.save()

    image_only = BytesIO()
    scanned = canvas.Canvas(image_only, pagesize=(600, 800))
    with closing(pypdfium2.PdfDocument(original.getvalue())) as pdf, closing(pdf[0]) as page:
        with closing(page.render(scale=2)) as bitmap, bitmap.to_pil() as image:
            scanned.drawImage(ImageReader(image), 0, 0, width=600, height=800)
    scanned.save()
    return image_only.getvalue()


def test_real_ocr_returns_scanned_cells_with_column_order(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    if ocr.configuration(tmp_path) is None:
        pytest.skip("optional Tesseract engine and English data are not installed")
    payload = _scanned_grading_table()
    receipt = prism.add_file(payload, filename="grading.pdf")
    assert receipt["scan_table_counts"] == {"1": 1}, receipt["scan_table_issues"]
    row = next(row for row in prism.prepare("Apply Internal Final 60")
               if row.get("extraction") == "ocr_grid" and row["cells"][0] == "Apply")
    assert row["page"] == 1
    assert row["first_row"] == ["Category", "Internal", "Final"]
    assert row["cells"] == ["Apply", "60", "60"]
    assert row["cell_status"] == ["recognized", "recognized", "recognized"]
    assert row["cell_bounds"][0][0] < row["cell_bounds"][1][0] < row["cell_bounds"][2][0]
    assert prism.add_file(payload, filename="grading.pdf") == receipt
    assert sum(item["evidence_id"] == row["evidence_id"] for item in prism.prepare("Apply 60")) == 1



def test_table_worker_failure_preserves_existing_ocr(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    monkeypatch.setattr(ocr, "configuration", lambda root: (root, "eng"))
    monkeypatch.setattr(ocr, "scan_page", lambda *args: ([
        {"text": "Apply grade remains searchable", "bounds": [10, 10, 100, 20], "ocr_confidence": 90}
    ], None))
    monkeypatch.setattr(ocr, "scan_tables", lambda *args: (None, "timeout"))
    source = _scanned_grading_table()
    receipt = prism.add_file(source, filename="retry.pdf")
    assert receipt["scan_table_issues"] == {"1": "timeout"}
    original = prism.prepare("remains searchable")[0]

    monkeypatch.setattr(ocr, "scan_tables", lambda *args: ({"tables": [], "issue": None}, None))
    receipt = prism.add_file(source, filename="retry.pdf")
    assert receipt["scan_table_counts"] == {"1": 0}
    assert receipt["scan_table_issues"] == {}
    assert prism.prepare("remains searchable") == [original]



def test_ambiguous_gutter_returns_an_issue_instead_of_inventing_cells():
    rows = [
        [("Category", 40, 106), ("Amount", 250, 312)],
        [("Initial inspection and corrective steps", 40, 220), ("10", 250, 269)],
        [("Review", 40, 102), ("20", 250, 269)],
        [("Approval", 40, 110), ("30", 250, 269)],
    ]
    words = [(text, (left, 40 + i * 36, right, 56 + i * 36))
             for i, row in enumerate(rows) for text, left, right in row]
    assert find_borderless_grids(words, (500, 400)) == ([], "uncertain_borderless_layout")


def test_regular_wide_spacing_still_qualifies_as_a_numeric_table():
    rows = [
        [("Category", 40, 106), ("Amount", 250, 312)],
        [("Inspection", 40, 110), ("10", 250, 269)],
        [("Review", 40, 102), ("20", 250, 269)],
        [("Approval", 40, 110), ("30", 250, 269)],
    ]
    words = [(text, (left, 40 + i * 60, right, 56 + i * 60))
             for i, row in enumerate(rows) for text, left, right in row]
    grids, issue = find_borderless_grids(words, (500, 400))
    assert issue is None
    assert len(grids) == 1
    assert len(grids[0]) == 4


def _scan_without_rules():
    original = BytesIO()
    native = canvas.Canvas(original, pagesize=(600, 800))
    native.setFont("Helvetica", 18)
    for y, row in [
        (640, ("Category", "Internal", "Final")),
        (600, ("Planning", "12", "8")),
        (560, ("Execution", "", "25")),
        (520, ("Review", "36", "10")),
        (480, ("Total", "48", "43")),
    ]:
        for x, value in zip((65, 250, 425), row):
            native.drawString(x, y, value)
    native.showPage()
    native.setFont("Helvetica", 14)
    for y, left, right in [
        (650, "The local search starts here.", "The second column describes the process."),
        (620, "Source pages remain available.", "The model reads the selected evidence."),
        (590, "This paragraph continues down.", "The original question stays unchanged."),
        (560, "Each passage keeps its source.", "The developer can verify the result."),
    ]:
        native.drawString(55, y, left)
        native.drawString(315, y, right)
    native.showPage()
    native.setFont("Helvetica", 16)
    for number, instruction in enumerate([
        "Read the instructions", "Check the source", "Record the results", "Review the output"
    ], 1):
        y = 670 - number * 37
        native.drawString(65, y, str(number))
        native.drawString(125, y, instruction)
    native.save()

    image_only = BytesIO()
    scan = canvas.Canvas(image_only, pagesize=(600, 800))
    with closing(pypdfium2.PdfDocument(original.getvalue())) as pdf:
        for item in pdf:
            with closing(item) as page, closing(page.render(scale=2)) as bitmap, bitmap.to_pil() as image:
                scan.drawImage(ImageReader(image), 0, 0, width=600, height=800)
                scan.showPage()
    scan.save()
    return image_only.getvalue()


def test_real_ocr_recovers_borderless_numeric_table_without_turning_prose_into_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    if ocr.configuration(tmp_path) is None:
        pytest.skip("optional Tesseract engine and English data are not installed")
    receipt = prism.add_file(_scan_without_rules(), filename="borderless.pdf")
    assert receipt["scan_table_counts"] == {"1": 1, "2": 0, "3": 0}, receipt["scan_table_issues"]
    row = next(row for row in prism.prepare("Execution Internal Final 25")
               if row.get("table_layout") == "borderless" and row["cells"][0] == "Execution")
    assert row["page"] == 1
    assert row["first_row"] == ["Category", "Internal", "Final"]
    assert row["cells"] == ["Execution", "", "25"]
    assert row["cell_status"] == ["recognized", "blank", "recognized"]
    assert row["cell_bounds"][1][0] > row["cell_bounds"][0][0]
    assert prism.get_table(row["table_id"])["rows"][2]["table_layout"] == "borderless"
    assert "Execution,,25" in prism.prepare_table(row["table_id"], rows=[3], columns=[2, 3])
    assert any(row["kind"] == "ocr_text" and row["page"] == 2 for row in prism.prepare("source passages developer"))
    assert any(row["kind"] == "ocr_text" and row["page"] == 3 for row in prism.prepare("record the results"))
