"""Optional Tesseract configuration and per-page process budgets."""

from importlib.util import find_spec
from pathlib import Path
import json
import os
import re
import subprocess
import sys


PAGE_TIMEOUT_SECONDS = 20


def configuration(root):
    if os.environ.get("PRISM_OCR", "auto").lower() == "off":
        return None
    if find_spec("tesserocr") is None:
        return None

    language = os.environ.get("PRISM_OCR_LANG", "eng")
    if not re.fullmatch(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*", language):
        raise ValueError("PRISM_OCR_LANG must contain Tesseract language codes joined by +")
    path = Path(os.environ.get("PRISM_TESSDATA_DIR") or os.environ.get("TESSDATA_PREFIX") or root / "tessdata")
    if not all((path / f"{code}.traineddata").is_file() for code in language.split("+")):
        return None
    return path.resolve(), language


def scan_page(pdf_path, page, config):
    lines, error = _run_worker(pdf_path, page, config, "text")
    return (lines, None) if lines else ([], error or "no_text_recognized")


def scan_tables(pdf_path, page, config, rotation=0, skew=0):
    return _run_worker(pdf_path, page, config, "tables", json.dumps([rotation, skew]))


def scan_regions(pdf_path, page, config, bounds):
    return _run_worker(pdf_path, page, config, "regions", json.dumps(bounds))


def _run_worker(pdf_path, page, config, mode, *options):
    data_dir, language = config
    worker = Path(__file__).with_name("_ocr_worker.py")
    try:
        response = subprocess.run(
            [sys.executable, "-B", str(worker), str(pdf_path), str(page), str(data_dir), language, mode, *options],
            capture_output=True, check=True, timeout=PAGE_TIMEOUT_SECONDS,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, subprocess.CalledProcessError):
        return None, "worker_failed"
    try:
        result = json.loads(response.stdout)
    except (UnicodeError, ValueError):
        return None, "worker_failed"
    return result, None
