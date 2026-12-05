# PRISM — Pre-Retrieval Information Signal Middleware

PRISM provides an Information Optimization Layer (IOL) that sits between retrieval and any downstream consumer. The IOL performs light-weight, explainable preprocessing (noise filtering, deduplication, contradiction detection and extractive compression) before sending a compact, high-density context to a model.

**This README explains how to install, run and configure PRISM.**

**Files to know**
- `pipeline.py` — orchestration entry point and demo ([pipeline.py](pipeline.py))
- `config.py` — all runtime tunables: `IOLConfig` and `PipelineConfig` ([config.py](config.py))
- `consumer/llm_consumer.py` — optional LLM consumer wrapper ([consumer/llm_consumer.py](consumer/llm_consumer.py))

## Quickstart

1. Install core dependencies:

```powershell
python -m pip install -r requirements.txt
```

2. Run the offline optimizer smoke test. It uses NumPy and deterministic embeddings.

```powershell
python smoke_test.py
```

3. Index a UTF-8 text file and ask a question from the same working directory.

```powershell
'PRISM retrieves and compresses relevant passages before answering a question.' | Set-Content -Encoding UTF8 sample.txt
python prism_cli.py --offline ingest --text sample.txt
python prism_cli.py --offline query "What does PRISM do?"
```

The CLI also accepts repeatable `--pdf` and `--url` options. The default Chroma index is stored in `.chroma`. Offline mode uses lexical matching in the dedicated local `prism-lexical` collection and returns optimized context. Use `--offline` for both commands. To use semantic embeddings, run both commands without `--offline`. The first semantic run may download the embedding model. To generate an answer with Claude, install Anthropic and set the API key as described below.

Run `python pipeline.py` for the live Wikipedia demo. On systems where Python is available as `python3` or `py`, use that command in place of `python`.

## Local PDF upload API

```python
import prism

receipt = prism.add_file("report.pdf")
evidence = prism.prepare("Which figures apply to the audit?")
```

The API creates and reopens an SQLite index in `.prism` in the working directory. Set `PRISM_DIR` to choose a different local storage directory. An upload can also supply bytes or a binary stream with `filename="report.pdf"`. Results include the source name and one-based page number, and detected table rows include their original cells and page coordinates. The receipt lists pages with no extractable native text and pages containing images. This path uses the native PDF text layer and ruled tables. Image understanding beyond text recognition is an upcoming milestone. The upload API and the Chroma-backed CLI currently maintain separate indexes.

### Optional local OCR

Install the local engine with `python -m pip install -r requirements-ocr.txt` and place the [Tesseract language data](https://github.com/tesseract-ocr/tessdata_fast) in `.prism/tessdata`, or set `PRISM_TESSDATA_DIR` to the folder containing the data. The default language is English (`eng`). Set `PRISM_OCR_LANG` to select other installed language codes.

When the engine and data are available, `prism.add_file(...)` attempts OCR on image-bearing pages without native text. It processes one page at a time, with a 20-second worker timeout and a capped raster size. Evidence includes page coordinates and the OCR engine confidence score. The receipt lists recovered pages in `ocr_pages` and incomplete pages in `ocr_issues`. Re-uploading the same file retries the incomplete pages. Set `PRISM_OCR=off` to disable recognition.

Image-only pages can be corrected by 90°, 180°, or 270° before OCR. Put `osd.traineddata` alongside the recognition language data to enable Tesseract’s orientation hint. PRISM can also try a bounded set of alternate orientations when the initial read is weak. The receipt records accepted corrections in `scan_rotations`. Text and table coordinates stay relative to the original page. These corrections also apply to eligible embedded image crops. PRISM also checks image-only pages for slight tilt and can apply corrections up to 6° when alignment improves clearly. The receipt records applied corrections in `scan_skews`. Text and table results include the enclosing bounds on the source page.

A separate bounded worker attempts table recovery on the same scanned pages. PRISM supports straight ruled grids and borderless tables with clear headers, aligned columns, and repeated numeric values. Borderless rows carry `table_layout="borderless"`. If a probable numeric table has ambiguous column boundaries, the receipt reports the gap and page OCR stays searchable. The index stores rows with original cell coordinates, detected horizontal spans, and per-cell recognition status and confidence. A blank cell is separate from a merged slot or an unreadable cell. The receipt exposes `scan_table_counts` and `scan_table_issues`. Page OCR remains available if the table worker times out or encounters an unsupported layout. A zero count means the worker found no supported grid.

### Images on pages with native text

PRISM also looks for text inside eligible embedded images on mixed pages. It OCRs up to six image regions per page in one bounded worker and keeps native text available. Image-derived hits include `kind="ocr_image_text"`, the applied rotation and tilt correction, and line coordinates in the original page. The region receipt also preserves the original image bounds.

The upload receipt lists the considered crops in `mixed_image_regions`. It reports skipped small regions, large regions with substantial native text overlays, budget exclusions, failures, and crops with no recognized text. Crops deferred when a page runs out of processing time remain eligible on re-upload. Re-uploading a PDF from an older index can add this evidence without changing native evidence IDs. This pass reads text in images and does not reconstruct tables within those crops.

### Compact table evidence

Table hits from `prism.prepare(...)` include a `table_id` and the original one-based row number. Use `prism.get_table(table_id)` for all extracted rows, cell coordinates, and recognised page notes. Use `prism.prepare_table(table_id, rows=..., columns=...)` for a compact excerpt.

```python
hit = next(item for item in prism.prepare("What is the Apply grade?") if "table_id" in item)
context = prism.prepare_table(hit["table_id"], rows=[hit["row"]])
```

Simple numeric table excerpts keep the first extracted row and row labels, print headings once, and use delimited fields for the selected cells. Empty fields stay blank. Unreadable and unresolved cells are marked. For merged or uncertain layouts, PRISM returns the broader extracted table. The excerpt retains explicitly marked single-line notes from the source page. It labels results from an older row-only index as potentially incomplete.

## Web crawling

Index a site from a seed URL using a bounded same-origin crawl. The crawler checks `robots.txt` and applies page, depth, response size, and time limits. Use the final URL of the site you want to crawl.

```powershell
python prism_cli.py --offline ingest --crawl https://example.com/ --max-pages 10 --max-depth 1
```

## Model API integration

Keep retrieval local with `--offline` and explicitly choose where to send the prepared evidence and original question. A local endpoint requires no API key. For an authenticated endpoint, set `PRISM_API_KEY` in the environment.

```powershell
python prism_cli.py --offline query "What does PRISM do?" --api-base-url http://localhost:11434/v1 --api-model YOUR_MODEL
```

The endpoint must implement Chat Completions. PRISM submits the original question as its own message and does not request provider web or file tools. For development, run `python -m pytest -q`.

## Configuration

The CLI and Chroma pipeline read settings from two dataclasses in `config.py`: `IOLConfig` and `PipelineConfig`.

- `IOLConfig` (important fields):
    - `near_dedup_threshold` (float, default 0.92): cosine similarity ceiling for removing semantically duplicate sentences. Lower → more aggressive dedup.
    - `min_sentence_length` (int, default 20): sentences shorter than this are treated as noise and dropped.
    - `mmr_lambda` (float, default 0.6): controls MMR tradeoff (1.0 relevance, 0.0 diversity).
    - `target_token_budget` (Optional[int]): override consumer token budget for extractive compression.
    - `consumer_type` (str): one of `large_llm` / `small_llm` / `classifier` used to pick default budgets.
    - `detect_contradictions` (bool): toggle simple numeric-claim contradiction detection.

- `PipelineConfig` (important fields):
    - `embedding_model` (str): default embedding model name (`all-MiniLM-L6-v2`). Change to a different model if needed.
    - `retrieval_top_k` (int): how many chunks to retrieve from the vector store per query.
    - `chroma_collection` (str): Chroma collection name (default `prism`).
    - `chroma_persist_directory` (str): local on-disk Chroma folder (default `.chroma`).
    - `chroma_mode` (str): `local` for disk persistence or `cloud` for Chroma Cloud.
    - `chroma_tenant`, `chroma_database`, `chroma_api_key`: Chroma Cloud identity and auth values.
    - `chroma_host`, `chroma_port`, `chroma_ssl`: Cloud endpoint settings (defaults match `api.trychroma.com`).

`PipelineConfig` also reads these values from environment variables or a local `.env` file if present:

- `CHROMA_MODE`
- `CHROMA_DB_DIR`
- `CHROMA_TENANT`
- `CHROMA_DATABASE`
- `CHROMA_API_KEY`
- `CHROMA_HOST`
- `CHROMA_PORT`
- `CHROMA_SSL`

By default the project stays on local Chroma (`CHROMA_MODE=local`). To switch back to Chroma Cloud later, set the cloud values below:

```powershell
$env:CHROMA_MODE = "cloud"
$env:CHROMA_HOST = "api.trychroma.com"
$env:CHROMA_PORT = "443"
$env:CHROMA_SSL = "true"
$env:CHROMA_TENANT = "your-tenant"
$env:CHROMA_DATABASE = "PRISM"
$env:CHROMA_API_KEY = "your-api-key"
```

Chroma Cloud uses the same add/query API as local Chroma, so the pipeline code does not need a separate search migration. When `CHROMA_MODE=cloud` and the cloud credentials are present, the project uses `chromadb.CloudClient(...)`.

If you already have data in local `.chroma/`, copy it to the cloud collection with:

```powershell
py scripts/migrate_chroma_cloud.py --source-dir .chroma --source-collection prism --target-collection prism
```

To change settings programmatically, pass a custom `PipelineConfig` to `IOLPipeline`:

```python
from pipeline import IOLPipeline
from config import PipelineConfig, IOLConfig

cfg = PipelineConfig(iol=IOLConfig(near_dedup_threshold=0.90, consumer_type="small_llm"))
pipeline = IOLPipeline(cfg)
```

## Consumer / LLM integration

The project separates core IOL code from consumer-specific dependencies. If you want to enable the `consumer/llm_consumer.py` wrapper (Anthropic/Claude), install the consumer requirements and set an API key.

Install consumer deps (if provided):

```powershell
python -m pip install anthropic
```

Set the API key (PowerShell):

```powershell
$env:ANTHROPIC_API_KEY = "sk-..."
```

Or (cmd.exe):

```bat
setx ANTHROPIC_API_KEY "sk-..."
```

Queries through `prism_cli.py` or `pipeline.py` use the consumer when the SDK and API key are available.

## Sources and retrieval

- `sources/` contains lightweight adapters:
    - `web_source.py` — `trafilatura` based HTML extraction.
    - `pdf_source.py` — `pdfplumber` based PDF extraction.
    - `db_source.py` — `SQLAlchemy` adapter returning rows as text.

- `retrieval/vectorstore.py` uses `chromadb` + the embedding model supplied by `sentence-transformers`. By default it creates a collection named `prism`.

Customizing Chroma/embedding behavior:
- Change `PipelineConfig.embedding_model` to use a different `sentence-transformers` model.
- To adjust Chroma persistence or advanced settings, configure the `chromadb` client via environment variables or the `chromadb` API — consult the `chromadb` docs for advanced options.

## Troubleshooting & tips

- If embeddings fail to load, ensure `sentence-transformers` and its dependencies are installed (this may download models).
- If `chromadb` reports no documents after indexing, ensure `vectorstore.add_documents()` was called and check the collection name in `PipelineConfig.chroma_collection`.
- For offline development, use `smoke_test.py` which avoids heavy deps by using a `FakeModel`.

## Attribution

All developer-facing docstrings and comments were generated with the assistance of GitHub Copilot and consolidated in this README to keep source files concise.

