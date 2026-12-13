"""Runs all validation for an invoice and persists the outcome.

Used after extraction, after each manual correction and when a new document arrives
that matches an existing invoice (so both sides of a duplicate get flagged)."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import Document, DocumentStatus, Invoice, InvoiceStatus, ValidationIssue
from .reconcile import cross_check
from .rules import validate_invoice


def revalidate(session: Session, inv: Invoice, cascade: bool = True) -> list[ValidationIssue]:
    doc = inv.document
    issues = validate_invoice(inv, ocr_confidence=doc.ocr_confidence)
    cross_issues, matches = cross_check(session, inv)
    issues += cross_issues

    session.execute(delete(ValidationIssue).where(ValidationIssue.invoice_id == inv.id))
    rows = [
        ValidationIssue(
            document_id=doc.id,
            invoice_id=inv.id,
            code=i.code,
            severity=i.severity,
            field=i.field,
            message=i.message,
            details=i.details,
        )  # fmt: skip
        for i in issues
    ]
    session.add_all(rows)

    blocking = sorted({i.code for i in issues if i.blocking})
    inv.review_reasons = blocking
    if inv.status != InvoiceStatus.APPROVED.value:
        if blocking:
            inv.status = InvoiceStatus.NEEDS_REVIEW.value
        elif inv.status == InvoiceStatus.NEEDS_REVIEW.value or not inv.status:
            inv.status = InvoiceStatus.CORRECTED.value if inv.corrections else InvoiceStatus.OK.value
    session.flush()

    if cascade:  # let the matching invoices know about this one
        for m in matches:
            other = session.get(Invoice, m["invoice_id"])
            if other is not None:
                revalidate(session, other, cascade=False)
                refresh_document_status(session, other.document)
    return rows


def refresh_document_status(session: Session, doc: Document) -> None:
    if doc.status in (DocumentStatus.QUEUED.value, DocumentStatus.PROCESSING.value, DocumentStatus.FAILED.value):
        return
    statuses = session.scalars(select(Invoice.status).where(Invoice.document_id == doc.id)).all()
    doc_issue_errors = any(i.invoice_id is None and i.severity == "error" for i in doc.issues)
    needs = doc_issue_errors or not statuses or any(s == InvoiceStatus.NEEDS_REVIEW.value for s in statuses)
    doc.status = DocumentStatus.NEEDS_REVIEW.value if needs else DocumentStatus.COMPLETED.value
