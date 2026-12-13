"""Document endpoints: upload, status, results, pages, history, reprocessing, export."""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from pathlib import PurePath

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..config import get_settings
from ..db import get_db
from ..extraction.fields import OPTIONAL_FIELDS, FieldRequest
from ..models import Document, DocumentStatus, ExtractionProfile, Invoice
from ..pipeline.detect import CorruptedFileError, UnsupportedFileError, detect
from ..queue import enqueue_document, job_id_for
from ..schemas import (
    DocumentOut,
    DocumentResultsOut,
    DocumentStatusOut,
    EventOut,
    Page,
    PageOut,
    UploadItem,
    UploadRejected,
    UploadResponse,
    document_out,
    event_out,
    invoice_out,
    issue_out,
)
from ..storage import get_storage, sha256
from .deps import not_found, require_api_key

router = APIRouter(prefix="/documents", tags=["documents"], dependencies=[Depends(require_api_key)])
export_router = APIRouter(tags=["export"], dependencies=[Depends(require_api_key)])

IMAGE_EXT = {"png": ".png", "jpeg": ".jpg", "tiff": ".tif"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def safe_filename(name: str | None) -> str:
    name = PurePath((name or "upload").replace("\\", "/")).name
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip() or "upload"
    return name[:255]


def _get_doc(db: Session, doc_id: str) -> Document:
    doc = db.get(Document, doc_id)
    if doc is None:
        raise not_found("Document")
    return doc


def _parse_field_request(db: Session, fields: str | None, custom_fields: str | None, profile_id: str | None) -> FieldRequest:
    optional: list[str] = []
    custom: list[str] = []
    if profile_id:
        prof = db.get(ExtractionProfile, profile_id)
        if prof is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown extraction profile")
        optional += prof.optional_fields or []
        custom += prof.custom_fields or []
    if fields:
        optional += [f.strip() for f in fields.split(",") if f.strip()]
    if custom_fields:
        try:
            parsed = json.loads(custom_fields)
            custom += [str(c) for c in parsed] if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            custom += [c.strip() for c in custom_fields.split(",") if c.strip()]
    unknown = [f for f in optional if f not in OPTIONAL_FIELDS]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown field(s): {', '.join(unknown)}")
    dedup = lambda xs: list(dict.fromkeys(xs))  # noqa: E731 - keep order, drop duplicates
    return FieldRequest(dedup(optional), dedup([c.strip()[:80] for c in custom if c.strip()])[:30])


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    buf = bytearray()
    while chunk := await upload.read(1024 * 1024):
        buf.extend(chunk)
        if len(buf) > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "too large")
    return bytes(buf)


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------
@router.post("", response_model=UploadResponse, status_code=status.HTTP_202_ACCEPTED, summary="Upload one or more documents")
async def upload_documents(
    files: list[UploadFile] = File(..., description="PDF, JPG, PNG, TIFF, XLSX, XLS or CSV files"),
    fields: str | None = Form(default=None, description="Comma-separated optional field keys, e.g. due_date,po_number"),
    custom_fields: str | None = Form(
        default=None, description='Custom labels as JSON list or comma-separated, e.g. ["Container No"]'
    ),
    profile_id: str | None = Form(default=None),
    force: bool = Form(default=False, description="Process again even if the same file was uploaded before"),
    db: Session = Depends(get_db),
) -> UploadResponse:
    s = get_settings()
    if len(files) > s.max_files_per_request:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"At most {s.max_files_per_request} files per request")
    request = _parse_field_request(db, fields, custom_fields, profile_id)
    storage = get_storage()
    accepted: list[UploadItem] = []
    rejected: list[UploadRejected] = []
    to_enqueue: list[Document] = []

    for up in files:
        name = safe_filename(up.filename)
        try:
            data = await _read_limited(up, s.max_upload_mb * 1024 * 1024)
        except HTTPException:
            rejected.append(UploadRejected(filename=name, error=f"File exceeds {s.max_upload_mb} MB"))
            continue
        try:
            kind = detect(data, name)
        except (UnsupportedFileError, CorruptedFileError) as exc:
            rejected.append(UploadRejected(filename=name, error=str(exc)))
            continue

        digest = sha256(data)
        if not force:
            existing = db.scalars(
                select(Document)
                .where(Document.sha256 == digest, Document.status != DocumentStatus.FAILED.value)
                .order_by(Document.created_at.desc())
            ).first()
            if existing is not None and (existing.meta or {}).get("fields") == request.to_json():
                accepted.append(UploadItem(document_id=existing.id, filename=name, status=existing.status, deduplicated=True))
                continue

        ext = (
            IMAGE_EXT.get(kind.subtype or "", "")
            if kind.file_type == "image"
            else {"pdf": ".pdf", "xlsx": ".xlsx", "xls": ".xls", "csv": ".csv"}[kind.file_type]
        )
        doc = Document(
            filename=name, file_type=kind.file_type, mime_type=kind.mime_type, size_bytes=len(data),
            sha256=digest, storage_path=storage.save(data, digest, ext), status=DocumentStatus.QUEUED.value,
            stage="queued", progress=0.0, meta={"fields": request.to_json()},
        )  # fmt: skip
        db.add(doc)
        to_enqueue.append(doc)

    db.flush()
    for doc in to_enqueue:
        doc.job_id = job_id_for(doc.id, (doc.attempts or 0) + 1)
    db.commit()  # commit before enqueueing so workers can see the rows
    for doc in to_enqueue:
        enqueue_document(doc.id, doc.job_id)
        accepted.append(UploadItem(document_id=doc.id, filename=doc.filename, status=doc.status, job_id=doc.job_id))
    return UploadResponse(accepted=accepted, rejected=rejected)


# ---------------------------------------------------------------------------
# Read endpoints
# ---------------------------------------------------------------------------
@router.get("", response_model=Page, summary="List documents")
def list_documents(
    status_: str | None = Query(default=None, alias="status"),
    file_type: str | None = None,
    q: str | None = Query(default=None, description="Filename contains"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> Page:
    stmt = select(Document)
    if status_:
        stmt = stmt.where(Document.status == status_)
    if file_type:
        stmt = stmt.where(Document.file_type == file_type)
    if q:
        stmt = stmt.where(Document.filename.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    docs = db.scalars(
        stmt.options(selectinload(Document.invoices)).order_by(Document.created_at.desc()).limit(limit).offset(offset)
    ).all()
    return Page(items=[document_out(d) for d in docs], total=total, limit=limit, offset=offset)


@router.get("/{doc_id}", response_model=DocumentOut, summary="Document metadata")
def get_document(doc_id: str, db: Session = Depends(get_db)) -> DocumentOut:
    return document_out(_get_doc(db, doc_id))


@router.get("/{doc_id}/status", response_model=DocumentStatusOut, summary="Processing status (cheap, for polling)")
def get_status(doc_id: str, db: Session = Depends(get_db)) -> DocumentStatusOut:
    d = _get_doc(db, doc_id)
    return DocumentStatusOut(
        id=d.id, status=d.status, stage=d.stage, progress=d.progress or 0, error_message=d.error_message, attempts=d.attempts or 0
    )


@router.get(
    "/{doc_id}/results", response_model=DocumentResultsOut, summary="Extracted invoices, line items and validation issues"
)
def get_results(doc_id: str, db: Session = Depends(get_db)) -> DocumentResultsOut:
    d = _get_doc(db, doc_id)
    return DocumentResultsOut(
        document=document_out(d),
        invoices=[invoice_out(i) for i in d.invoices],
        document_issues=[issue_out(i) for i in d.issues if i.invoice_id is None],
    )


@router.get("/{doc_id}/pages", response_model=list[PageOut], summary="Extracted text per page / sheet")
def get_pages(
    doc_id: str,
    page_from: int = Query(default=1, ge=1),
    page_to: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
) -> list[PageOut]:
    d = _get_doc(db, doc_id)
    return [
        PageOut(page_no=p.page_no, label=p.label, method=p.method, ocr_confidence=p.ocr_confidence, text=p.text)
        for p in d.pages
        if p.page_no >= page_from and (page_to is None or p.page_no <= page_to)
    ][:200]


@router.get("/{doc_id}/history", response_model=list[EventOut], summary="Processing history")
def get_history(doc_id: str, db: Session = Depends(get_db)) -> list[EventOut]:
    return [event_out(e) for e in _get_doc(db, doc_id).events]


@router.get("/{doc_id}/file", summary="Download the original file")
def get_file(doc_id: str, db: Session = Depends(get_db)) -> FileResponse:
    d = _get_doc(db, doc_id)
    return FileResponse(
        get_storage().path(d.storage_path), media_type=d.mime_type, filename=d.filename, content_disposition_type="inline"
    )


@router.get("/{doc_id}/preview/{page_no}", summary="Rendered page image (PDF page / image frame) as PNG")
def get_preview(
    doc_id: str, page_no: int, width: int = Query(default=1100, ge=200, le=2400), db: Session = Depends(get_db)
) -> Response:
    """Server-side rendering gives the same preview in every browser (including TIFF,
    which browsers cannot display) and lets the UI jump straight to an invoice's page."""
    d = _get_doc(db, doc_id)
    data = get_storage().read(d.storage_path)
    if d.file_type == "pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if not 1 <= page_no <= pdf.page_count:
                raise not_found("Page")
            page = pdf.load_page(page_no - 1)
            zoom = width / max(page.rect.width, 1)
            png = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    elif d.file_type == "image":
        from PIL import Image

        from ..pipeline.ocr import load_image_frames

        frames = load_image_frames(data)
        if not 1 <= page_no <= len(frames):
            raise not_found("Page")
        img = frames[page_no - 1].convert("RGB")
        img.thumbnail((width, width * 2), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        png = buf.getvalue()
    else:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No visual preview for spreadsheets")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


# ---------------------------------------------------------------------------
# Re-processing
# ---------------------------------------------------------------------------
@router.post(
    "/{doc_id}/reprocess", response_model=DocumentStatusOut, status_code=status.HTTP_202_ACCEPTED, summary="Re-run processing"
)
def reprocess(doc_id: str, db: Session = Depends(get_db)) -> DocumentStatusOut:
    d = _get_doc(db, doc_id)
    if d.status == DocumentStatus.PROCESSING.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Document is currently being processed")
    d.status, d.stage, d.progress, d.error_message = DocumentStatus.QUEUED.value, "queued", 0.0, None
    d.job_id = job_id_for(d.id, (d.attempts or 0) + 1)
    db.commit()
    enqueue_document(d.id, d.job_id)
    return DocumentStatusOut(id=d.id, status=d.status, stage=d.stage, progress=0, error_message=None, attempts=d.attempts or 0)


@router.post("/reprocess-failed", summary="Re-queue every failed document")
def reprocess_failed(db: Session = Depends(get_db)) -> dict:
    docs = db.scalars(select(Document).where(Document.status == DocumentStatus.FAILED.value)).all()
    for d in docs:
        d.status, d.stage, d.progress, d.error_message = DocumentStatus.QUEUED.value, "queued", 0.0, None
        d.job_id = job_id_for(d.id, (d.attempts or 0) + 1)
    db.commit()
    for d in docs:
        enqueue_document(d.id, d.job_id)
    return {"requeued": [d.id for d in docs], "count": len(docs)}


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a document and its results")
def delete_document(doc_id: str, db: Session = Depends(get_db)) -> Response:
    d = _get_doc(db, doc_id)
    if d.status == DocumentStatus.PROCESSING.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Document is currently being processed")
    db.delete(d)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Export (feeds ERP / accounting import)
# ---------------------------------------------------------------------------
BASE_COLUMNS = ["document", "source_ref", "invoice_number", "invoice_date", "supplier_name", "customer_name",
                "subtotal", "tax", "total", "currency", "status", "review_reasons"]  # fmt: skip


@export_router.get("/export", summary="Export extracted invoices as CSV, XLSX or JSON")
def export_invoices(
    format: str = Query(default="csv", pattern="^(csv|xlsx|json)$"),
    document_id: str | None = None,
    status_: str | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
):
    stmt = select(Invoice).options(selectinload(Invoice.document), selectinload(Invoice.line_items)).order_by(Invoice.created_at)
    if document_id:
        stmt = stmt.where(Invoice.document_id == document_id)
    if status_:
        stmt = stmt.where(Invoice.status == status_)
    invoices = db.scalars(stmt).all()

    extra_keys: dict[str, str] = {}
    for inv in invoices:
        for k, meta in (inv.extra_fields or {}).items():
            extra_keys.setdefault(k, meta.get("label") or k)
    rows = []
    for inv in invoices:
        o = invoice_out(inv)
        row = {
            "document": inv.document.filename, "source_ref": inv.source_ref, "invoice_number": o.invoice_number,
            "invoice_date": o.invoice_date.isoformat() if o.invoice_date else None, "supplier_name": o.supplier_name,
            "customer_name": o.customer_name, "subtotal": o.subtotal, "tax": o.tax, "total": o.total,
            "currency": o.currency, "status": o.status, "review_reasons": ";".join(o.review_reasons),
        }  # fmt: skip
        for k, label in extra_keys.items():
            row[label] = ((inv.extra_fields or {}).get(k) or {}).get("value")
        rows.append((row, o))
    columns = BASE_COLUMNS + list(extra_keys.values())

    if format == "json":
        payload = [{**r, "line_items": [li.model_dump() for li in o.line_items]} for r, o in rows]
        return Response(json.dumps(payload, indent=2, default=str), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="invoices.json"'})  # fmt: skip
    if format == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r, _ in rows:
            w.writerow(r)
        return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="invoices.csv"'})  # fmt: skip

    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Invoices"
    ws.append(columns)
    for r, _ in rows:
        ws.append([r.get(c) for c in columns])
    items = wb.create_sheet("Line items")
    items.append(["invoice_number", "document", "position", "description", "quantity", "unit_price", "amount"])
    for r, o in rows:
        for li in o.line_items:
            items.append(
                [r["invoice_number"], r["document"], li.position + 1, li.description, li.quantity, li.unit_price, li.amount]
            )
    for sheet in (ws, items):
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return StreamingResponse(out, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": 'attachment; filename="invoices.xlsx"'})  # fmt: skip
