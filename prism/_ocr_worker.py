"""Render and recognize one scanned PDF page in an isolated process."""

from contextlib import closing
import json
import math
import sys
from time import monotonic

from _scan_deskew import aligned, estimate_deskew, undo_deskew
from _scan_rotation import choose_orientation, oriented, original_bounds


MAX_PIXELS = 2_500_000
MAX_EDGE = 4096
MAX_LINES = 1500


def recognize(pdf_path, page_number, data_dir, language, mode, options):
    deadline = monotonic() + 14
    import pypdfium2 as pdfium
    from tesserocr import PSM, PyTessBaseAPI

    with closing(pdfium.PdfDocument(pdf_path)) as pdf, closing(pdf[page_number - 1]) as page:
        width, height = page.get_size()
        if not (math.isfinite(width) and math.isfinite(height) and min(width, height) > 0):
            raise ValueError("invalid page dimensions")
        # Leave one pixel on each axis for PDFium's integer rounding.
        scale = min(200 / 72, math.sqrt(MAX_PIXELS / ((width + 1) * (height + 1))), (MAX_EDGE - 1) / max(width, height))
        with closing(page.render(scale=scale, grayscale=True)) as bitmap:
            segmentation = PSM.SINGLE_BLOCK if mode == "tables" else PSM.AUTO
            with bitmap.to_pil() as image, PyTessBaseAPI(path=data_dir, lang=language, psm=segmentation) as engine:
                x_scale, y_scale = width / image.width, height / image.height
                if mode == "regions":
                    return [
                        _read_crop(engine, image, bounds, x_scale, y_scale, data_dir, language, deadline)
                        if monotonic() < deadline else None
                        for bounds in options
                    ]

                if mode == "tables":
                    from _scan_tables import recognize_tables

                    rotation, skew = options or (0, 0)
                    with oriented(image, rotation) as corrected, aligned(corrected, skew) as straight:
                        before, after = corrected.size, straight.size
                        result = recognize_tables(straight, engine, 1, 1, deskewed=bool(skew))
                    for table in result["tables"]:
                        for row in table:
                            row["cell_bounds"] = [
                                _source_bounds(box, rotation, skew, image.size, before, after, x_scale, y_scale)
                                if box else None for box in row["cell_bounds"]
                            ]
                    return result
                lines = _read_aligned(engine, image, data_dir, language, deadline)
                for line in lines:
                    line["bounds"] = original_bounds(line["bounds"], 0, image.size, x_scale, y_scale)
                return lines


def _source_bounds(box, rotation, skew, size, before, after, x_scale=1, y_scale=1):
    return original_bounds(undo_deskew(box, skew, before, after), rotation, size, x_scale, y_scale)


def _read_aligned(engine, image, data_dir, language, deadline):
    rotation, lines = choose_orientation(image, lambda pixels: _read_lines(engine, pixels), data_dir, language, deadline)
    skew = 0
    with oriented(image, rotation) as corrected:
        before = after = corrected.size
        if monotonic() < deadline and not any(code.endswith("_vert") for code in language.split("+")):
            correction = estimate_deskew(corrected)
            if correction and monotonic() < deadline:
                with aligned(corrected, correction) as straight:
                    candidate = _read_lines(engine, straight)
                    if candidate:
                        skew, lines, after = correction, candidate, straight.size
    for line in lines:
        line["bounds"] = _source_bounds(line["bounds"], rotation, skew, image.size, before, after)
        line["ocr_rotation_degrees"] = rotation
        line["ocr_deskew_degrees"] = skew
    return lines


def _read_crop(engine, image, bounds, x_scale, y_scale, data_dir, language, deadline):
    left, top, right, bottom = bounds
    x0 = max(0, math.floor(left * image.width))
    y0 = max(0, math.floor(top * image.height))
    x1 = min(image.width, math.ceil(right * image.width))
    y1 = min(image.height, math.ceil(bottom * image.height))
    if x1 <= x0 or y1 <= y0:
        return []
    with image.crop((x0, y0, x1, y1)) as crop:
        lines = _read_aligned(engine, crop, data_dir, language, deadline)
    for line in lines:
        left, top, right, bottom = line["bounds"]
        line["bounds"] = original_bounds(
            (left + x0, top + y0, right + x0, bottom + y0), 0, image.size, x_scale, y_scale
        )
    return lines


def _read_lines(engine, image):
    from tesserocr import RIL, iterate_level

    engine.SetImage(image)
    engine.Recognize()
    iterator = engine.GetIterator()
    if iterator is None:
        return []
    lines = []
    for line in iterate_level(iterator, RIL.TEXTLINE):
        bounds = line.BoundingBox(RIL.TEXTLINE)
        if not bounds:
            continue
        text = (line.GetUTF8Text(RIL.TEXTLINE) or "").strip()
        if text:
            lines.append({
                "text": text,
                "bounds": bounds,
                "ocr_confidence": round(line.Confidence(RIL.TEXTLINE), 1),
            })
        if len(lines) >= MAX_LINES:
            raise RuntimeError("OCR exceeded the line limit")
    return lines


if __name__ == "__main__":
    pdf_path, page, data_dir, language, mode, *options = sys.argv[1:]
    settings = json.loads(options[0]) if options else None
    print(json.dumps(recognize(pdf_path, int(page), data_dir, language, mode, settings)))
