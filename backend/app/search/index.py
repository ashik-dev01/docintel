"""Builds search chunks for a processed document.

Two kinds of chunks are indexed:
  * one structured *invoice card* per invoice (number, parties, date, totals, items)
    - this is what usually answers "invoices from Acme over 10,000 in March"
  * overlapping windows of the raw page text - for free-text questions.
"""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Chunk, Document, Invoice
from .embeddings import get_embedder


def invoice_card(inv: Invoice) -> str:
    parts = [
        f"Invoice {inv.invoice_number or ''}",
        f"supplier {inv.supplier_name or ''}",
        f"customer {inv.customer_name or ''}",
        f"date {inv.invoice_date.isoformat() if inv.invoice_date else ''}",
        f"total {inv.total or ''} {inv.currency or ''}",
        f"tax {inv.tax or ''}",
    ]
    items = "; ".join(li.description for li in inv.line_items if li.description)
    if items:
        parts.append(f"items: {items}")
    for meta in (inv.extra_fields or {}).values():
        if meta.get("value"):
            parts.append(f"{meta.get('label')}: {meta.get('value')}")
    return " | ".join(parts)


def _windows(text: str, size: int, overlap: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):  # end on a line break when possible
            nl = text.rfind("\n", start + size // 2, end)
            end = nl if nl > 0 else end
        out.append(text[start:end])
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return out


def index_document(session: Session, doc: Document) -> int:
    s = get_settings()
    session.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    rows: list[Chunk] = []
    for inv in doc.invoices:
        rows.append(Chunk(document_id=doc.id, invoice_id=inv.id, page_no=None, text=invoice_card(inv)))
    for page in doc.pages:
        for w in _windows(page.text, s.chunk_chars, s.chunk_overlap):
            rows.append(Chunk(document_id=doc.id, invoice_id=None, page_no=page.page_no, text=w))
    if rows:
        vectors = get_embedder().embed([r.text for r in rows])
        for r, v in zip(rows, vectors, strict=True):
            r.embedding = v
        session.add_all(rows)
    return len(rows)
