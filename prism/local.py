"""Disk-backed PDF evidence for the default PRISM API."""

from contextlib import closing, nullcontext
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import os
import re
import sqlite3


def _root():
    return Path(os.environ.get("PRISM_DIR", ".prism"))


def _source_stream(file, filename):
    if isinstance(file, (str, os.PathLike)):
        path = Path(file)
        return path.open("rb"), Path(filename or path.name).name
    if isinstance(file, bytes):
        from io import BytesIO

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
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT receipt FROM documents WHERE id = ?", (document_id,)).fetchone()
                if existing:
                    return json.loads(existing[0])
                receipt = {"document_id": document_id, "source": name, "stored_file": str(destination.resolve()),
                           "pages": 0, "indexed_blocks": 0, "pages_without_text": [], "pages_with_images": []}
                with pdfplumber.open(temporary_path) as pdf:
                    for page in pdf.pages:
                        receipt["pages"] += 1
                        try:
                            _index_page(db, page, receipt)
                        finally:
                            page.close()
                if not destination.exists():
                    os.replace(temporary_path, destination)
                db.execute("INSERT INTO documents VALUES (?, ?)", (document_id, json.dumps(receipt)))
                return receipt
        finally:
            temp.close()
            temporary_path.unlink(missing_ok=True)


def _index_page(db, page, receipt):
    def index(content, **fields):
        details = {"source": receipt["source"], "page": page.page_number, **fields}
        db.execute("INSERT INTO evidence VALUES (?, ?, ?)",
                   (content, receipt["document_id"], json.dumps(details, ensure_ascii=False)))
        receipt["indexed_blocks"] += 1

    text = page.extract_text() or ""
    if page.images:
        receipt["pages_with_images"].append(page.page_number)
    if not text.strip():
        receipt["pages_without_text"].append(page.page_number)
        return

    # Separate text windows keep long pages searchable without returning the whole page.
    lines = text.splitlines()
    for start in range(0, len(lines), 12):
        index("\n".join(lines[start:start + 16]), kind="text")

    # Keep raw cells and bounds. A first row may be a header, but remains source data.
    for number, table in enumerate(page.find_tables(), start=1):
        rows = table.extract()
        if not rows:
            continue
        for row_index, (cells, geometry) in enumerate(zip(rows, table.rows), start=1):
            values = [cell for cell in cells if cell]
            if not values:
                continue
            label = [cell for cell in rows[0] if cell] if row_index > 1 else []
            index("\n".join([*label, *values]), kind="table_row", table=number,
                  row=row_index, cells=cells, first_row=rows[0], bounds=geometry.bbox,
                  cell_bounds=geometry.cells)


def prepare(question: str, *, limit: int = 5):
    """Return ranked evidence records for a question without rewriting the question."""
    if limit < 1:
        raise ValueError("limit must be positive")
    path = _root() / "index.sqlite3"
    terms = dict.fromkeys(re.findall(r"[^\W_]+", question.casefold()))
    meaningful = [term for term in terms if len(term) > 1]
    if not (meaningful or terms) or not path.is_file():
        return []
    expression = " OR ".join(f'"{term}"' for term in (meaningful or terms))
    with closing(sqlite3.connect(path)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'evidence'"
        ).fetchone():
            return []
        return [
            {"document_id": document_id, "evidence_id": row_id, "content": content, **json.loads(details)}
            for row_id, content, document_id, details in db.execute(
                "SELECT rowid, content, document_id, details FROM evidence "
                "WHERE evidence MATCH ? ORDER BY bm25(evidence), rowid LIMIT ?", (expression, limit)
            )
        ]
