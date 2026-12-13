"""PDF text extraction with per-page OCR fallback.

* Digital pages: text layer via PyMuPDF (~1-3 ms/page, so 1000-page PDFs are fast).
* Scanned pages (no / tiny text layer): rendered at `ocr_dpi` and OCR'd in a process
  pool, in bounded batches so memory stays flat even for very large scans.
* Mixed PDFs are handled page by page.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

import pymupdf as fitz  # PyMuPDF

from ..config import get_settings
from .detect import CorruptedFileError
from .layout import words_to_text
from .ocr import ocr_image_bytes

log = logging.getLogger(__name__)

ProgressFn = Callable[[int, int], None]
_ALNUM = re.compile(r"[A-Za-z0-9]")


@dataclass
class PageText:
    page_no: int  # 1-based
    text: str
    method: str  # text | ocr | sheet
    ocr_confidence: float | None = None
    label: str | None = None


def open_pdf(data: bytes) -> fitz.Document:
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:  # fitz raises several internal types
        raise CorruptedFileError(f"Cannot open PDF: {exc}") from exc
    if doc.needs_pass and not doc.authenticate(""):
        raise CorruptedFileError("PDF is password-protected")
    if doc.page_count == 0:
        raise CorruptedFileError("PDF has no pages")
    return doc


def _needs_ocr(text: str) -> bool:
    return len(_ALNUM.findall(text)) < get_settings().min_text_chars_per_page


def _batched(items: list[int], size: int) -> Iterator[list[int]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def extract_pdf(data: bytes, progress: ProgressFn | None = None) -> list[PageText]:
    settings = get_settings()
    doc = open_pdf(data)
    try:
        total = doc.page_count
        if total > settings.max_pdf_pages:
            raise CorruptedFileError(f"PDF has {total} pages; limit is {settings.max_pdf_pages} (DOCINTEL_MAX_PDF_PAGES)")
        pages: list[PageText | None] = [None] * total
        ocr_needed: list[int] = []

        # Pass 1: text layer (fast).
        for i in range(total):
            try:
                words = doc.load_page(i).get_text("words")
                text = words_to_text((w[0], w[1], w[2], w[3], w[4]) for w in words)
            except Exception as exc:  # one broken page must not kill a 1000-page file
                log.warning("page %s text extraction failed: %s", i + 1, exc)
                text = ""
            if _needs_ocr(text):
                ocr_needed.append(i)
            else:
                pages[i] = PageText(i + 1, text.strip(), "text")
        done = total - len(ocr_needed)
        if progress:
            progress(done, total)

        # Pass 2: OCR scanned pages in bounded parallel batches.
        if ocr_needed:
            workers = settings.ocr_workers or os.cpu_count() or 2
            zoom = settings.ocr_dpi / 72.0
            matrix = fitz.Matrix(zoom, zoom)

            def render(idx: int) -> bytes:
                pix = doc.load_page(idx).get_pixmap(matrix=matrix, colorspace=fitz.csGRAY, alpha=False)
                return pix.tobytes("png")

            if len(ocr_needed) == 1 or workers == 1:
                for idx in ocr_needed:
                    text, conf = ocr_image_bytes(render(idx))
                    pages[idx] = PageText(idx + 1, text, "ocr", conf)
                    done += 1
                    if progress:
                        progress(done, total)
            else:
                with ProcessPoolExecutor(max_workers=workers) as pool:
                    for batch in _batched(ocr_needed, workers * 2):
                        images = [render(idx) for idx in batch]
                        for idx, (text, conf) in zip(batch, pool.map(ocr_image_bytes, images), strict=True):
                            pages[idx] = PageText(idx + 1, text, "ocr", conf)
                            done += 1
                        if progress:
                            progress(done, total)
        return [p for p in pages if p is not None]
    finally:
        doc.close()
