"""Detect scanned table layouts and recognize bounded cell crops."""

from contextlib import nullcontext
from dataclasses import dataclass
import re
from statistics import median

from PIL import Image, ImageFilter, ImageOps


RULE_THRESHOLD = 168
DARK_THRESHOLD = 150
MAX_RULES = 240
MAX_CELLS = 120
RULE_TOLERANCE = 5
NUMBER = re.compile(r"[+−-]?[$€£₹]?\d[\d,.]*(?:\s*%)?")


@dataclass
class Rule:
    at: int
    start: int
    end: int
    last: int


def _rules(mask, minimum):
    width, height = mask.size
    data = mask.tobytes()
    pattern = re.compile(b"\xff{" + str(minimum).encode() + b",}")
    rules = []
    for position in range(height):
        offset = position * width
        for run in pattern.finditer(data, offset, offset + width):
            start, end = run.start() - offset, run.end() - offset
            for rule in reversed(rules):
                if position - rule.last > RULE_TOLERANCE:
                    continue
                if (abs(rule.start - start) <= RULE_TOLERANCE and
                        abs(rule.end - end) <= RULE_TOLERANCE):
                    rule.last = position
                    rule.start = min(rule.start, start)
                    rule.end = max(rule.end, end)
                    break
            else:
                rules.append(Rule(position, start, end, position))
                if len(rules) > MAX_RULES:
                    return None
    for rule in rules:
        rule.at = (rule.at + rule.last) // 2
    return rules


def _cross(horizontal, vertical):
    return (
        horizontal.start - RULE_TOLERANCE <= vertical.at <= horizontal.end + RULE_TOLERANCE
        and vertical.start - RULE_TOLERANCE <= horizontal.at <= vertical.end + RULE_TOLERANCE
    )


def _components(horizontal, vertical):
    rows_to_cols = [[j for j, col in enumerate(vertical) if _cross(row, col)] for row in horizontal]
    cols_to_rows = [[] for _ in vertical]
    for i, neighbors in enumerate(rows_to_cols):
        for j in neighbors:
            cols_to_rows[j].append(i)

    missing = set(range(len(horizontal)))
    while missing:
        pending = [min(missing)]
        component_rows, component_cols = set(), set()
        while pending:
            row = pending.pop()
            if row in component_rows:
                continue
            component_rows.add(row)
            for col in rows_to_cols[row]:
                if col not in component_cols:
                    component_cols.add(col)
                    pending.extend(cols_to_rows[col])
        missing.difference_update(component_rows)
        if len(component_rows) >= 3 and len(component_cols) >= 3:
            yield [horizontal[i] for i in sorted(component_rows)], [vertical[j] for j in sorted(component_cols)]


def _layout(rows, columns):
    rows = sorted(rows, key=lambda rule: rule.at)
    bands = list(zip(rows, rows[1:]))
    columns = sorted(
        (col for col in columns if any(_cross(top, col) and _cross(bottom, col) for top, bottom in bands)),
        key=lambda rule: rule.at,
    )
    distinct = []
    for col in columns:
        if distinct and col.at - distinct[-1].at <= RULE_TOLERANCE:
            previous = distinct[-1]
            if col.end - col.start > previous.end - previous.start:
                distinct[-1] = col
        else:
            distinct.append(col)
    columns = distinct
    if len(columns) < 3:
        return None
    left, right = columns[0], columns[-1]
    full_rows = [row for row in rows if _cross(row, left) and _cross(row, right)]
    if any(all(abs(row.at - edge.at) > RULE_TOLERANCE for edge in full_rows) for row in rows):
        return None
    if len(full_rows) < 3:
        return None
    # A missing top or bottom rule cannot silently cut rows off a table.
    if any(abs(col.start - full_rows[0].at) > 2 * RULE_TOLERANCE or
           abs(col.end - full_rows[-1].at) > 2 * RULE_TOLERANCE for col in (left, right)):
        return None
    grid = []
    for top, bottom in zip(full_rows, full_rows[1:]):
        if bottom.at - top.at < 10:
            return None
        boundaries = [i for i, col in enumerate(columns) if _cross(top, col) and _cross(bottom, col)]
        if not boundaries or boundaries[0] != 0 or boundaries[-1] != len(columns) - 1:
            return None
        cells = [None] * (len(columns) - 1)
        for start, end in zip(boundaries, boundaries[1:]):
            if columns[end].at - columns[start].at < 10:
                return None
            cells[start] = (columns[start].at, top.at, columns[end].at, bottom.at)
        grid.append(cells)
    return grid


def find_grids(image, *, deskewed=False):
    """Return supported cell layouts plus any reason extraction was incomplete."""
    with image.convert("L") as gray, gray.point([255] * RULE_THRESHOLD + [0] * (256 - RULE_THRESHOLD)) as mask:
        # Resampling a tilted scan can leave one-pixel gaps in thin rules.
        repair = mask.filter(ImageFilter.MaxFilter(3)) if deskewed else nullcontext(mask)
        with repair as ink:
            horizontal = _rules(ink, max(40, ink.width // 12))
            with ink.transpose(Image.Transpose.TRANSPOSE) as rotated:
                vertical = _rules(rotated, max(24, ink.height // 55))
    if horizontal is None or vertical is None:
        return [], "rule_limit"
    grids = []
    issue = None
    for rows, columns in _components(horizontal, vertical):
        grid = _layout(rows, columns)
        if grid is None:
            issue = "unsupported_layout"
        else:
            grids.append(grid)
    return grids, issue


def _contains(box, word):
    left, top, right, bottom = word[1]
    x, y = (left + right) / 2, (top + bottom) / 2
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _grid_bounds(grid):
    boxes = [box for row in grid for box in row if box]
    return (min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes))


def _word_blocks(words, size, excluded):
    words = [word for word in words if not any(_contains(box, word) for box in excluded)]
    if not words:
        return
    typical = median(y1 - y0 for _, (_, y0, _, y1) in words)
    if typical < 4:
        return

    def center(word):
        return (word[1][1] + word[1][3]) / 2

    rows = []
    for word in sorted(words, key=center):
        if not rows or center(word) - center(rows[-1][0]) > 0.55 * typical:
            rows.append([])
        rows[-1].append(word)

    gap = max(18, 1.55 * typical, 0.018 * size[0])
    block = []
    for row in rows:
        runs = []
        right = -gap
        for word in sorted(row, key=lambda w: w[1][0]):
            if not runs or word[1][0] - right >= gap:
                runs.append([])
            runs[-1].append(word)
            right = max(right, word[1][2])
        if block and (len(runs) < 2 or center(row[0]) - center(block[-1][0][0]) > 4.5 * typical):
            yield block
            block = []
        if len(runs) >= 2:
            block.append(runs)
    if block:
        yield block


def _text(words):
    return " ".join(text for text, _ in words)


def _column_layout(block, size):
    header = block[0]
    if len(header) > 8 or any(NUMBER.fullmatch(_text(run)) for run in header):
        return None
    splits = [round((before[-1][1][2] + after[0][1][0]) / 2) for before, after in zip(header, header[1:])]
    body = []
    for row in block[1:]:
        columns = [[] for _ in header]
        for run in row:
            left = run[0][1][0]
            right = max(word[1][2] for word in run)
            if any(left < split < right for split in splits):
                return None
            column = sum(split <= left for split in splits)
            if columns[column]:
                return None
            columns[column] = run
        if not columns[0] or len(columns[0]) > 8 or NUMBER.fullmatch(_text(columns[0])):
            return None
        body.append(columns)
    if not any(
        sum(bool(cell) for cell in column) >= 3
        and all(not cell or NUMBER.fullmatch(_text(cell)) for cell in column)
        for column in list(zip(*body))[1:]
    ):
        return None

    words_by_row = [[word for run in row for word in run] for row in block]
    tops = [min(word[1][1] for word in row) for row in words_by_row]
    bottoms = [max(word[1][3] for word in row) for row in words_by_row]
    if any(a >= b for a, b in zip(bottoms, tops[1:])):
        return None
    steps = [next_top - top for top, next_top in zip(tops, tops[1:])]
    spacing = median(steps)
    if any(step < 0.5 * spacing or step > 1.6 * spacing for step in steps):
        return None

    words = [word for row in words_by_row for word in row]
    width, height = size
    xs = [max(0, min(word[1][0] for word in words) - 8), *splits,
          min(width, max(word[1][2] for word in words) + 8)]
    ys = [max(0, tops[0] - 8), *[round((a + b) / 2) for a, b in zip(bottoms, tops[1:])],
          min(height, bottoms[-1] + 8)]
    if any(b - a < 10 for edges in (xs, ys) for a, b in zip(edges, edges[1:])):
        return None
    return [[(left, top, right, bottom) for left, right in zip(xs, xs[1:])]
            for top, bottom in zip(ys, ys[1:])]


def find_borderless_grids(words, size, excluded=()):
    grids, issue = [], None
    for block in _word_blocks(words, size, excluded):
        if len(block) < 4:
            continue
        # Support labelled numeric tables. Avoid treating aligned prose or numbered lists as cells.
        numeric_rows = sum(
            not NUMBER.fullmatch(_text(row[0])) and any(NUMBER.fullmatch(_text(run)) for run in row[1:])
            for row in block[1:]
        )
        if numeric_rows < 3:
            continue
        grid = _column_layout(block, size)
        if grid is None:
            issue = "uncertain_borderless_layout"
        else:
            grids.append(grid)
    return grids, issue


def _page_words(image, engine):
    from tesserocr import PSM, RIL, iterate_level

    engine.SetPageSegMode(PSM.SPARSE_TEXT)
    engine.SetImage(image)
    engine.Recognize()
    iterator = engine.GetIterator()
    if iterator is None:
        return []
    words = []
    for word in iterate_level(iterator, RIL.WORD):
        box = word.BoundingBox(RIL.WORD)
        if box:
            text = (word.GetUTF8Text(RIL.WORD) or "").strip()
            if text:
                words.append((text, box))
    return words


def _recognize_cell(image, border, engine, deskewed):
    if border is None:
        return None, None, "merged"
    left, top, right, bottom = border
    with image.crop((left + 3, top + 3, right - 3, bottom - 3)) as crop:
        with crop.point([255] * DARK_THRESHOLD + [0] * (256 - DARK_THRESHOLD)) as mask:
            if mask.histogram()[255] < 6:
                return "", None, "blank"
            ink_bounds = mask.getbbox()
        with crop.crop(ink_bounds) as ink:
            from tesserocr import PSM

            short = deskewed and ink.height < 28
            scale = min(3, 28 / ink.height) if short else 1
            resize = ink.resize((round(ink.width * scale), round(ink.height * scale)),
                                Image.Resampling.BICUBIC) if short else nullcontext(ink)
            with resize as pixels, ImageOps.expand(pixels, border=9, fill="white") as text_image:
                engine.SetPageSegMode(PSM.SINGLE_LINE if short else PSM.SINGLE_BLOCK)
                engine.SetImage(text_image)
                text = " ".join(engine.GetUTF8Text().split())
            if not text:
                return None, None, "unrecognized"
            confidence = engine.MeanTextConf()
            return text, confidence, "recognized" if confidence >= 45 else "low_confidence"


def recognize_tables(image, engine, x_scale, y_scale, *, deskewed=False):
    grids, issue = find_grids(image, deskewed=deskewed)
    layouts = [(grid, "ruled") for grid in grids]
    if issue is None:
        borderless, issue = find_borderless_grids(
            _page_words(image, engine), image.size, [_grid_bounds(grid) for grid in grids]
        )
        layouts.extend((grid, "borderless") for grid in borderless)
    output = []
    used = 0
    for grid, layout in layouts:
        count = sum(cell is not None for row in grid for cell in row)
        if used + count > MAX_CELLS:
            issue = "cell_limit"
            continue
        used += count
        rows = []
        for boxes in grid:
            values, confidence, status = zip(*(_recognize_cell(image, box, engine, deskewed) for box in boxes))
            # Coordinates use the same rendered page space as OCR text.
            bounds = [
                [round(b * scale, 2) for b, scale in zip(box, (x_scale, y_scale, x_scale, y_scale))] if box else None
                for box in boxes
            ]
            rows.append({"cells": values, "cell_bounds": bounds, "cell_confidence": confidence,
                         "cell_status": status, "table_layout": layout})
        if any(any(value for value in row["cells"]) for row in rows):
            output.append(rows)
    return {"tables": output, "issue": issue}
