from contextlib import closing
from io import BytesIO
import subprocess

import pypdfium2
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

import prism
from prism import ocr


def _scanned_pdf():
    native = BytesIO()
    text = canvas.Canvas(native)
    text.setFont("Helvetica", 32)
    text.drawString(80, 700, "Robotics calibration checklist")
    text.drawString(80, 640, "Calibrate the position sensor.")
    text.save()

    mixed = BytesIO()
    result = canvas.Canvas(mixed)
    result.drawString(80, 700, "Native introduction page")
    result.showPage()
    with closing(pypdfium2.PdfDocument(native.getvalue())) as pdf, closing(pdf[0]) as page:
        with closing(page.render(scale=2)) as bitmap, bitmap.to_pil() as image:
            result.drawImage(ImageReader(image), 0, 0, width=595, height=842)
    result.save()
    return mixed.getvalue()


def test_reupload_fills_missing_ocr_and_preserves_existing_citations(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    monkeypatch.setattr(ocr, "configuration", lambda root: None)
    pdf = _scanned_pdf()
    receipt = prism.add_file(pdf, filename="scan.pdf")
    assert receipt["pages_without_text"] == [2]
    assert receipt["ocr_issues"] == {"2": "unavailable"}
    native_id = prism.prepare("introduction")[0]["evidence_id"]

    monkeypatch.setattr(ocr, "configuration", lambda root: (root, "eng"))
    calls = []

    def scan(path, page, config):
        calls.append(page)
        return [{"text": "Robotics calibration checklist", "bounds": [70, 80, 220, 120],
                 "ocr_confidence": 90.0}], None

    monkeypatch.setattr(ocr, "scan_page", scan)
    monkeypatch.setattr(ocr, "scan_tables", lambda *args: ({"tables": [], "issue": None}, None))
    receipt = prism.add_file(pdf, filename="scan.pdf")
    assert receipt["ocr_pages"] == [2]
    assert receipt["ocr_issues"] == {}
    match = prism.prepare("calibration checklist")[0]
    assert match["kind"] == "ocr_text"
    assert match["page"] == 2
    assert match["bounds"] == [70, 80, 220, 120]
    assert prism.prepare("introduction")[0]["evidence_id"] == native_id
    assert prism.add_file(pdf, filename="scan.pdf") == receipt
    assert calls == [2]


def test_scan_timeout_reports_failure_without_dropping_native_text(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    monkeypatch.setattr(ocr, "configuration", lambda root: (root, "eng"))

    def timeout(args, **options):
        assert options["timeout"] == ocr.PAGE_TIMEOUT_SECONDS
        assert options["env"]["OMP_THREAD_LIMIT"] == "1"
        raise subprocess.TimeoutExpired(args, options["timeout"])

    monkeypatch.setattr(ocr.subprocess, "run", timeout)
    receipt = prism.add_file(_scanned_pdf(), filename="scan.pdf")
    assert receipt["ocr_issues"] == {"2": "timeout"}
    assert receipt["scan_table_issues"] == {"2": "timeout"}
    assert receipt["ocr_pages"] == []
    assert prism.prepare("introduction")[0]["page"] == 1


def test_real_tesseract_recovers_known_image_only_text(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    if ocr.configuration(tmp_path) is None:
        pytest.skip("optional Tesseract engine and English data are not installed")
    receipt = prism.add_file(_scanned_pdf(), filename="scan.pdf")
    assert receipt["ocr_pages"] == [2], receipt["ocr_issues"]
    row = next(row for row in prism.prepare("position sensor") if "position sensor" in row["content"].lower())
    assert row["source"] == "scan.pdf"
    assert row["page"] == 2
    left, top, right, bottom = row["bounds"]
    assert 0 < left < right < 595 and 0 < top < bottom < 842
