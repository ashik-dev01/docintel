"""Invoice endpoints: review queue, manual corrections, approval, cross-verification."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..db import get_db
from ..extraction.normalize import clean_text, money_str, normalize_currency, normalize_invoice_number, parse_date, parse_money
from ..models import Correction, Document, Invoice, InvoiceStatus, LineItem, ValidationIssue
from ..schemas import InvoiceOut, InvoiceUpdate, Page, invoice_out
from ..search.index import index_document
from ..validation.reconcile import cross_check
from ..validation.service import refresh_document_status, revalidate
from .deps import not_found, require_api_key

router = APIRouter(prefix="/invoices", tags=["invoices"], dependencies=[Depends(require_api_key)])

MONEY = {"subtotal", "tax", "total"}
TEXT = {"invoice_number", "supplier_name", "customer_name"}


def _get(db: Session, inv_id: str) -> Invoice:
    inv = db.get(Invoice, inv_id)
    if inv is None:
        raise not_found("Invoice")
    return inv


def _fmt(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return money_str(v)
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _coerce(field: str, raw: str | None):
    """Validate a reviewer-entered value. Empty string / null clears the field."""
    if raw is None or str(raw).strip() == "":
        return None
    if field in MONEY:
        v = parse_money(raw)
        if v is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"'{raw}' is not a valid amount for {field}")
        return v
    if field == "invoice_date":
        v, _ = parse_date(raw, "DMY")
        if v is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"'{raw}' is not a valid date (use YYYY-MM-DD)")
        return v
    if field == "currency":
        v = normalize_currency(raw)
        if v is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"'{raw}' is not a known ISO currency code")
        return v
    return clean_text(raw)


# ---------------------------------------------------------------------------
# Listing / review queue
# ---------------------------------------------------------------------------
@router.get("", response_model=Page, summary="List invoices (use status=needs_review for the review queue)")
def list_invoices(
    status_: str | None = Query(default=None, alias="status"),
    issue_code: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> Page:
    stmt = select(Invoice).join(Document)
    if status_:
        stmt = stmt.where(Invoice.status == status_)
    if issue_code:
        stmt = stmt.where(Invoice.id.in_(select(ValidationIssue.invoice_id).where(ValidationIssue.code == issue_code)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    stmt = stmt.options(selectinload(Invoice.line_items), selectinload(Invoice.issues), selectinload(Invoice.corrections))
    items = db.scalars(stmt.order_by(Invoice.created_at.desc()).limit(limit).offset(offset)).all()
    return Page(
        items=[{**invoice_out(i).model_dump(), "filename": i.document.filename} for i in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{inv_id}", response_model=InvoiceOut)
def get_invoice(inv_id: str, db: Session = Depends(get_db)) -> InvoiceOut:
    return invoice_out(_get(db, inv_id))


# ---------------------------------------------------------------------------
# Manual corrections
# ---------------------------------------------------------------------------
@router.patch("/{inv_id}", response_model=InvoiceOut, summary="Correct extracted values (audited, re-validated)")
def correct_invoice(inv_id: str, body: InvoiceUpdate, db: Session = Depends(get_db)) -> InvoiceOut:
    inv = _get(db, inv_id)
    who = body.corrected_by
    changed = False
    confidence = dict(inv.confidence or {})
    evidence = dict(inv.evidence or {})

    for field in body.model_fields_set - {"line_items", "extra_fields", "corrected_by"}:
        new = _coerce(field, getattr(body, field))
        old = getattr(inv, field)
        if _fmt(new) == _fmt(old):
            continue
        setattr(inv, field, new)
        if field == "invoice_number":
            inv.invoice_number_norm = normalize_invoice_number(new)
        confidence[field] = 1.0
        evidence[field] = f"manual correction by {who}"
        db.add(Correction(invoice_id=inv.id, field=field, old_value=_fmt(old), new_value=_fmt(new), corrected_by=who))
        changed = True

    if body.line_items is not None:
        old_desc = f"{len(inv.line_items)} item(s)"
        inv.line_items.clear()
        db.flush()
        for i, li in enumerate(body.line_items):
            inv.line_items.append(
                LineItem(
                    position=i, description=clean_text(li.description), quantity=_coerce("subtotal", li.quantity),
                    unit_price=_coerce("subtotal", li.unit_price), amount=_coerce("subtotal", li.amount),
                )
            )  # fmt: skip
        db.add(
            Correction(
                invoice_id=inv.id,
                field="line_items",
                old_value=old_desc,
                new_value=f"{len(body.line_items)} item(s)",
                corrected_by=who,
            )
        )
        changed = True

    if body.extra_fields:
        extra = {k: dict(v) for k, v in (inv.extra_fields or {}).items()}
        for key, value in body.extra_fields.items():
            if key not in extra:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Field '{key}' was not requested for this document")
            value = clean_text(value)
            if value == extra[key].get("value"):
                continue
            db.add(Correction(invoice_id=inv.id, field=key, old_value=extra[key].get("value"), new_value=value, corrected_by=who))
            extra[key].update(value=value, confidence=1.0, evidence=f"manual correction by {who}")
            changed = True
        inv.extra_fields = extra

    if changed:
        inv.confidence, inv.evidence = confidence, evidence
        inv.extraction_notes = []  # reviewer has checked the values
        if inv.status != InvoiceStatus.APPROVED.value:
            inv.status = InvoiceStatus.CORRECTED.value
        db.flush()
        db.refresh(inv)
        revalidate(db, inv)
        refresh_document_status(db, inv.document)
        index_document(db, inv.document)
        db.commit()
        db.refresh(inv)
    return invoice_out(inv)


@router.post("/{inv_id}/approve", response_model=InvoiceOut, summary="Reviewer sign-off")
def approve_invoice(inv_id: str, force: bool = False, approved_by: str = "reviewer", db: Session = Depends(get_db)) -> InvoiceOut:
    inv = _get(db, inv_id)
    errors = [i for i in inv.issues if i.severity == "error"]
    if errors and not force:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Invoice still has {len(errors)} error(s): {', '.join(sorted({e.code for e in errors}))}. Fix them or pass force=true.",
        )
    db.add(Correction(invoice_id=inv.id, field="status", old_value=inv.status, new_value="approved", corrected_by=approved_by))
    inv.status = InvoiceStatus.APPROVED.value
    db.flush()
    refresh_document_status(db, inv.document)
    db.commit()
    db.refresh(inv)
    return invoice_out(inv)


@router.get("/{inv_id}/matches", summary="Cross-verification against other documents (PDF<->PDF, PDF<->Excel)")
def invoice_matches(inv_id: str, db: Session = Depends(get_db)) -> dict:
    inv = _get(db, inv_id)
    _, report = cross_check(db, inv)
    return {"invoice_id": inv.id, "invoice_number": inv.invoice_number, "matches": report}
