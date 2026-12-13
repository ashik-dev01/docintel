"""Pydantic request / response models (the public API contract, shown in /docs).

Money is serialised as a decimal *string* ("1234.50"), never a float, so no
precision is lost between the database, the API and the UI."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from .extraction.normalize import money_str
from .models import Correction, Document, Invoice, LineItem, ProcessingEvent, ValidationIssue


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------
class LineItemOut(BaseModel):
    position: int
    description: str | None
    quantity: str | None
    unit_price: str | None
    amount: str | None


class IssueOut(BaseModel):
    id: int
    invoice_id: str | None
    code: str
    severity: str
    field: str | None
    message: str
    details: dict[str, Any]


class CorrectionOut(BaseModel):
    field: str
    old_value: str | None
    new_value: str | None
    corrected_by: str
    created_at: datetime


class InvoiceOut(BaseModel):
    id: str
    document_id: str
    position: int
    source_ref: str | None
    page_from: int | None
    page_to: int | None
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    subtotal: str | None
    tax: str | None
    total: str | None
    currency: str | None
    confidence: dict[str, float]
    evidence: dict[str, str]
    extra_fields: dict[str, dict[str, Any]]
    extractor: str
    status: str
    review_reasons: list[str]
    line_items: list[LineItemOut]
    issues: list[IssueOut]
    corrections: list[CorrectionOut]
    updated_at: datetime


class DocumentOut(BaseModel):
    id: str
    filename: str
    file_type: str
    mime_type: str
    size_bytes: int
    status: str
    stage: str | None
    progress: float
    error_message: str | None
    attempts: int
    page_count: int | None
    text_method: str | None
    ocr_confidence: float | None
    processing_ms: int | None
    requested_fields: dict[str, Any]
    invoice_count: int
    review_count: int
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class DocumentStatusOut(BaseModel):
    id: str
    status: str
    stage: str | None
    progress: float
    error_message: str | None
    attempts: int


class DocumentResultsOut(BaseModel):
    document: DocumentOut
    invoices: list[InvoiceOut]
    document_issues: list[IssueOut]


class EventOut(BaseModel):
    stage: str
    status: str
    message: str | None
    duration_ms: int | None
    created_at: datetime


class PageOut(BaseModel):
    page_no: int
    label: str | None
    method: str
    ocr_confidence: float | None
    text: str


class UploadItem(BaseModel):
    document_id: str
    filename: str
    status: str
    deduplicated: bool = False
    job_id: str | None = None


class UploadRejected(BaseModel):
    filename: str
    error: str


class UploadResponse(BaseModel):
    accepted: list[UploadItem]
    rejected: list[UploadRejected]


class Page(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------
class LineItemIn(BaseModel):
    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None


class InvoiceUpdate(BaseModel):
    """Manual correction. Only the fields present in the request body are changed."""

    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: str | None = None
    tax: str | None = None
    total: str | None = None
    currency: str | None = Field(default=None, max_length=8)
    line_items: list[LineItemIn] | None = None
    extra_fields: dict[str, str | None] | None = None
    corrected_by: str = Field(default="reviewer", max_length=128)


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=500)
    optional_fields: list[str] = []
    custom_fields: list[str] = Field(default=[], max_length=30)

    @field_validator("custom_fields")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        return [c.strip()[:80] for c in v if c and c.strip()]


class ProfileOut(ProfileIn):
    id: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Serialisers (ORM -> response)
# ---------------------------------------------------------------------------
def line_item_out(li: LineItem) -> LineItemOut:
    return LineItemOut(
        position=li.position, description=li.description, quantity=money_str(li.quantity),
        unit_price=money_str(li.unit_price), amount=money_str(li.amount),
    )  # fmt: skip


def issue_out(i: ValidationIssue) -> IssueOut:
    return IssueOut(
        id=i.id,
        invoice_id=i.invoice_id,
        code=i.code,
        severity=i.severity,
        field=i.field,
        message=i.message,
        details=i.details or {},
    )


def correction_out(c: Correction) -> CorrectionOut:
    return CorrectionOut(
        field=c.field, old_value=c.old_value, new_value=c.new_value, corrected_by=c.corrected_by, created_at=c.created_at
    )


SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def invoice_out(inv: Invoice) -> InvoiceOut:
    return InvoiceOut(
        id=inv.id, document_id=inv.document_id, position=inv.position, source_ref=inv.source_ref,
        page_from=inv.page_from, page_to=inv.page_to,
        invoice_number=inv.invoice_number, invoice_date=inv.invoice_date, supplier_name=inv.supplier_name,
        customer_name=inv.customer_name, subtotal=money_str(inv.subtotal), tax=money_str(inv.tax),
        total=money_str(inv.total), currency=inv.currency, confidence=inv.confidence or {},
        evidence={k: v for k, v in (inv.evidence or {}).items() if v}, extra_fields=inv.extra_fields or {},
        extractor=inv.extractor, status=inv.status, review_reasons=inv.review_reasons or [],
        line_items=[line_item_out(li) for li in inv.line_items],
        issues=[issue_out(i) for i in sorted(inv.issues, key=lambda i: (SEVERITY_ORDER.get(i.severity, 3), i.id))],
        corrections=[correction_out(c) for c in inv.corrections], updated_at=inv.updated_at,
    )  # fmt: skip


def document_out(d: Document) -> DocumentOut:
    return DocumentOut(
        id=d.id, filename=d.filename, file_type=d.file_type, mime_type=d.mime_type, size_bytes=d.size_bytes,
        status=d.status, stage=d.stage, progress=d.progress or 0.0, error_message=d.error_message,
        attempts=d.attempts or 0, page_count=d.page_count, text_method=d.text_method,
        ocr_confidence=d.ocr_confidence, processing_ms=d.processing_ms,
        requested_fields=(d.meta or {}).get("fields") or {"optional": [], "custom": []},
        invoice_count=len(d.invoices), review_count=sum(1 for i in d.invoices if i.status == "needs_review"),
        created_at=d.created_at, updated_at=d.updated_at, completed_at=d.completed_at,
    )  # fmt: skip


def event_out(e: ProcessingEvent) -> EventOut:
    return EventOut(stage=e.stage, status=e.status, message=e.message, duration_ms=e.duration_ms, created_at=e.created_at)
