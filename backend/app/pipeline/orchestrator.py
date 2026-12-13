"""Document processing job - the end-to-end pipeline run by background workers.

    load file -> text extraction (PDF text layer / OCR / spreadsheet parser)
              -> split into invoices -> AI / rule extraction -> persist
              -> validation + cross-document checks -> search indexing -> done

Each stage is recorded in `processing_events` (timeline + timings) and progress is
written to the document row so the UI can show a live progress bar. A failure never
leaves a half-written result: the error is recorded, the status becomes `failed` and
the job can be re-run from the API (`POST /documents/{id}/reprocess`)."""

from __future__ import annotations

import io
import logging
import os
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import UTC, datetime
from statistics import mean

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..extraction.base import ExtractionResult
from ..extraction.engine import extract_text
from ..extraction.fields import OPTIONAL_FIELDS, FieldRequest, custom_spec
from ..extraction.normalize import money_str, normalize_invoice_number
from ..models import (
    Chunk,
    Document,
    DocumentPage,
    DocumentStatus,
    Invoice,
    LineItem,
    ProcessingEvent,
    ValidationIssue,
)
from ..search.index import index_document
from ..storage import get_storage
from ..validation.service import refresh_document_status, revalidate
from .detect import CorruptedFileError, UnsupportedFileError
from .ocr import load_image_frames, ocr_image_bytes
from .pdf import PageText, extract_pdf
from .segment import split_invoices
from .spreadsheet import parse_spreadsheet

log = logging.getLogger(__name__)

PERMANENT_ERRORS = (CorruptedFileError, UnsupportedFileError)


# ---------------------------------------------------------------------------
# Progress / event helpers
# ---------------------------------------------------------------------------
class Tracker:
    """Writes progress and stage events using short, separate transactions so the UI
    sees updates while the main work is still running."""

    def __init__(self, document_id: str):
        self.document_id = document_id
        self._last_write = 0.0
        self._stage_start = time.perf_counter()

    def _update(self, **values) -> None:
        with SessionLocal() as s:
            doc = s.get(Document, self.document_id)
            if doc is not None:
                for k, v in values.items():
                    setattr(doc, k, v)
                s.commit()

    def stage(self, name: str, progress: float, message: str | None = None) -> None:
        self._stage_start = time.perf_counter()
        self._update(stage=name, progress=progress)
        self.event(name, "started", message)

    def done(self, name: str, message: str | None = None) -> None:
        self.event(name, "completed", message, int((time.perf_counter() - self._stage_start) * 1000))

    def event(self, stage: str, status: str, message: str | None = None, duration_ms: int | None = None) -> None:
        with SessionLocal() as s:
            s.add(
                ProcessingEvent(
                    document_id=self.document_id, stage=stage, status=status, message=message, duration_ms=duration_ms
                )
            )
            s.commit()

    def progress(self, lo: float, hi: float):
        def cb(done: int, total: int) -> None:
            now = time.monotonic()
            if now - self._last_write < 0.5 and done < total:
                return  # throttle DB writes on 1000-page files
            self._last_write = now
            self._update(progress=round(lo + (hi - lo) * done / max(total, 1), 1))

        return cb


# ---------------------------------------------------------------------------
# Stage 1 - text extraction per file type
# ---------------------------------------------------------------------------
def _extract_images(data: bytes, progress) -> list[PageText]:
    from PIL import Image  # noqa: F401  (ensures Pillow is importable before forking)

    frames = load_image_frames(data)
    pngs = []
    for frame in frames:
        buf = io.BytesIO()
        (frame.convert("RGB") if frame.mode not in ("L", "RGB") else frame).save(buf, format="PNG")
        pngs.append(buf.getvalue())
    workers = min(len(pngs), get_settings().ocr_workers or os.cpu_count() or 2)
    if workers <= 1:
        results = []
        for i, png in enumerate(pngs):
            results.append(ocr_image_bytes(png))
            progress(i + 1, len(pngs))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(ocr_image_bytes, pngs))
        progress(len(pngs), len(pngs))
    return [PageText(i + 1, t, "ocr", c, label=f"frame {i + 1}" if len(pngs) > 1 else None) for i, (t, c) in enumerate(results)]


# ---------------------------------------------------------------------------
# Stage 3 - ExtractionResult -> ORM
# ---------------------------------------------------------------------------
def _extra_label(key: str, request: FieldRequest) -> str:
    if key in OPTIONAL_FIELDS:
        return OPTIONAL_FIELDS[key].label
    for label in request.custom:
        if custom_spec(label).key == key:
            return label
    return key


def to_invoice(doc: Document, res: ExtractionResult, position: int, request: FieldRequest, page_range=None) -> Invoice:
    g = res.get
    inv = Invoice(
        document_id=doc.id,
        position=position,
        source_ref=res.source_ref,
        page_from=page_range[0] if page_range else None,
        page_to=page_range[1] if page_range else None,
        invoice_number=g("invoice_number"),
        invoice_number_norm=normalize_invoice_number(g("invoice_number")),
        invoice_date=g("invoice_date"),
        supplier_name=g("supplier_name"),
        customer_name=g("customer_name"),
        subtotal=g("subtotal"),
        tax=g("tax"),
        total=g("total"),
        currency=g("currency"),
        confidence={k: round(fv.confidence, 3) for k, fv in res.fields.items()},
        evidence={k: fv.evidence for k, fv in res.fields.items() if fv.evidence},
        extractor=res.extractor,
        extraction_notes=list(res.notes),
        extra_fields={
            key: {
                "label": _extra_label(key, request),
                "value": money_str(fv.value)
                if hasattr(fv.value, "quantize")
                else (fv.value.isoformat() if hasattr(fv.value, "isoformat") else fv.value),
                "confidence": round(fv.confidence, 3),
                "evidence": fv.evidence,
            }
            for key, fv in res.extra.items()
        },
        raw_extraction=res.to_json(),
    )
    inv.line_items = [
        LineItem(position=i, description=li.description, quantity=li.quantity, unit_price=li.unit_price, amount=li.amount)
        for i, li in enumerate(res.line_items)
    ]
    return inv


def _reset(session: Session, doc: Document) -> None:
    for model in (Chunk, ValidationIssue, Invoice, DocumentPage):
        session.execute(delete(model).where(model.document_id == doc.id))
    session.flush()
    session.expire(doc)


# ---------------------------------------------------------------------------
# Job entry point
# ---------------------------------------------------------------------------
def process_document(document_id: str) -> str:
    settings = get_settings()
    tracker = Tracker(document_id)
    started = time.perf_counter()
    session = SessionLocal()
    try:
        doc = session.get(Document, document_id)
        if doc is None:
            raise ValueError(f"Document {document_id} not found")
        _reset(session, doc)
        session.commit()
        doc = session.get(Document, document_id)
        doc.status = DocumentStatus.PROCESSING.value
        doc.attempts = (doc.attempts or 0) + 1
        doc.error_message = None
        doc.progress = 1.0
        session.commit()
        request = FieldRequest.from_json((doc.meta or {}).get("fields"))
        tracker.event("pipeline", "started", f"attempt {doc.attempts}, extractor={settings.extractor}")

        data = get_storage().read(doc.storage_path)

        # ---- Stage 1: text extraction -------------------------------------------
        tracker.stage("text_extraction", 5)
        sheet_result = None
        if doc.file_type == "pdf":
            pages = extract_pdf(data, tracker.progress(5, 60))
        elif doc.file_type == "image":
            pages = _extract_images(data, tracker.progress(5, 60))
        else:
            sheet_result = parse_spreadsheet(data, doc.file_type, request)
            pages = sheet_result.pages
        ocr_pages = [p for p in pages if p.method == "ocr"]
        doc.page_count = len(pages)
        doc.ocr_confidence = round(mean(p.ocr_confidence or 0 for p in ocr_pages), 1) if ocr_pages else None
        methods = {p.method for p in pages}
        doc.text_method = (
            "spreadsheet"
            if methods == {"sheet"}
            else "ocr"
            if methods == {"ocr"}
            else "digital"
            if methods == {"text"}
            else "mixed"
        )
        session.add_all(
            DocumentPage(
                document_id=doc.id,
                page_no=p.page_no,
                label=p.label,
                method=p.method,
                ocr_confidence=p.ocr_confidence,
                text=p.text,
            )
            for p in pages
        )
        session.commit()
        tracker.done("text_extraction", f"{len(pages)} page(s), method={doc.text_method}, ocr_pages={len(ocr_pages)}")

        if not any(p.text.strip() for p in pages):
            raise CorruptedFileError("No readable text could be extracted (blank or unreadable document)")

        # ---- Stage 2+3: split into invoices and extract fields ----------------------
        tracker.stage("extraction", 62)
        results: list[tuple[ExtractionResult, tuple[int, int] | None]] = []
        if sheet_result is not None:
            results += [(r, None) for r in sheet_result.invoices]
            for page in sheet_result.form_sheets:
                r = extract_text(page.text, request)
                r.source_ref = f"sheet '{page.label}'"
                results.append((r, None))
        else:
            segments = split_invoices(pages)
            workers = 4 if settings.extractor != "rules" else 1  # LLM calls are I/O bound
            with ThreadPoolExecutor(max_workers=workers) as pool:
                extracted = list(pool.map(lambda seg: extract_text(seg.text, request), segments))
            for seg, r in zip(segments, extracted, strict=True):
                r.source_ref = seg.ref
                results.append((r, (seg.pages[0].page_no, seg.pages[-1].page_no)))
        invoices = [to_invoice(doc, r, i, request, pr) for i, (r, pr) in enumerate(results)]
        session.add_all(invoices)
        session.commit()  # short transactions: progress/event writers never wait on us
        tracker.done("extraction", f"{len(invoices)} invoice(s) extracted")

        # ---- Stage 4: validation + cross-document verification ----------------------
        tracker.stage("validation", 85)
        session.refresh(doc)
        for inv in invoices:
            revalidate(session, inv)
        n_review = sum(1 for inv in invoices if inv.status == "needs_review")
        session.commit()
        tracker.done("validation", f"{n_review} of {len(invoices)} invoice(s) need review")

        # ---- Stage 5: search index ----------------------------------------------------
        tracker.stage("indexing", 93)
        session.refresh(doc)
        n_chunks = index_document(session, doc)
        session.commit()
        tracker.done("indexing", f"{n_chunks} search chunk(s)")

        # ---- Finalise -------------------------------------------------------------------
        doc.status = DocumentStatus.COMPLETED.value
        refresh_document_status(session, doc)
        doc.stage = "done"
        doc.progress = 100.0
        doc.processing_ms = int((time.perf_counter() - started) * 1000)
        doc.completed_at = datetime.now(UTC)
        session.commit()
        tracker.event("pipeline", "completed", f"status={doc.status}", doc.processing_ms)
        return doc.status
    except Exception as exc:
        session.rollback()
        permanent = isinstance(exc, PERMANENT_ERRORS)
        log.exception("processing failed for %s", document_id)
        with SessionLocal() as s:
            doc = s.get(Document, document_id)
            if doc is not None:
                doc.status = DocumentStatus.FAILED.value
                doc.error_message = f"{type(exc).__name__}: {exc}"[:2000]
                doc.processing_ms = int((time.perf_counter() - started) * 1000)
                s.commit()
        tracker.event("pipeline", "failed", f"{type(exc).__name__}: {exc}"[:2000])
        if permanent:
            return DocumentStatus.FAILED.value
        raise  # transient -> let the queue retry
    finally:
        session.close()
