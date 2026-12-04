from io import BytesIO
from pathlib import Path
import os
import subprocess
import sys

import pytest
from reportlab.pdfgen import canvas

import prism


def _pdf():
    output = BytesIO()
    document = canvas.Canvas(output)
    document.grid([72, 220, 300], [650, 680, 710, 740])
    for y, name, value in [
        (720, "Section", "Marks"),
        (690, "Demolition", "5"),
        (660, "Tunnelling", "9"),
    ]:
        document.drawString(80, y, name)
        document.drawString(230, y, value)
    document.drawString(72, 620, "Note: safety measures must be explained.")
    document.showPage()
    document.showPage()
    document.save()
    return output.getvalue()


def test_upload_retains_pdf_row_coordinates_and_marks_partial_pages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PRISM_DIR", raising=False)
    assert prism.prepare("Demolition") == []
    payload = _pdf()
    receipt = prism.add_file(BytesIO(payload), filename="exam.pdf")
    assert receipt["pages"] == 2
    assert receipt["pages_without_text"] == [2]
    assert Path(receipt["stored_file"]).read_bytes() == payload
    assert prism.add_file(payload, filename="exam.pdf") == receipt

    matches = prism.prepare("Demolition marks")
    row = next(item for item in matches if item["kind"] == "table_row" and "Demolition" in item["cells"])
    assert row["source"] == "exam.pdf"
    assert row["page"] == 1
    assert row["cells"] == ["Demolition", "5"]
    assert row["first_row"] == ["Section", "Marks"]
    assert len(row["cell_bounds"]) == 2

    repo_root = Path(prism.__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "-B", "-c", "import prism; print(prism.prepare('Demolition')[0]['page'])"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(repo_root)}, check=True,
        capture_output=True, text=True,
    )
    assert result.stdout.strip() == "1"


def test_invalid_pdf_does_not_leave_searchable_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path / "index"))
    from pdfminer.pdfparser import PDFSyntaxError

    with pytest.raises(PDFSyntaxError):
        prism.add_file(b"This is not a PDF", filename="bad.pdf")
    assert prism.prepare("PDF") == []
    assert not list((tmp_path / "index" / "sources").iterdir())
