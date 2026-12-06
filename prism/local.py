"""Disk-backed PDF evidence for the default PRISM API."""

from contextlib import closing, nullcontext
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
import csv
import json
import os
import re
import sqlite3

from . import image_regions, ocr


TABLE_KEY = re.compile(r"([a-f0-9]{64}):([1-9][0-9]*):([1-9][0-9]*):(native|scan)")
NOTE_PREFIX = re.compile(r"^(?:(?:notes?|source)\s*[:.]|[*†‡])", re.IGNORECASE)


def _root():
    return Path(os.environ.get("PRISM_DIR", ".prism"))


def _source_stream(file, filename):
    if isinstance(file, (str, os.PathLike)):
        path = Path(file)
        return path.open("rb"), Path(filename or path.name).name
    if isinstance(file, bytes):
        file = BytesIO(file)
    name = filename or getattr(file, "name", None)
    if not isinstance(name, (str, os.PathLike)) or not hasattr(file, "read"):
        raise TypeError("supply a PDF path or a binary upload with a filename")
    return nullcontext(file), Path(name).name


def add_file(file, *, filename=None):
    """Index a PDF path, bytes, or binary stream and return its ingestion receipt."""
    stream, name = _source_stream(file, filename)
    with stream as incoming:
        if Path(name).suffix.lower() != ".pdf":
            raise ValueError("the default local ingest currently supports PDF files")
        return _add_pdf(incoming, name, _root())


def _add_pdf(incoming, name, root):
    import pdfplumber

    source_dir = root / "sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    digest = sha256()
    with NamedTemporaryFile(dir=source_dir, delete=False) as temp:
        temporary_path = Path(temp.name)
        try:
            for block in iter(lambda: incoming.read(1024 * 1024), b""):
                digest.update(block)
                temp.write(block)
            temp.close()
            fingerprint = digest.hexdigest()
            document_id = sha256(f"{fingerprint}:{name}".encode()).hexdigest()
            destination = source_dir / f"{fingerprint}.pdf"
            with closing(sqlite3.connect(root / "index.sqlite3")) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, receipt TEXT)")
                db.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS evidence USING fts5("
                    "content, document_id UNINDEXED, details UNINDEXED)"
                )
                db.execute("CREATE TABLE IF NOT EXISTS pdf_tables (id TEXT PRIMARY KEY, details TEXT NOT NULL)")
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT receipt FROM documents WHERE id = ?", (document_id,)).fetchone()
                if existing:
                    receipt = json.loads(existing[0])
                    updated_ocr = _index_missing_ocr(db, temporary_path, receipt, root)
                    updated_images = _index_image_ocr(db, temporary_path, receipt, root)
                    if updated_ocr or updated_images:
                        db.execute("UPDATE documents SET receipt = ? WHERE id = ?",
                                   (json.dumps(receipt), document_id))
                    return receipt
                receipt = {"document_id": document_id, "source": name, "stored_file": str(destination.resolve()),
                           "pages": 0, "indexed_blocks": 0, "pages_without_text": [], "pages_with_images": [],
                           "mixed_image_regions": {}}
                with pdfplumber.open(temporary_path) as pdf:
                    for page in pdf.pages:
                        receipt["pages"] += 1
                        try:
                            _index_page(db, page, receipt)
                        finally:
                            page.close()
                _index_missing_ocr(db, temporary_path, receipt, root)
                _index_image_ocr(db, temporary_path, receipt, root)
                if not destination.exists():
                    os.replace(temporary_path, destination)
                db.execute("INSERT INTO documents VALUES (?, ?)", (document_id, json.dumps(receipt)))
                return receipt
        finally:
            temp.close()
            temporary_path.unlink(missing_ok=True)


def _add_evidence(db, receipt, page, content, **fields):
    details = {"source": receipt["source"], "page": page, **fields}
    db.execute("INSERT INTO evidence VALUES (?, ?, ?)",
               (content, receipt["document_id"], json.dumps(details, ensure_ascii=False)))
    receipt["indexed_blocks"] += 1


def _index_missing_ocr(db, pdf_path, receipt, root):
    ocr_pages = receipt.setdefault("ocr_pages", [])
    ocr_issues = receipt.setdefault("ocr_issues", {})
    scan_rotations = receipt.setdefault("scan_rotations", {})
    scan_skews = receipt.setdefault("scan_skews", {})
    scan_table_counts = receipt.setdefault("scan_table_counts", {})
    scan_table_issues = receipt.setdefault("scan_table_issues", {})
    scans = set(receipt["pages_without_text"]) & set(receipt["pages_with_images"])
    missing_text = scans - set(ocr_pages)
    missing_tables = scans - {int(page) for page in scan_table_counts}
    if not (missing_text or missing_tables):
        return False

    config = ocr.configuration(root)
    for page in sorted(missing_text):
        lines, issue = ocr.scan_page(pdf_path, page, config) if config else ([], "unavailable")
        if issue:
            ocr_issues[str(page)] = issue
            continue
        rotation = lines[0].get("ocr_rotation_degrees", 0)
        skew = lines[0].get("ocr_deskew_degrees", 0)
        if skew:
            scan_skews[str(page)] = skew
        if rotation:
            scan_rotations[str(page)] = rotation
        for line in lines:
            _add_evidence(db, receipt, page, line["text"], kind="ocr_text", bounds=line["bounds"],
                          coordinate_space="rendered_page_points_top_left", ocr_confidence=line["ocr_confidence"],
                          ocr_rotation_degrees=rotation, ocr_deskew_degrees=skew)
        ocr_pages.append(page)
        ocr_issues.pop(str(page), None)

    for page in sorted(missing_tables):
        rotation = scan_rotations.get(str(page), 0)
        skew = scan_skews.get(str(page), 0)
        result, error = ocr.scan_tables(pdf_path, page, config, rotation, skew) if config else (None, "unavailable")
        if error:
            scan_table_issues[str(page)] = error
            continue
        if result["tables"]:
            notes = _stored_page_notes(db, receipt["document_id"], page)
            for table, rows in enumerate(result["tables"], start=1):
                _index_scanned_table(db, receipt, page, table, rows, rotation, skew, notes)
        scan_table_counts[str(page)] = len(result["tables"])
        if result["issue"]:
            scan_table_issues[str(page)] = result["issue"]
        else:
            scan_table_issues.pop(str(page), None)
    ocr_pages.sort()
    return True


def _index_image_ocr(db, pdf_path, receipt, root):
    updated = "mixed_image_regions" not in receipt
    if updated:
        import pdfplumber

        pages = set(receipt["pages_with_images"]) - set(receipt["pages_without_text"])
        receipt["mixed_image_regions"] = {}
        if pages:
            with pdfplumber.open(pdf_path) as pdf:
                for number in sorted(pages):
                    page = pdf.pages[number - 1]
                    try:
                        receipt["mixed_image_regions"][str(number)] = image_regions.catalog(page)
                    finally:
                        page.close()

    pending = {"pending", "unavailable", "timeout", "worker_failed", "page_budget"}
    candidates = [
        (page, group["page_size"], [row for row in group["regions"] if row["status"] in pending])
        for page, group in receipt["mixed_image_regions"].items()
    ]
    if not any(regions for _, _, regions in candidates):
        return updated
    config = ocr.configuration(root)
    for page, (width, height), regions in candidates:
        if not regions:
            continue
        fractions = [
            [x0 / width, y0 / height, x1 / width, y1 / height]
            for x0, y0, x1, y1 in (row["bounds"] for row in regions)
        ]
        batches, error = ocr.scan_regions(pdf_path, int(page), config, fractions) if config else (None, "unavailable")
        if error:
            for region in regions:
                region["status"] = error
            continue
        for region, lines in zip(regions, batches, strict=True):
            if lines is None:
                region["status"] = "page_budget"
                continue
            region["status"] = "recognized" if lines else "no_text_recognized"
            region["lines"] = len(lines)
            if lines:
                region["ocr_rotation_degrees"] = lines[0].get("ocr_rotation_degrees", 0)
                region["ocr_deskew_degrees"] = lines[0].get("ocr_deskew_degrees", 0)
            for line in lines:
                _add_evidence(db, receipt, int(page), line["text"], kind="ocr_image_text",
                              bounds=line["bounds"], image_bounds=region["bounds"],
                              coordinate_space="rendered_page_points_top_left",
                              ocr_confidence=line["ocr_confidence"],
                              ocr_rotation_degrees=region["ocr_rotation_degrees"],
                              ocr_deskew_degrees=region["ocr_deskew_degrees"])
    return True


def _index_scanned_table(db, receipt, page, table, rows, rotation, skew, notes):
    if not rows:
        return
    _store_pdf_table(db, receipt, page, table, "scan", rows, notes,
                     coordinate_space="rendered_page_points_top_left", ocr_rotation_degrees=rotation,
                     ocr_deskew_degrees=skew)
    headers = rows[0]["cells"]
    for number, row in enumerate(rows, start=1):
        values = [value for value in row["cells"] if value]
        if not values:
            continue
        boxes = [box for box in row["cell_bounds"] if box]
        bounds = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                  max(b[2] for b in boxes), max(b[3] for b in boxes)]
        labels = [value for value in headers if value] if number > 1 else []
        _add_evidence(db, receipt, page, "\n".join([*labels, *values]), kind="table_row",
                      table=table, row=number, first_row=headers, bounds=bounds, extraction="ocr_grid",
                      coordinate_space="rendered_page_points_top_left", ocr_rotation_degrees=rotation,
                      ocr_deskew_degrees=skew, **row)


def _index_page(db, page, receipt):
    text = page.extract_text() or ""
    if page.images:
        receipt["pages_with_images"].append(page.page_number)
    if not text.strip():
        receipt["pages_without_text"].append(page.page_number)
        return

    if page.images:
        receipt["mixed_image_regions"][str(page.page_number)] = image_regions.catalog(page)

    # Separate text windows keep long pages searchable without returning the whole page.
    lines = text.splitlines()
    for start in range(0, len(lines), 12):
        _add_evidence(db, receipt, page.page_number, "\n".join(lines[start:start + 16]), kind="text")

    # Keep raw cells and bounds. A first row may be a header, but remains source data.
    for number, table in enumerate(page.find_tables(), start=1):
        rows = table.extract()
        if not rows:
            continue
        _store_pdf_table(db, receipt, page.page_number, number, "native", [
            {"cells": cells, "cell_bounds": geometry.cells}
            for cells, geometry in zip(rows, table.rows, strict=True)
        ], _page_notes(lines), coordinate_space="pdfplumber_page_points_top_left")
        for row_index, (cells, geometry) in enumerate(zip(rows, table.rows), start=1):
            values = [cell for cell in cells if cell]
            if not values:
                continue
            label = [cell for cell in rows[0] if cell] if row_index > 1 else []
            _add_evidence(db, receipt, page.page_number, "\n".join([*label, *values]), kind="table_row", table=number,
                  row=row_index, cells=cells, first_row=rows[0], bounds=geometry.bbox,
                  cell_bounds=geometry.cells)


def _table_id(document_id, page, number, origin):
    return f"{document_id}:{page}:{number}:{origin}"


def _page_notes(lines):
    return list(dict.fromkeys(line.strip() for line in lines if NOTE_PREFIX.match(line.strip())))


def _stored_page_notes(db, document_id, page):
    records = db.execute(
        "SELECT content FROM evidence WHERE document_id = ? AND json_extract(details, '$.page') = ? "
        "AND json_extract(details, '$.kind') IN ('ocr_text', 'text') ORDER BY rowid",
        (document_id, page),
    )
    return _page_notes(line for record in records for line in record[0].splitlines())


def _table_row(number, cells, cell_bounds, cell_status=None, **fields):
    if cell_status is None:
        cell_status = [
            "unresolved" if box is None else "unreadable" if cell is None else "blank" if cell == "" else "extracted"
            for cell, box in zip(cells, cell_bounds, strict=True)
        ]
    return {"row": number, "cells": cells, "cell_bounds": cell_bounds, "cell_status": cell_status, **fields}


def _store_pdf_table(db, receipt, page, number, origin, rows, notes, **fields):
    table_id = _table_id(receipt["document_id"], page, number, origin)
    record = {
        "table_id": table_id,
        "document_id": receipt["document_id"],
        "source": receipt["source"],
        "page": page,
        "table": number,
        "storage": "canonical",
        "page_notes": notes,
        "rows": [_table_row(index, **row) for index, row in enumerate(rows, start=1)],
        **fields,
    }
    db.execute("INSERT INTO pdf_tables VALUES (?, ?)", (table_id, json.dumps(record, ensure_ascii=False)))


def _matched_evidence(row_id, content, document_id, details):
    data = json.loads(details)
    if data.get("kind") == "table_row":
        origin = "scan" if data.get("extraction") == "ocr_grid" else "native"
        data["table_id"] = _table_id(document_id, data["page"], data["table"], origin)
    return {"document_id": document_id, "evidence_id": row_id, "content": content, **data}


def prepare(question: str, *, limit: int = 5):
    """Return ranked evidence records for a question without rewriting the question."""
    return _ranked_hits(question, limit, tables_only=False)


def _ranked_hits(question, limit, *, tables_only):
    if limit < 1:
        raise ValueError("limit must be positive")
    path = _root() / "index.sqlite3"
    terms = dict.fromkeys(re.findall(r"[^\W_]+", question.casefold()))
    meaningful = [term for term in terms if len(term) > 1]
    if not (meaningful or terms) or not path.is_file():
        return []
    identifiers = {term for term in terms if re.search(r"[a-z]", term) and re.search(r"\d", term)}
    with closing(sqlite3.connect(path)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'evidence'"
        ).fetchone():
            return []
        labels = set()
        groups = []
        for term in meaningful or terms:
            forms = [term]
            if identifiers and term.isascii() and term.isalpha() and term.endswith("s") and len(term) >= 5:
                if term.endswith("ies"):
                    singular = term[:-3] + "y"
                else:
                    singular = term[:-1]
                if not term.endswith(("ss", "us", "is")):
                    forms.append(singular)
            labels.update(forms)
            groups.extend(f'"{form}"' for form in forms)
        expression = " OR ".join(groups)
        candidate_limit = limit + 12 if identifiers and not tables_only else limit
        kind_filter = " AND json_extract(details, '$.kind') = 'table_row'" if tables_only else ""
        hits = [
            _matched_evidence(row_id, content, document_id, details)
            for row_id, content, document_id, details in db.execute(
                "SELECT rowid, content, document_id, details FROM evidence "
                f"WHERE evidence MATCH ?{kind_filter} ORDER BY bm25(evidence), rowid LIMIT ?",
                (expression, candidate_limit),
            )
        ]
        if identifiers:
            for hit in hits:
                words = set(re.findall(r"[^\W_]+", hit["content"].casefold()))
                if identifiers <= words and hit.get("kind") == "text":
                    for line in hit["content"].splitlines():
                        field, colon, value = line.partition(":")
                        if colon and field.strip().casefold() in labels - identifiers and value.strip().endswith("."):
                            hit["matched_field"] = line.strip()
                            break
            hits.sort(key=lambda hit: "matched_field" not in hit)
        return hits[:limit]



def get_table(table_id: str):
    """Return extracted cells, original coordinates, and page notes for a table hit."""
    match = TABLE_KEY.fullmatch(table_id)
    if match is None:
        raise KeyError(table_id)
    path = _root() / "index.sqlite3"
    if not path.is_file():
        raise KeyError(table_id)
    with closing(sqlite3.connect(path)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'pdf_tables' AND type = 'table'").fetchone():
            row = db.execute("SELECT details FROM pdf_tables WHERE id = ?", (table_id,)).fetchone()
            if row:
                return json.loads(row[0])
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'evidence' AND type = 'table'").fetchone():
            raise KeyError(table_id)
        return _legacy_table(db, table_id, *match.groups())


def _legacy_table(db, table_id, document_id, page, number, origin):
    page, number = int(page), int(number)
    records = db.execute(
        "SELECT details FROM evidence WHERE document_id = ? "
        "AND json_extract(details, '$.page') = ? AND json_extract(details, '$.table') = ? "
        "AND json_extract(details, '$.kind') = 'table_row' "
        "AND coalesce(json_extract(details, '$.extraction'), '') = ? "
        "ORDER BY json_extract(details, '$.row')",
        (document_id, page, number, "ocr_grid" if origin == "scan" else ""),
    )
    evidence = [json.loads(row[0]) for row in records]
    if not evidence:
        raise KeyError(table_id)
    return {
        "table_id": table_id,
        "document_id": document_id,
        "source": evidence[0]["source"],
        "page": page,
        "table": number,
        "storage": "prior_row_index",
        "page_notes": _stored_page_notes(db, document_id, page),
        "rows": [
            _table_row(item["row"], item["cells"], item["cell_bounds"], item.get("cell_status"),
                       **{key: item[key] for key in ("cell_confidence", "table_layout") if key in item})
            for item in evidence
        ],
    }


def _check_selection(requested, available, label):
    if requested is None:
        return available
    selected = tuple(requested)
    if not selected or any(type(item) is not int or item not in available for item in selected):
        raise ValueError(f"choose valid one-based {label} numbers")
    return tuple(item for item in available if item in selected)


def _compact_cell(value, status):
    if status in {"merged", "unresolved"}:
        return "[merged]" if status == "merged" else "[unresolved]"
    if value is None:
        return "[unreadable]"
    return f"{value} [OCR uncertain]" if status == "low_confidence" else value


def _simple_numeric_table(extracted):
    from ._scan_tables import NUMBER

    body = [cell for row in extracted[1:] for cell in row["cells"][1:] if cell != ""]
    return bool(body) and all(cell is not None and NUMBER.fullmatch(cell.strip()) for cell in body)


def _extreme_selection(question, extracted):
    """Accept only an unqualified comparison that identifies a single column heading."""
    headings = extracted[0]["cells"]
    def normalize(text):
        return " ".join(text.casefold().split())

    label_words = re.findall(r"[^\W_]+", normalize(headings[0]))
    labels = {"row", normalize(headings[0])}
    if label_words:
        labels.add(label_words[-1])
    label = "|".join(re.escape(word) for word in sorted(labels))
    match = re.fullmatch(
        rf"(?:(?:which (?:{label}) (?:has|had)|what (?:is|was)) (?:the )?)?"
        r"(highest|maximum|max|lowest|minimum|min) (.+?)\??",
        normalize(question),
    )
    if not match:
        return None
    operation, target = match.groups()
    columns = [i for i, name in enumerate(headings) if normalize(name) == target]
    if not columns and re.fullmatch(r"[^\W_]+(?: [^\W_]+)*", target):
        terms = target.split()
        candidates = []
        for index, heading in enumerate(headings):
            words = re.findall(r"[^\W_]+", normalize(heading))
            if set(terms).issubset(words):
                candidates.append((index, words))
        if len(candidates) == 1:
            index, words = candidates[0]
            available = iter(words)
            if all(term in available for term in terms):
                columns = [index]
    if len(columns) != 1 or columns[0] == 0:
        return None
    column = columns[0]
    readable = {"extracted", "recognized"}
    if any(status not in readable for status in extracted[0]["cell_status"]):
        return None
    best = unit = None
    winners = []
    for row in extracted[1:]:
        value = row["cells"][column]
        status = row["cell_status"][column]
        if value == "" and status == "blank":
            continue
        if status not in readable or row["cell_status"][0] not in readable or not row["cells"][0]:
            return None
        number = re.fullmatch(r"([+−-]?[0-9]+(?:\.[0-9]+)?)\s*(%?)", value.strip())
        if not number or (unit is not None and unit != number[2]):
            return None
        unit = number[2]
        current = Decimal(number[1].replace("−", "-"))
        if best is None or (current > best if operation in {"highest", "maximum", "max"} else current < best):
            best = current
            winners = []
        if current == best:
            winners.append(row["row"])
    if winners:
        return winners, [1, column + 1]
    return None


def prepare_table(table_id: str, *, rows=None, columns=None) -> str:
    """Render compact delimited evidence using one-based original rows and columns."""
    return _render_table(get_table(table_id), rows, columns)


def _render_table(table, rows, columns, question=None):
    extracted = table["rows"]
    row_numbers = tuple(row["row"] for row in extracted)
    all_columns = tuple(range(1, max(len(row["cells"]) for row in extracted) + 1))
    selected_rows = _check_selection(rows, row_numbers, "row")
    selected_columns = _check_selection(columns, all_columns, "column")

    headings = extracted[0]["cells"]
    can_project = (
        table["storage"] == "canonical"
        and len(headings) == len(all_columns)
        and all(headings)
        and len(headings) == len(set(headings))
        and all(len(row["cells"]) == len(all_columns) and all(row["cell_bounds"]) for row in extracted)
        and _simple_numeric_table(extracted)
    )
    output = StringIO()
    label = f"{table['source']} | page {table['page']} | table {table['table']}"
    if can_project and question:
        selection = _extreme_selection(question, extracted)
        if selection:
            selected_rows, selected_columns = selection
            label += " | extreme among recorded values"
    if can_project:
        # Keep the first extracted row and row labels with every excerpt.
        selected_rows = tuple(sorted(set(selected_rows) | {row_numbers[0]}))
        selected_columns = tuple(sorted(set(selected_columns) | {1}))
        if selected_rows != row_numbers:
            label += " | extracted rows " + ",".join(map(str, selected_rows))
    else:
        selected_rows, selected_columns = row_numbers, all_columns
        if table["storage"] == "prior_row_index":
            label += " | older index, layout may be incomplete"
        elif rows is not None or columns is not None:
            label += " | full excerpt for uncertain layout"
    output.write(label + "\n")
    writer = csv.writer(output, lineterminator="\n")
    included_rows = set(selected_rows)
    for row in extracted:
        if row["row"] in included_rows:
            writer.writerow([
                _compact_cell(row["cells"][column - 1], row["cell_status"][column - 1])
                if column <= len(row["cells"]) else "[unresolved]"
                for column in selected_columns
            ])
    if table["page_notes"]:
        output.write("Page notes\n")
        output.write("\n".join(table["page_notes"]) + "\n")
    return output.getvalue().removesuffix("\n")


def _fit_passage(content, question, capacity, fits=None):
    """Select contiguous whole lines; count each matching query term once."""
    terms = set(re.findall(r"\w+", question.casefold()))
    lines = content.splitlines(keepends=True)
    best = ""
    best_score = (0, 0)
    for start in range(len(lines)):
        length = 0
        found = set()
        for end in range(start, len(lines)):
            line = lines[end]
            length += len(line)
            if capacity is not None and length - (len(line) - len(line.rstrip("\r\n"))) > capacity:
                break
            found.update(terms.intersection(re.findall(r"\w+", line.casefold())))
            score = (sum(map(len, found)), length)
            if found and score > best_score:
                candidate = "".join(lines[start:end + 1]).rstrip("\r\n")
                if fits is None or fits(candidate):
                    best_score = score
                    best = candidate
    return best


def _points_excerpt(hit, question, notes):
    """Render an additive marking row only when its components reconcile."""
    unit = re.search(r"\b(marks|points)\b", question, re.I)
    cells = hit["cells"]
    if not unit or len(cells) < 2 or not all(hit["cell_bounds"]) or hit.get("extraction"):
        return None
    total = re.fullmatch(r"\(([0-9]+(?:\.[0-9]+)?)\)", cells[-1] or "")
    description = " ".join((cells[-2] or "").split())
    subject, sep, allocation = description.rpartition(":")
    topic = subject.partition(":")[0]
    if not total or not sep or not set(re.findall(r"\w+", topic.casefold())).intersection(
            re.findall(r"\w+", question.casefold())):
        return None
    parts = [re.fullmatch(r"([^()]+?)\s*\(([0-9]+(?:\.[0-9]+)?)\)", term.strip())
             for term in allocation.split("+")]
    if len(parts) < 2 or not all(parts):
        return None
    if sum(Decimal(part[2]) for part in parts) != Decimal(total[1]):
        return None
    unit = unit[1].lower()
    lines = [f"{hit['source']} | page {hit['page']} | table {hit['table']} | row {hit['row']}",
             " | ".join([*(cell for cell in cells[:-2] if cell), subject]),
             f"Row total: {total[1]} {unit}"]
    lines.extend(f"{part[1].strip()}: {part[2]} {unit}" for part in parts)
    lines.extend(notes)
    return "\n".join(lines)


def _direct_lookup(question, hits, limit):
    """Find an explicit component score or a repeated code/description pair."""
    query = question.casefold()
    if re.search(r"\b(compare|combined|total|each|both|difference|why)\b", query):
        return None
    identifiers = re.findall(r"\b([a-z]+)(\d+)\b", query)
    mapping = len(identifiers) == 1 and re.search(r"\b(identified by|stand for|meaning of|denote|represent)\b", query)
    scoring = re.search(r"\bhow many (?:marks|points)\b", query)
    value_query = re.match(r"(?:what|which) (?:is the )?([a-z]+(?: [a-z]+){0,2}) value\b", query)
    if not mapping and not scoring and not value_query:
        return None
    if mapping:
        hits = prepare(question, limit=limit + 12)
    words = set(re.findall(r"\w+", query))
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", query))
    matches = set()
    for hit in hits:
        if years and not all(year in hit["source"] or year in hit["content"] for year in years):
            continue
        citation = f"{hit['source']} | page {hit['page']}"
        if mapping and hit["kind"] == "table_row" and not hit.get("extraction"):
            prefix, number = identifiers[0]
            cells = hit["cells"]
            if len(cells) < 4 or len(cells) % 2 or not all(hit["cell_bounds"]):
                continue
            if not all(re.fullmatch(prefix + r"\d+", (c or "").casefold()) for c in cells[::2]):
                continue
            for code, value in zip(cells[::2], cells[1::2]):
                if code.casefold() == prefix + number and value and value.strip():
                    label = f"{citation} | table {hit['table']} | row {hit['row']}"
                    matches.add(f"{label}\nThe description for {code} is {value.strip()}.")
        elif value_query and hit.get("kind") == "text":
            label = re.escape(value_query[1])
            assignment = rf"\b{label}\s*(?:is\b|=|:)\s*[+−-]?[0-9]+(?:\.[0-9]+)?"
            for line in hit["content"].splitlines():
                if re.search(assignment, line, re.I):
                    matches.add(f"{citation}\n{line.strip()}")
        elif scoring and hit.get("kind") in {"text", "table_row"} and not hit.get("extraction"):
            if hit["kind"] == "table_row":
                # Search original cells only. FTS content can repeat another row's header.
                lines = (line for cell, bounds in zip(hit["cells"], hit["cell_bounds"], strict=True)
                         if cell and bounds for line in cell.splitlines())
            else:
                lines = hit["content"].splitlines()
            for line in lines:
                match = re.match(
                    r"^\s*(?:\d+[.)]?\s*)?([^()]+?)[: ]*\((\d+(?:\.\d+)?)\s+(marks?|points?)\)",
                    line, re.I,
                )
                if not match:
                    continue
                label, value, unit = match.groups()
                terms = set(re.findall(r"\w{4,}", label.casefold()))
                if len(terms & words) >= 2 and unit.casefold().rstrip("s") + "s" in words:
                    matches.add(f"{citation}\n{label.strip()}: {value} {unit}")
    if len(matches) == 1:
        return matches.pop()
    return None


def _exam_excerpt(question, hits, number):
    """Keep a printed score attached to one uniquely matched exam item."""
    terms = set(re.findall(r"[^\W_]{4,}", question.casefold()))
    terms.difference_update({"question", "marks", "many", "does", "what", "which", "exam", "with"})
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", question))
    candidates = {}
    for hit in hits:
        if hit["kind"] != "text":
            continue
        if years and not all(year in hit["source"] or year in hit["content"] for year in years):
            continue
        lines = hit["content"].splitlines()
        for index, line in enumerate(lines):
            match = re.fullmatch(r"(.+?)\s+\(([0-9]+(?:\.[0-9]+)?)\)\s*", line)
            if not match or re.search(r"\(\d|\+", match[1]) or len(match[2].split(".")[0]) > 3:
                continue
            body, score = match.groups()
            if number and not re.match(rf"^\s*{number}\b", body):
                continue
            if not number and not (re.search(r"^\s*\d+\b|\b[a-z]\)", body) or
                                   (index and re.fullmatch(r"[a-z]\)", lines[index - 1].strip()))):
                continue
            following = lines[index + 1].strip() if index + 1 < len(lines) else ""
            if (not body.endswith((".", "?")) and following[:1].islower()
                    and not re.match(r"[a-z]\)|.*\(\d", following)):
                body += " " + following
            overlap = terms.intersection(re.findall(r"[^\W_]+", body.casefold()))
            if len(overlap) < (1 if number else 2):
                continue
            key = (hit["document_id"], hit["page"], line)
            block = f"{hit['source']} | page {hit['page']}\n{body}\nMarks: {score}"
            candidates[key] = max(candidates.get(key, (0, "")), (len(overlap), block))
    if not candidates:
        return None
    ranked = sorted(candidates.values(), reverse=True)
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][1]


def prepare_context(question: str, *, limit: int = 5, max_chars: int | None = None,
                    max_tokens: int | None = None, count_tokens=None) -> str:
    """Render ranked local evidence with one excerpt per retrieved table."""
    if max_chars is not None and (type(max_chars) is not int or max_chars < 0):
        raise ValueError("max_chars must be a nonnegative integer")
    if max_tokens is not None:
        if type(max_tokens) is not int or max_tokens < 0:
            raise ValueError("max_tokens must be a nonnegative integer")
        if not callable(count_tokens):
            raise ValueError("max_tokens requires a token-counting callable")

    def fits_tokens(block):
        if max_tokens is None:
            return True
        count = count_tokens("\n\n".join([*blocks, block]))
        if type(count) is not int or count < 0:
            raise ValueError("count_tokens must return a nonnegative integer")
        return count <= max_tokens

    whole_table = re.search(
        r"\b(highest|lowest|largest|smallest|greatest|least|maximum|minimum|max|min|"
        r"top|bottom|rank|ranking|average|mean|median|sum|total|count)\b|\bhow many\b",
        question, re.IGNORECASE,
    )
    blocks = []
    hits = prepare(question, limit=limit)
    if hits and (max_chars is not None or max_tokens is not None):
        direct = _direct_lookup(question, hits, limit)
        if direct and (max_chars is None or len(direct) <= max_chars) and fits_tokens(direct):
            return direct
    if hits and hits[0].get("kind") == "text" and (max_chars is not None or max_tokens is not None):
        numbered = re.search(r"\bquestion\s+(\d+)\b", question, re.I)
        asks_marks = re.search(r"\bhow many marks\b", question, re.I)
        if (numbered or asks_marks) and not re.search(r"\b(?:compare|combined|total|each|both)\b", question, re.I):
            candidates = prepare(question, limit=limit + 8) if numbered else hits
            excerpt = _exam_excerpt(question, candidates, numbered[1] if numbered else None)
            if excerpt and (max_chars is None or len(excerpt) <= max_chars) and fits_tokens(excerpt):
                return excerpt
    if whole_table and hits and not any("table_id" in hit for hit in hits):
        hits.extend(_ranked_hits(question, 1, tables_only=True))
    focus_field = False
    if hits and "matched_field" in hits[0] and (max_chars is not None or max_tokens is not None):
        # Limit single-field lookups to their matches when the request names only
        # that field and its source. Keep broader context for additional qualifiers.
        hit = hits[0]
        field = hit["matched_field"].partition(":")[0].strip().casefold()
        scope = set(re.findall(r"[^\W_]+", Path(hit["source"]).stem.casefold()))
        scope.update(word for word in re.findall(r"\w+", hit["content"].casefold())
                     if re.search("[a-z]", word) and re.search(r"\d", word))
        scope.update({field, field + "s", "which", "what", "the", "is", "are", "for", "of",
                      "in", "topics", "two", "one"})
        if set(re.findall(r"[^\W_]+", question.casefold())) <= scope:
            focus_field = True
            hits = [item for item in hits if "matched_field" in item]
    rows = {}
    for hit in hits:
        if "table_id" in hit:
            rows.setdefault(hit["table_id"], []).append(hit["row"])

    partial_tables = {}
    remaining = max_chars
    for hit in hits:
        available = None if remaining is None else remaining - (2 if blocks else 0)
        if available is not None and available <= 0:
            break
        table_id = hit.get("table_id")
        if table_id is None:
            citation = f"{hit['source']} | page {hit['page']}\n"
            content = hit["content"]
            if focus_field:
                content = hit["matched_field"]
            if (available is not None and len(citation) + len(content) > available) or not fits_tokens(citation + content):
                capacity = None if available is None else available - len(citation)
                fits = None if max_tokens is None else lambda passage: fits_tokens(citation + passage)
                content = _fit_passage(content, question, capacity, fits)
                if not content:
                    continue
            block = citation + content
        elif table_id in partial_tables:
            block = _points_excerpt(hit, question, partial_tables[table_id])
            if block is None:
                continue
        elif table_id in rows:
            matched_rows = rows.pop(table_id)
            table = get_table(table_id)
            block = _render_table(table, None if whole_table else matched_rows,
                                  None, question if whole_table else None)
            if (available is not None and len(block) > available) or not fits_tokens(block):
                partial_tables[table_id] = table["page_notes"]
                block = _points_excerpt(hit, question, table["page_notes"])
                if block is None:
                    continue
        else:
            continue
        if (available is None or len(block) <= available) and fits_tokens(block):
            blocks.append(block)
            if remaining is not None:
                remaining = available - len(block)
    return "\n\n".join(blocks)
