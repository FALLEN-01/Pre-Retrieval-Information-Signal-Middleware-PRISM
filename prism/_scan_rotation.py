"""Recover right-angle scans and map evidence back to the original page."""

from contextlib import nullcontext
from pathlib import Path
from time import monotonic

from PIL import Image


ROTATIONS = {
    90: Image.Transpose.ROTATE_90,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_270,
}


def oriented(image, rotation):
    return image.transpose(ROTATIONS[rotation]) if rotation else nullcontext(image)


def original_bounds(box, rotation, size, x_scale, y_scale):
    left, top, right, bottom = box
    width, height = size
    if rotation == 90:
        left, top, right, bottom = width - bottom, left, width - top, right
    elif rotation == 180:
        left, top, right, bottom = width - right, height - bottom, width - left, height - top
    elif rotation == 270:
        left, top, right, bottom = top, height - right, bottom, height - left
    return [round(left * x_scale, 2), round(top * y_scale, 2),
            round(right * x_scale, 2), round(bottom * y_scale, 2)]


def osd_rotation(image, data_dir):
    if not (Path(data_dir) / "osd.traineddata").is_file():
        return None
    from tesserocr import PSM, PyTessBaseAPI

    try:
        with PyTessBaseAPI(path=data_dir, lang="osd", psm=PSM.OSD_ONLY) as engine:
            engine.SetImage(image)
            result = engine.DetectOrientationScript()
    except RuntimeError:
        return None
    if result and result["orient_conf"] >= 15 and result["orient_deg"] in {0, *ROTATIONS}:
        # Tesseract reports observed clockwise rotation. Pillow applies the correction counterclockwise.
        return result["orient_deg"]
    return None


def _score(lines):
    score = 0
    for line in lines:
        characters = sum(char.isalnum() for char in line["text"])
        left, top, right, bottom = line["bounds"]
        if characters >= 4 and bottom - top <= (right - left) * 1.2:
            score += characters * max(0, line["ocr_confidence"] - 50)
    return score


def choose_orientation(image, read, data_dir, language, deadline):
    original = read(image)
    if any(code.endswith("_vert") for code in language.split("+")):
        return 0, original
    observed = osd_rotation(image, data_dir) if monotonic() < deadline else None
    original_score = _score(original)
    if observed == 0 or (observed is None and original_score >= 1000):
        return 0, original

    preferred = [observed] if observed in ROTATIONS else list(ROTATIONS)
    best_rotation, best_lines, best_score = 0, original, original_score
    for rotation in preferred:
        if monotonic() >= deadline:
            break
        with oriented(image, rotation) as corrected:
            lines = read(corrected)
        score = _score(lines)
        if score > best_score:
            best_rotation, best_lines, best_score = rotation, lines, score
    if best_rotation and best_score >= max(100, original_score * 1.2):
        return best_rotation, best_lines
    return 0, original
