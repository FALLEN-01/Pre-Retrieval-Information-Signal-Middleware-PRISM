from contextlib import closing
from io import BytesIO
from pathlib import Path
import shutil

from PIL import Image, ImageDraw
import pypdfium2
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

import prism
from prism import ocr
from prism._scan_deskew import estimate_deskew, undo_deskew
from prism._scan_rotation import original_bounds


@pytest.mark.parametrize(
    "rotation, observed",
    [(0, (40, 50, 150, 100)), (90, (50, 150, 100, 260)),
     (180, (150, 400, 260, 450)), (270, (400, 40, 450, 150))],
)
def test_right_angle_boxes_map_to_original_page(rotation, observed):
    assert original_bounds(observed, rotation, (300, 500), 0.5, 0.25) == [20, 12.5, 75, 25]


def _rotated_scan(clockwise, tilt=0):
    width, height = 500, 650
    upright = BytesIO()
    page = canvas.Canvas(upright, pagesize=(width, height))
    page.setFont("Helvetica-Bold", 20)
    page.drawString(42, 580, "Rotation calibration reference")
    page.setFont("Helvetica", 14)
    for y, line in [
        (538, "Verify the reference output before recording a reading."),
        (514, "Use the original scale markings to confirm alignment."),
        (490, "Record the original measurement and all units."),
        (466, "The standard checklist applies to both trials."),
        (442, "Changes in direction must be documented."),
        (418, "Retain the source reference for later review."),
    ]:
        page.drawString(42, y, line)
    page.grid([45, 250, 410], [230, 270, 310, 350])
    for y, label, value in [(324, "Parameter", "Reading"), (284, "Current limit", "23"),
                            (244, "Motor speed", "80")]:
        page.drawString(55, y, label)
        page.drawString(265, y, value)
    page.save()

    final = BytesIO()
    size = (height, width) if clockwise % 180 else (width, height)
    scanned = canvas.Canvas(final, pagesize=size)
    with closing(pypdfium2.PdfDocument(upright.getvalue())) as pdf, closing(pdf[0]) as source:
        with closing(source.render(scale=2)) as bitmap, bitmap.to_pil() as image:
            with image.rotate(-clockwise, expand=True) as rotated:
                with rotated.rotate(tilt, expand=True, fillcolor="white") as skewed:
                    width, height = skewed.width / 2, skewed.height / 2
                    scanned.setPageSize((width, height))
                    scanned.drawImage(ImageReader(skewed), 0, 0, width=width, height=height)
    scanned.save()
    return final.getvalue()


@pytest.mark.parametrize("clockwise", [90, 180, 270])
def test_local_ocr_recovers_rotated_text_and_preserves_page_bounds(tmp_path, monkeypatch, clockwise):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    config = ocr.configuration(tmp_path)
    if not config:
        pytest.skip("optional Tesseract engine and English data are not installed")
    if clockwise == 270:
        # Exercise the bounded search without optional orientation data.
        language_dir = tmp_path / "english-only"
        language_dir.mkdir()
        shutil.copyfile(Path(config[0]) / "eng.traineddata", language_dir / "eng.traineddata")
        monkeypatch.setenv("PRISM_TESSDATA_DIR", str(language_dir))
        monkeypatch.setenv("PRISM_OCR_LANG", "eng")

    receipt = prism.add_file(_rotated_scan(clockwise), filename="rotated.pdf")
    assert receipt["scan_rotations"] == {"1": clockwise}, receipt["ocr_issues"]
    hit = next(row for row in prism.prepare("rotation calibration reference")
               if row["kind"] == "ocr_text" and "calibration reference" in row["content"].lower())
    left, top, right, bottom = hit["bounds"]
    width, height = (650, 500) if clockwise % 180 else (500, 650)
    assert 0 < left < right < width and 0 < top < bottom < height
    assert (bottom - top > right - left) == bool(clockwise % 180)
    if clockwise == 90:
        table = next(row for row in prism.prepare("Current limit 23")
                     if row.get("extraction") == "ocr_grid" and row["cells"] == ["Current limit", "23"])
        assert table["ocr_rotation_degrees"] == 90
        assert table["cell_bounds"][0][1] < table["cell_bounds"][1][1]



@pytest.mark.parametrize("angle", [0, 3.25, -4.5])
def test_page_alignment_estimator(angle):
    with Image.new("L", (490, 610), "white") as raster:
        draw = ImageDraw.Draw(raster)
        for y in range(100, 520, 55):
            draw.line((50, y, 420, y), fill=0, width=3)
        with raster.rotate(angle, expand=True, fillcolor="white") as skewed:
            assert estimate_deskew(skewed) == pytest.approx(-angle, abs=0.5)


def test_deskew_expanded_canvas_preserves_page_center():
    x0, y0, x1, y1 = undo_deskew((195, 295, 205, 305), 5, (350, 550), (400, 600))
    assert (x0 + x1) / 2 == pytest.approx(175)
    assert (y0 + y1) / 2 == pytest.approx(275)


def test_real_local_ocr_recovers_skewed_table_with_original_coordinates(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    if ocr.configuration(tmp_path) is None:
        pytest.skip("optional Tesseract engine and English data are not installed")
    receipt = prism.add_file(_rotated_scan(0, 4), filename="tilted.pdf")
    assert receipt["scan_skews"]["1"] == pytest.approx(-4, abs=0.5)
    assert receipt["scan_table_counts"] == {"1": 1}, receipt["scan_table_issues"]
    hit = next(row for row in prism.prepare("Current limit 23")
               if row.get("extraction") == "ocr_grid" and row["cells"] == ["Current limit", "23"])
    assert hit["ocr_deskew_degrees"] == pytest.approx(-4, abs=0.5)
    first, second = hit["cell_bounds"]
    assert first[0] < second[0]
    assert first[1] > second[1] + 5
