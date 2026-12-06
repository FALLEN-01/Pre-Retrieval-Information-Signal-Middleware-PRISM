# PRISM development notes and changelog

PRISM owns the work between an upload and a chat model. An application calls `prism.add_file(...)` to ingest material and `prism.prepare(...)` to retrieve evidence. The application supplies the original user message unchanged and sends PRISM's evidence separately. The default path creates local storage automatically and can reopen it across processes. The downstream answer model can be local or hosted.

## Changelog

### 2026-12-04 — Local PDF evidence milestone

- Added the module-level PDF upload and retrieval API. It accepts a PDF path, bytes, or a binary stream, creates an SQLite FTS5 index, and keeps a locally stored copy of the source.
- Added source names, one-based page numbers, and recoverable table cells and coordinates to evidence results. Upload receipts identify pages with images and pages without extractable text.
- Added a same-origin web crawler with robots rules, request, size, page, and depth limits. The Chroma path indexes in batches and includes available page titles when embedding.
- Added local lexical CLI mode, a Chat Completions adapter, and a separate evidence block in the Anthropic adapter. Both model integrations preserve the original question.
- Fixed optimizer settings for exact deduplication, boilerplate filtering, duplicate counts, and compression budgeting.
- Added pytest coverage for model API calls, crawling, indexing, PDF provenance, and reopening a stored index. GitHub Actions runs the tests on pushes and pull requests.

### 2026-12-04 — Bounded local OCR

- Added optional Tesseract OCR for image-bearing pages without native text. Each page runs in a single-threaded worker with a time limit and a raster size limit.
- Added page-level recognition status and searchable OCR text with coordinates and engine confidence. Re-uploading retries missing pages while preserving existing evidence IDs.

### 2026-12-04 — Ruled tables in scanned PDFs

- Added a bounded table worker for image-only PDF pages. It detects straight grid lines, recognizes cell crops individually, and retains page, row, column order, coordinates, confidence, and blank or merged cell status.
- Kept full-page OCR independently searchable when a table layout is unsupported or its worker times out. Re-upload can add scanned-table evidence to an older local index without replacing successful page OCR.

### 2026-12-04 — OCR on mixed PDF pages

- Added bounded OCR for eligible embedded images on pages with selectable text. Results carry line coordinates and image bounds separately from native text evidence.
- Added region-level coverage and retry status. Re-upload upgrades older receipts and appends image evidence without changing existing evidence IDs.

### 2026-12-04 — Right-angle scan orientation

- Added bounded orientation recovery for image-only pages. Optional Tesseract orientation data can guide the rotation; a weak initial read can trigger alternate OCR passes.
- Reuse the accepted rotation for scanned tables and project text and cell coordinates back to the original page.

### 2026-12-05 — Deskewed scans

- Added a bounded small-angle search on a reduced raster for image-only PDF pages. Upright or ambiguous pages retain their existing alignment.
- Reuse accepted deskew corrections for scanned tables and map the evidence bounds back onto the source scan.

### 2026-12-05 — Rotated images on mixed PDF pages

- Use the same orientation, deskew, and coordinate mapping for whole scans and embedded image regions. Preserve native text and record the applied correction alongside region evidence.
- Keep completed image results if the page budget leaves some regions deferred. Re-upload retries deferred regions without duplicating completed evidence.

### 2026-12-05 — Borderless scanned tables

- Added header and column inference for scanned numeric tables using aligned OCR word boxes and consistent spacing. It uses the same cell evidence format, source coordinates, and cell budget as ruled tables.
- Added tests for a blank cell, two-column prose, numbered lists, and ambiguous column boundaries.

### 2026-12-05 — Compact table evidence

- Added table IDs to search hits and stored complete extracted tables separately from the text search index, including empty rows and available cell geometry.
- Added compact excerpts for simple numeric tables. They print shared headings once and keep row labels with their values. The first extracted row, row identifiers, and explicit single-line page notes travel with the selected values. Merged layouts and older row-only indexes use a broader excerpt.

## Benchmark baseline

The first local benchmark used three PDFs, 60 pages, and three evidence queries. It compared the existing Chroma lexical path against the SQLite PDF API.

| Measure | Chroma lexical path | SQLite PDF API |
| --- | ---: | ---: |
| Queries with the expected evidence in the top five | 3 of 3 | 3 of 3 |
| Queries with the exact table row and page in the top five | 0 of 3 | 3 of 3 |
| Retrieved characters across the three queries | 29,460 | 3,316 |
| Peak process working set | 350.5 MiB | 47.7 MiB |

The character count measures retrieved evidence volume. Model token counts and answer accuracy still need to be measured against the full source using the same downstream model. Docling's native text-only extractor also ran on the same three PDFs, taking 1.7 seconds at 133.1 MiB peak working set with table extraction disabled. The Docling test covered extraction only. [Docling text-layer mode](https://github.com/docling-project/docling.rs/blob/master/README.md)

A local OCR run processed the 57-page robotics lab manual and recovered 93 OCR lines across image-only pages 3 through 5. The complete upload took 7.7 seconds with about 128 MiB sampled peak aggregate working set across the indexing process and workers. The scan benchmark did not run an answer model or verify all OCR text against a transcript. Dense table cells can still be misread.

With scanned-table extraction enabled, the same manual produced three detected tables on page 3 and two on page 4. Three checks against the page 4 source matched exactly in the top five results, including a row with blank grades. The full run took 8.4 seconds with about 126 MiB sampled peak aggregate working set. One complex page 3 layout was flagged as unsupported, and some short labels still contained OCR errors.

A mixed-page run on the same 57-page manual recognized 29 embedded image regions across 22 pages and added 469 OCR lines. The run took 31.4 seconds at about 128 MiB sampled peak aggregate working set. Eleven crops returned no recognized text. These are coverage and resource measurements. Recognition accuracy across all lines and downstream answer accuracy were outside this run.

A fixture made from three scanned pages of the robotics lab manual turned the pages 90°, 180°, and 270°. PRISM corrected all three and matched the preamble, the marks row, and the experiment requirement in three source checks. One complex table layout still fell back to page OCR. The run took 26.3 seconds at about 196 MiB sampled peak aggregate working set.

A two-page fixture built from the robotics lab manual tilted the grading and experiments pages by 4° and −3.25°. The prior path matched none of the three evidence checks. Deskew matched all three, including both grading table rows, and found two tables. The deskew run took 6.4 seconds at about 174 MiB sampled peak working set across PRISM and its workers.

A three-page mixed-PDF fixture used rotated image crops from the robotics lab manual. The previous crop path found one of the three expected phrases. The shared alignment path found all three for 90°, 180°, and 270° and recorded the applied rotations. In this run ingestion rose from 3.3 to 5.5 seconds and sampled peak aggregate working set rose from about 129 to 150 MiB.

A controlled scan fixture assembled from the lab manual’s grading header and three numeric rows removed their ruling. The previous build returned no table. The new build returned all three exact rows in the top five hits. The run took 2.8 seconds at about 157 MiB sampled peak aggregate working set. The fixture used a single-line header and does not measure multiline headers or tables in the broader corpus.

A grading-page fixture compared the same three selected rows as repeated search matches and as a compact excerpt. The output dropped from 420 to 238 characters, preserved all three rows, and printed their shared header once. The full table retained seven extracted rows, including three with blank cells. The benchmark measured characters rather than model tokens.

## Agreed direction

1. **Phase 1 — Reliable retrieval.** Improve document and web ingestion, OCR, structured evidence, and retrieval quality. Preserve source links, table cells, units, and footnotes. Report partial extraction explicitly. Connect the workflow to model APIs through small adapters.
2. **Phase 2 — Local evidence refinement.** Use lightweight local scoring to select and restructure supporting material for the current question. Verify retained values and qualifiers against the source. Restore essential context when a smaller excerpt loses it. Evaluate compact tabular text, JSON, and XML using measured token counts and answer quality on the target model.

The resource ceiling is **2 GB of system RAM** across PRISM and its workers. When the answer model also runs in system RAM, test the shared deployment within the same ceiling. Benchmarks should track peak memory, latency, evidence recall, source attribution, downstream tokens, and answer accuracy. The first benchmark covered native PDF processing and retrieval. Whole-workflow measurements with an answer model and hard aggregate RAM enforcement are still pending.

Reuse small open-source components where tests and license terms support the choice. SQLite FTS5 is in use. Docling's native parser and local Tesseract OCR are candidates for document processing. Headroom and OpenProvence are candidates for later compression experiments. Review code, model weights, and language-pack licenses separately before distributing them.

## Next milestone

Evaluate more complex borderless layouts, including multiline headers and vertically merged cells. Benchmark extraction and retrieval on a larger corpus. Broader format support, unified file and web indexing, custom databases, and pip or npm packaging are later milestones.

After installing the project dependencies, install the test tools with `python -m pip install pytest reportlab`. Run `python -m pytest -q` and `python smoke_test.py` from the repository root.

### Automatic context from local PDFs

Pass the original question to `prism.prepare_context(question)` to get model-ready evidence. Matching rows share a table excerpt at the first matching rank. Page text retains its citation. The limit counts retrieval hits before grouping. For English extrema, ranking, and aggregate keywords, Prism sends all extracted rows of each retrieved table. If prose takes every retrieval slot, Prism also looks up one matching table. The answer model performs the calculation. Table discovery still depends on lexical matches.

For a direct highest or lowest comparison naming an exact numeric heading, Prism compares every recorded value locally with decimal arithmetic and renders tied rows with the original labels, units, citation, and notes. Qualifiers, ambiguous layouts, and uncertain comparison cells use the full-table path.

Short comparison questions can use ordered words from a unique column heading and the final word of the row heading (for example, “Which category had the highest internal marks?”). Shared headings and extra qualifiers keep the full table.

Use `prism.prepare_context(question, max_chars=1024)` to cap evidence characters including citations and separators. Prism keeps complete table excerpts, skips oversized tables, and can select contiguous complete lines from ranked prose. An empty string means no cited passage fit or retrieval returned no hits.

For a model-specific evidence budget, pass `max_tokens` and `count_tokens` to `prepare_context`. Supply the same tokenizer settings as the downstream model, for example `count_tokens=lambda text: len(tokenizer.encode(text, add_special_tokens=False))`. Prism counts joined evidence with citations and separators. Reserve space separately for chat formatting, the question, and the answer. Both character and token caps can be applied together.

For marks and points lookups where a retrieved table exceeds the evidence budget, Prism can render a cited row with its topic, component values, and row total. It requires native cell geometry, a matching topic, and an explicit additive breakdown that reconciles to the printed total.

For questions naming an identifier and a field, search checks common singular and plural spellings against labeled text. Bounded context prioritizes complete field lines and can omit other blocks for a direct field lookup scoped to the source. Existing indexes work without rebuilding.

Budgeted exam lookups can isolate a numbered question and label its printed parenthesized score. Prism checks additional ranked windows for explicit question numbers and retains lowercase continuation lines. Tied matches fall back to ordinary retrieval.

Budgeted lookups can cite an explicit inline mark or point allocation and a code from a row of repeated code/description pairs. Conflicting matches keep the broader retrieval path.

Numeric lookups can preserve signed values and units by selecting a unique line with an explicit label and assignment. Inline scores are checked inside native cells with known bounds, excluding copied search headers.
