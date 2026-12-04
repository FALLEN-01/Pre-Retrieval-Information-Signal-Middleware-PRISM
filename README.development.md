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

## Benchmark baseline

The first local benchmark used three PDFs, 60 pages, and three evidence queries. It compared the existing Chroma lexical path against the SQLite PDF API.

| Measure | Chroma lexical path | SQLite PDF API |
| --- | ---: | ---: |
| Queries with the expected evidence in the top five | 3 of 3 | 3 of 3 |
| Queries with the exact table row and page in the top five | 0 of 3 | 3 of 3 |
| Retrieved characters across the three queries | 29,460 | 3,316 |
| Peak process working set | 350.5 MiB | 47.7 MiB |

The character count measures retrieved evidence volume. Model token counts and answer accuracy still need to be measured against the full source using the same downstream model. Docling's native text-only extractor also ran on the same three PDFs, taking 1.7 seconds at 133.1 MiB peak working set with table extraction disabled. The Docling test covered extraction only. [Docling text-layer mode](https://github.com/docling-project/docling.rs/blob/master/README.md)

## Agreed direction

1. **Phase 1 — Reliable retrieval.** Improve document and web ingestion, OCR, structured evidence, and retrieval quality. Preserve source links, table cells, units, and footnotes. Report partial extraction explicitly. Connect the workflow to model APIs through small adapters.
2. **Phase 2 — Local evidence refinement.** Use lightweight local scoring to select and restructure supporting material for the current question. Verify retained values and qualifiers against the source. Restore essential context when a smaller excerpt loses it. Evaluate compact tabular text, JSON, and XML using measured token counts and answer quality on the target model.

The resource ceiling is **2 GB of system RAM** across PRISM and its workers. When the answer model also runs in system RAM, test the shared deployment within the same ceiling. Benchmarks should track peak memory, latency, evidence recall, source attribution, downstream tokens, and answer accuracy. The first benchmark covered native PDF processing and retrieval. Whole-workflow measurements including OCR and the answer model are still pending.

Reuse small open-source components where tests and license terms support the choice. SQLite FTS5 is in use. Docling's native parser and local Tesseract OCR are candidates for document processing. Headroom and OpenProvence are candidates for later compression experiments. Review code, model weights, and language-pack licenses separately before distributing them.

## Next milestone

Add bounded local OCR for image-only PDF pages. Verify that recognition can stop at its per-page limit, retain page coordinates, and surface timeouts or unreadable pages. Compare it against the existing native-text baseline before making it part of the default path. Broader format support, unified file and web indexing, custom databases, and pip or npm packaging are later milestones.

After installing the project dependencies, install the test tools with `python -m pip install pytest reportlab`. Run `python -m pytest -q` and `python smoke_test.py` from the repository root.
