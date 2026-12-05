from contextlib import closing
from io import BytesIO
from pathlib import Path
import os
import sqlite3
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



def _table_pdf(secondary_header=False, headings=("Category", "Internal %", "Final %")):
    output = BytesIO()
    document = canvas.Canvas(output)
    columns = [65, 230, 390, 525]
    document.grid(columns, [510, 545, 580, 615, 650, 685])
    for y, row in [
        (665, headings),
        (630, ("Subcategory", "Internal points", "Final points") if secondary_header else ("Planning", "12", "8")),
        (560, ("Execution", "", "25")),
        (525, ("Review", "36", "10")),
    ]:
        for x, value in zip(columns, row):
            document.drawString(x + 6, y, value)
    document.drawString(72, 485, "Note: Figures exclude deferred work.")
    document.showPage()
    document.save()
    return output.getvalue()


def test_compact_table_keeps_labels_blanks_and_notes_without_losing_the_full_table(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    prism.add_file(_table_pdf(), filename="audit.pdf")
    hit = next(item for item in prism.prepare("Execution Final 25") if item["kind"] == "table_row")
    table = prism.get_table(hit["table_id"])
    assert table["storage"] == "canonical"
    assert table["page"] == 1
    assert table["rows"][2]["cells"] == ["", "", ""]
    assert table["rows"][3]["cell_status"] == ["extracted", "blank", "extracted"]
    assert table["rows"][3]["cell_bounds"][1]
    assert table["page_notes"] == ["Note: Figures exclude deferred work."]

    excerpt = prism.prepare_table(hit["table_id"], rows=[4], columns=[2, 3])
    assert "Category,Internal %,Final %\nExecution,,25" in excerpt
    assert excerpt.count("Internal %") == 1
    assert excerpt.endswith("Note: Figures exclude deferred work.")
    assert "Planning" not in excerpt and "Review" not in excerpt
    assert "Execution,25" in prism.prepare_table(hit["table_id"], rows=[4], columns=[3])
    with pytest.raises(ValueError, match="one-based row"):
        prism.prepare_table(hit["table_id"], rows=[0])


def test_prior_row_only_index_stays_readable_and_avoids_projections(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    prism.add_file(_table_pdf(), filename="old.pdf")
    with closing(sqlite3.connect(tmp_path / "index.sqlite3")) as db, db:
        db.execute("DROP TABLE pdf_tables")
    hit = next(item for item in prism.prepare("Execution Final 25") if item["kind"] == "table_row")
    assert prism.get_table(hit["table_id"])["storage"] == "prior_row_index"
    excerpt = prism.prepare_table(hit["table_id"], rows=[4], columns=[3])
    assert "layout may be incomplete" in excerpt
    assert "Planning,12,8" in excerpt
    assert "Note: Figures exclude deferred work." in excerpt


def test_merged_header_preserves_all_cells_when_a_projection_is_uncertain(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    payload = BytesIO()
    document = canvas.Canvas(payload)
    document.rect(70, 540, 300, 120)
    for y in [580, 620]:
        document.line(70, y, 370, y)
    document.line(250, 540, 250, 620)
    for x, y, value in [
        (84, 641, "Merged audit heading"), (84, 601, "Category"), (266, 601, "Final"),
        (84, 562, "Execution"), (266, 562, "25"),
    ]:
        document.drawString(x, y, value)
    document.showPage()
    document.save()
    prism.add_file(payload.getvalue(), filename="merged.pdf")
    hit = next(item for item in prism.prepare("Execution Final 25") if item["kind"] == "table_row")
    excerpt = prism.prepare_table(hit["table_id"], rows=[3], columns=[2])
    assert "full excerpt for uncertain layout" in excerpt
    assert "Merged audit heading,[unresolved]" in excerpt
    assert "Category,Final\nExecution,25" in excerpt



def test_does_not_trim_an_additional_header_row_without_merged_cells(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    prism.add_file(_table_pdf(secondary_header=True), filename="two-headers.pdf")
    hit = next(item for item in prism.prepare("Execution Final 25") if item["kind"] == "table_row")
    excerpt = prism.prepare_table(hit["table_id"], rows=[4], columns=[3])
    assert "full excerpt for uncertain layout" in excerpt
    assert "Subcategory,Internal points,Final points" in excerpt
    assert "Execution,,25" in excerpt


def test_automatic_context_groups_rows_and_preserves_page_text(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    assert prism.prepare_context("Planning Review") == ""
    prism.add_file(_table_pdf(), filename="audit.pdf")
    context = prism.prepare_context("Planning Review")
    assert context.count("Category,Internal %,Final %") == 1
    assert "Planning,12,8\nReview,36,10" in context
    assert "audit.pdf | page 1 | table 1" in context
    text = next(hit for hit in prism.prepare("Planning Review") if hit["kind"] == "text")
    assert text["content"] in context


@pytest.mark.parametrize("question", ["Highest Internal % excluding Review", "Lowest Final % by year", "Average Internal %"])
def test_whole_table_questions_keep_values_beyond_first_hit(tmp_path, monkeypatch, question):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    prism.add_file(_table_pdf(), filename="audit.pdf")
    assert len(prism.prepare(question, limit=1)) == 1
    context = prism.prepare_context(question, limit=1)
    for row in ("Planning,12,8", "Execution,,25", "Review,36,10"):
        assert row in context
    assert "Note: Figures exclude deferred work." in context


def test_whole_table_question_with_prose_first(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    prism.add_file(_table_pdf(), filename="audit.pdf")
    question = "Highest deferred work figures exclude Final"
    assert prism.prepare(question, limit=1)[0]["kind"] == "text"
    assert "Execution,,25" in prism.prepare_context(question, limit=1)


@pytest.mark.parametrize(("question", "expected"), [
    ("Which category has the highest Internal %?", "Review,36"),
    ("Lowest Final %", "Planning,8"),
])
def test_exact_extreme_keeps_citation_unit_and_note(tmp_path, monkeypatch, question, expected):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    prism.add_file(_table_pdf(), filename="audit.pdf")
    context = prism.prepare_context(question, limit=1)
    assert "audit.pdf | page 1 | table 1 | extreme among recorded values" in context
    assert expected in context and "Category," in context
    assert "Execution,,25" not in context
    assert "Note: Figures exclude deferred work." in context


def test_extrema_keep_decimal_ties_and_decline_uncertain_or_mixed_units():
    from prism.local import _extreme_selection

    def row(i, name, value):
        return {"row": i, "cells": [name, value], "cell_status": ["extracted", "extracted"]}

    rows = [row(1, "Group", "Rate"), row(2, "A", "-0.15%"), row(3, "B", "-0.150%"), row(4, "C", "-2%")]
    assert _extreme_selection("Highest Rate", rows) == ([2, 3], [1, 2])
    rows[-1]["cell_status"][1] = "low_confidence"
    assert _extreme_selection("Highest Rate", rows) is None
    rows[-1] = row(4, "C", "-2")
    assert _extreme_selection("Highest Rate", rows) is None


@pytest.mark.parametrize(("question", "winner"), [
    ("Which category had the highest internal marks?", "Review,36"),
    ("Which category had the highest final marks?", "Execution,25"),
    ("Which category had the highest marks?", None),
    ("Highest internal marks excluding Review", None),
])
def test_short_column_names_preserve_comparison_scope(tmp_path, monkeypatch, question, winner):
    monkeypatch.setenv("PRISM_DIR", str(tmp_path))
    headers = ("Audit Category", "Internal Exam Marks", "Final Exam Marks")
    prism.add_file(_table_pdf(headings=headers), filename="marks.pdf")
    context = prism.prepare_context(question, limit=1)
    if winner:
        assert "extreme among recorded values" in context and winner in context
    else:
        assert "Audit Category,Internal Exam Marks,Final Exam Marks" in context
        assert "Execution,,25" in context and "Review,36,10" in context
