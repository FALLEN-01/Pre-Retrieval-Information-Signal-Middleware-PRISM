from contextlib import closing
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace

from PIL import Image
import pypdfium2
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

import prism
from prism import image_regions, ocr


def _mixed_pdf(rotation=0):
    inset = BytesIO()
    raster_text = canvas.Canvas(inset, pagesize=(360, 110))
    raster_text.setFont("Helvetica-Bold", 21)
    raster_text.drawString(20, 65, "Calibration checkpoint")
    raster_text.drawString(20, 32, "Encoder frequency 240 Hz")
    raster_text.save()

    combined = BytesIO()
    document = canvas.Canvas(combined, pagesize=(600, 800))
    document.drawString(55, 745, "Native instrumentation setup")
    with closing(pypdfium2.PdfDocument(inset.getvalue())) as pdf, closing(pdf[0]) as page:
        with closing(page.render(scale=2)) as bitmap, bitmap.to_pil() as image:
            with image.rotate(-rotation, expand=True, fillcolor="white") as observed:
                document.drawImage(ImageReader(observed), 135, 250 if rotation else 425,
                                   width=observed.width / 2, height=observed.height / 2)
    with Image.new("L", (10, 10), "white") as logo:
        document.drawImage(ImageReader(logo), 40, 20, width=10, height=10)
    document.save()
    return combined.getvalue()


def test_catalog_bounds_candidates_and_reports_native_text_overlays():
    boxes = [(0, 0, 600, 800), *[(40, 40 + i * 36, 240, 70 + i * 36) for i in range(8)], (10, 10, 20, 20)]
    page = SimpleNamespace(
        bbox=(0, 0, 600, 800),
        cropbox=None,
        images=[dict(zip(("x0", "top", "x1", "bottom"), bounds)) for bounds in boxes],
        chars=[{"x0": 30, "x1": 40, "top": 400, "bottom": 410, "text": "A"}] * 100,
    )
    result = image_regions.catalog(page)
    statuses = [region["status"] for region in result["regions"]]
    assert statuses.count("pending") == 6
    assert statuses.count("region_limit") == 2
    assert statuses.count("small_region") == 1
    assert statuses.count("native_text_overlay") == 1


def test_existing_upload_gains_region_evidence_without_duplicate_native_records(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    monkeypatch.setattr(ocr, "configuration", lambda root: None)
    source = _mixed_pdf()
    receipt = prism.add_file(source, filename="mixed.pdf")
    initial = prism.prepare("Native instrumentation setup")[0]
    assert "unavailable" in [item["status"] for item in receipt["mixed_image_regions"]["1"]["regions"]]

    # Simulate a receipt persisted by the previous implementation.
    receipt.pop("mixed_image_regions")
    with closing(sqlite3.connect(tmp_path / "index.sqlite3")) as connection, connection:
        connection.execute("UPDATE documents SET receipt = ?", (json.dumps(receipt),))

    calls = []
    monkeypatch.setattr(ocr, "configuration", lambda root: (root, "eng"))

    def scan(path, page, config, bounds):
        assert len(bounds) == 1 and page == 1
        calls.append(page)
        return [[{"text": "Encoder frequency 240 Hz", "bounds": [150, 290, 385, 310],
                  "ocr_confidence": 92.0}]], None

    monkeypatch.setattr(ocr, "scan_regions", lambda *args: ([None], None))
    deferred = prism.add_file(source, filename="mixed.pdf")
    assert deferred["mixed_image_regions"]["1"]["regions"][0]["status"] == "page_budget"
    assert prism.prepare("Native instrumentation setup")[0] == initial

    monkeypatch.setattr(ocr, "scan_regions", scan)
    receipt = prism.add_file(source, filename="mixed.pdf")
    assert prism.add_file(source, filename="mixed.pdf") == receipt
    assert calls == [1]
    result = prism.prepare("encoder frequency")[0]
    assert result["kind"] == "ocr_image_text"
    assert result["page"] == 1
    assert result["image_bounds"] == [135.0, 265.0, 495.0, 375.0]
    assert prism.prepare("Native instrumentation setup")[0] == initial


def test_real_ocr_recovers_screenshot_text_without_replacing_native_text(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    if ocr.configuration(tmp_path) is None:
        pytest.skip("optional Tesseract engine and English data are not installed")
    receipt = prism.add_file(_mixed_pdf(), filename="mixed.pdf")
    image = next(row for row in prism.prepare("encoder frequency 240")
                 if row["kind"] == "ocr_image_text" and "240 Hz" in row["content"])
    x0, y0, x1, y1 = image["bounds"]
    assert 135 < x0 < x1 < 495 and 265 < y0 < y1 < 375
    assert image["page"] == 1
    assert any(row["kind"] == "text" for row in prism.prepare("Native instrumentation setup"))
    assert receipt["pages_without_text"] == []
    assert [region["status"] for region in receipt["mixed_image_regions"]["1"]["regions"]] == [
        "recognized", "small_region",
    ]



@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_real_ocr_aligns_rotated_embedded_image_and_preserves_source_bounds(tmp_path, monkeypatch, rotation):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    if ocr.configuration(tmp_path) is None:
        pytest.skip("optional Tesseract engine and English data are not installed")
    receipt = prism.add_file(_mixed_pdf(rotation), filename="rotated-image.pdf")
    region = receipt["mixed_image_regions"]["1"]["regions"][0]
    assert region["ocr_rotation_degrees"] == rotation
    hit = next(row for row in prism.prepare("encoder frequency 240")
               if row["kind"] == "ocr_image_text" and "240 Hz" in row["content"])
    left, top, right, bottom = hit["bounds"]
    x0, y0, x1, y1 = region["bounds"]
    assert x0 < left < right < x1 and y0 < top < bottom < y1
    assert (bottom - top > right - left) == bool(rotation % 180)
    assert hit["ocr_rotation_degrees"] == rotation
    assert receipt["pages_without_text"] == []
    assert prism.prepare("Native instrumentation setup")[0]["kind"] == "text"
