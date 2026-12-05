"""Estimate and undo small scan angles using a reduced grayscale image."""

from contextlib import nullcontext
from math import cos, radians, sin

from PIL import Image


SEARCH_DEGREES = 6


def _row_score(mask):
    width, height = mask.size
    pixels = mask.tobytes()
    counts = [pixels.count(255, offset, offset + width) for offset in range(0, width * height, width)]
    ink = sum(counts)
    return sum(count * count for count in counts) / ink if ink else 0


def _rotated_score(mask, angle):
    with mask.rotate(angle, resample=Image.Resampling.NEAREST, expand=True, fillcolor=0) as rotated:
        return _row_score(rotated)


def estimate_deskew(image):
    with image.convert("L") as thumbnail:
        thumbnail.thumbnail((640, 640), Image.Resampling.LANCZOS)
        width, height = thumbnail.size
        if min(width, height) < 80:
            return 0
        x, y = width // 32, height // 32
        with thumbnail.crop((x, y, width - x, height - y)) as inset:
            with inset.point([255] * 155 + [0] * 101) as mask:
                ink = mask.histogram()[255]
                if not 80 <= ink <= mask.width * mask.height / 2:
                    return 0
                baseline = _row_score(mask)
                angle, best = 0, baseline
                for test in range(-SEARCH_DEGREES, SEARCH_DEGREES + 1):
                    if test:
                        score = _rotated_score(mask, test)
                        if score > best:
                            angle, best = test, score
                refined = angle
                for delta in (-0.75, -0.5, -0.25, 0.25, 0.5, 0.75):
                    test = angle + delta
                    if abs(test) > SEARCH_DEGREES:
                        continue
                    score = _rotated_score(mask, test)
                    if score > best:
                        refined, best = test, score
                return refined if abs(refined) >= 0.5 and best >= 1.14 * baseline else 0


def aligned(image, degrees):
    return (image.rotate(degrees, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
            if degrees else nullcontext(image))


def undo_deskew(box, degrees, before, after):
    if not degrees:
        return box
    left, top, right, bottom = box
    width, height = before
    expanded_width, expanded_height = after
    theta = radians(degrees)
    cosine, sine = cos(theta), sin(theta)
    points = []
    for u, v in ((left, top), (left, bottom), (right, top), (right, bottom)):
        x, y = u - expanded_width / 2, v - expanded_height / 2
        points.append((cosine * x - sine * y + width / 2, sine * x + cosine * y + height / 2))
    xs, ys = zip(*points)
    return max(0, min(xs)), max(0, min(ys)), min(width, max(xs)), min(height, max(ys))
