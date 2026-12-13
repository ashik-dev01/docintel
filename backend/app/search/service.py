"""Search: structured filters + keyword search + semantic (vector) search + hybrid.

* keyword  - exact/partial matches on invoice fields and full-text over page text
             (PostgreSQL: GIN full-text index; SQLite: LIKE)
* semantic - cosine similarity between the query embedding and chunk embeddings
             (PostgreSQL + pgvector: HNSW index; otherwise NumPy in-process)
* hybrid   - Reciprocal Rank Fusion of both lists (robust, no score calibration needed)
Every mode honours the same structured filters (supplier, date range, amount range...)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal

import numpy as np
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Chunk, Document, DocumentPage, Invoice
from .embeddings import get_embedder


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class SearchFilters:
    supplier: str | None = None
    customer: str | None = None
    invoice_number: str | None = None
    status: str | None = None
    currency: str | None = None
    file_type: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None

    @property
    def active(self) -> bool:
        return any(v is not None and v != "" for v in asdict(self).values())


@dataclass
class SearchHit:
    document_id: str
    filename: str
    invoice_id: str | None
    invoice_number: str | None
    supplier_name: str | None
    customer_name: str | None
    invoice_date: str | None
    total: str | None
    currency: str | None
    status: str | None
    page_no: int | None
    snippet: str
    score: float
    match: str  # field | text | semantic | hybrid


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _invoice_conditions(f: SearchFilters) -> list:
    c = []
    if f.supplier:
        c.append(Invoice.supplier_name.ilike(f"%{f.supplier}%"))
    if f.customer:
        c.append(Invoice.customer_name.ilike(f"%{f.customer}%"))
    if f.invoice_number:
        c.append(Invoice.invoice_number.ilike(f"%{f.invoice_number}%"))
    if f.status:
        c.append(Invoice.status == f.status)
    if f.currency:
        c.append(Invoice.currency == f.currency.upper())
    if f.file_type:
        c.append(Document.file_type == f.file_type)
    if f.date_from:
        c.append(Invoice.invoice_date >= f.date_from)
    if f.date_to:
        c.append(Invoice.invoice_date <= f.date_to)
    if f.min_total is not None:
        c.append(Invoice.total >= f.min_total)
    if f.max_total is not None:
        c.append(Invoice.total <= f.max_total)
    return c


def _snippet(text_: str, q: str, width: int = 180) -> str:
    if not text_:
        return ""
    m = re.search(re.escape(q), text_, re.I) if q else None
    if not m:
        return re.sub(r"\s+", " ", text_[:width]).strip()
    start = max(0, m.start() - width // 2)
    return ("..." if start else "") + re.sub(r"\s+", " ", text_[start : start + width]).strip() + "..."


def _hit(doc: Document, inv: Invoice | None, page_no, snippet, score, match) -> SearchHit:
    return SearchHit(
        document_id=doc.id, filename=doc.filename, invoice_id=inv.id if inv else None,
        invoice_number=inv.invoice_number if inv else None, supplier_name=inv.supplier_name if inv else None,
        customer_name=inv.customer_name if inv else None,
        invoice_date=inv.invoice_date.isoformat() if inv and inv.invoice_date else None,
        total=f"{inv.total:.2f}" if inv and inv.total is not None else None,
        currency=inv.currency if inv else None, status=inv.status if inv else doc.status,
        page_no=page_no, snippet=snippet, score=round(float(score), 4), match=match,
    )  # fmt: skip


def _invoice_for_page(invoices: list[Invoice], page_no: int | None) -> Invoice | None:
    if len(invoices) == 1:
        return invoices[0]
    if page_no is None:
        return None
    for inv in invoices:
        if inv.page_from and inv.page_to and inv.page_from <= page_no <= inv.page_to:
            return inv
    return None


def _allowed_invoices(session: Session, f: SearchFilters) -> set[str] | None:
    if not f.active:
        return None
    stmt = select(Invoice.id).join(Document).where(and_(*_invoice_conditions(f)))
    return set(session.scalars(stmt))


# ---------------------------------------------------------------------------
# Keyword search
# ---------------------------------------------------------------------------
def keyword_search(session: Session, q: str, f: SearchFilters, limit: int = 20) -> list[SearchHit]:
    hits: list[SearchHit] = []
    seen: set[tuple] = set()
    conds = _invoice_conditions(f)

    # 1) structured field matches (or pure filtering when q is empty)
    stmt = select(Invoice, Document).join(Document)
    if conds:
        stmt = stmt.where(and_(*conds))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                Invoice.invoice_number.ilike(like), Invoice.supplier_name.ilike(like),
                Invoice.customer_name.ilike(like), Document.filename.ilike(like),
            )
        )  # fmt: skip
    stmt = stmt.order_by(Invoice.invoice_date.desc().nullslast(), Invoice.created_at.desc()).limit(limit)
    for inv, doc in session.execute(stmt):
        key = (doc.id, inv.id)
        seen.add(key)
        snippet = f"{inv.invoice_number or '-'} | {inv.supplier_name or '-'} -> {inv.customer_name or '-'}"
        hits.append(_hit(doc, inv, inv.page_from, snippet, 1.0, "field"))
    if not q or len(hits) >= limit:
        return hits

    # 2) full-text matches inside page text
    allowed = _allowed_invoices(session, f)
    if session.bind.dialect.name == "postgresql":
        cond = text("to_tsvector('simple', coalesce(document_pages.text,'')) @@ plainto_tsquery('simple', :q)").bindparams(q=q)
        pstmt = select(DocumentPage).where(or_(cond, DocumentPage.text.ilike(f"%{q}%")))
    else:
        pstmt = select(DocumentPage).where(DocumentPage.text.ilike(f"%{q}%"))
    for page in session.scalars(pstmt.limit(limit * 5)):
        doc = page.document
        inv = _invoice_for_page(doc.invoices, page.page_no)
        if allowed is not None and (inv is None or inv.id not in allowed):
            continue
        key = (doc.id, inv.id if inv else f"p{page.page_no}")
        if key in seen:
            continue
        seen.add(key)
        hits.append(_hit(doc, inv, page.page_no, _snippet(page.text, q), 0.8, "text"))
        if len(hits) >= limit:
            break
    return hits


# ---------------------------------------------------------------------------
# Semantic search
# ---------------------------------------------------------------------------
def semantic_search(session: Session, q: str, f: SearchFilters, limit: int = 20) -> list[SearchHit]:
    if not q.strip():
        return []
    s = get_settings()
    qvec = get_embedder().embed([q])[0]
    allowed = _allowed_invoices(session, f)

    candidates: list[tuple[Chunk, float]] = []
    if session.bind.dialect.name == "postgresql" and s.pgvector:
        rows = session.execute(
            text(
                "SELECT id, 1 - (embedding <=> CAST(:v AS vector)) AS score FROM chunks ORDER BY embedding <=> CAST(:v AS vector) LIMIT :k"
            ),
            {"v": "[" + ",".join(f"{x:.6f}" for x in qvec) + "]", "k": limit * 10},
        ).all()
        by_id = {c.id: c for c in session.scalars(select(Chunk).where(Chunk.id.in_([r[0] for r in rows])))}
        candidates = [(by_id[r[0]], float(r[1])) for r in rows if r[0] in by_id]
    else:
        chunks = session.scalars(select(Chunk).order_by(Chunk.id.desc()).limit(50_000)).all()
        chunks = [c for c in chunks if c.embedding]
        if chunks:
            mat = np.asarray([c.embedding for c in chunks], dtype=np.float32)
            scores = mat @ np.asarray(qvec, dtype=np.float32)
            top = np.argsort(-scores)[: limit * 10]
            candidates = [(chunks[i], float(scores[i])) for i in top]

    hits: list[SearchHit] = []
    seen: set[tuple] = set()
    for chunk, score in candidates:
        doc = session.get(Document, chunk.document_id)
        if doc is None:
            continue
        inv = session.get(Invoice, chunk.invoice_id) if chunk.invoice_id else _invoice_for_page(doc.invoices, chunk.page_no)
        if allowed is not None and (inv is None or inv.id not in allowed):
            continue
        key = (doc.id, inv.id if inv else f"p{chunk.page_no}")
        if key in seen:
            continue
        seen.add(key)
        hits.append(
            _hit(doc, inv, chunk.page_no or (inv.page_from if inv else None), _snippet(chunk.text, ""), score, "semantic")
        )
        if len(hits) >= limit:
            break
    return hits


# ---------------------------------------------------------------------------
# Hybrid (Reciprocal Rank Fusion)
# ---------------------------------------------------------------------------
def hybrid_search(session: Session, q: str, f: SearchFilters, limit: int = 20, k: int = 60) -> list[SearchHit]:
    lists = [keyword_search(session, q, f, limit * 2), semantic_search(session, q, f, limit * 2)]
    fused: dict[tuple, tuple[float, SearchHit]] = {}
    for hits in lists:
        for rank, h in enumerate(hits):
            key = (h.document_id, h.invoice_id or f"p{h.page_no}")
            prev = fused.get(key)
            score = (prev[0] if prev else 0.0) + 1.0 / (k + rank + 1)
            best = prev[1] if prev and prev[1].match in ("field", "text") else h
            fused[key] = (score, best)
    ranked = sorted(fused.values(), key=lambda t: -t[0])[:limit]
    out = []
    for score, h in ranked:
        h.score = round(score, 4)
        h.match = "hybrid" if h.match == "semantic" else h.match
        out.append(h)
    return out


def search(session: Session, q: str, mode: str, f: SearchFilters, limit: int = 20) -> list[SearchHit]:
    q = (q or "").strip()
    if mode == "keyword" or not q:
        return keyword_search(session, q, f, limit)
    if mode == "semantic":
        return semantic_search(session, q, f, limit)
    return hybrid_search(session, q, f, limit)


def count_chunks(session: Session) -> int:
    return session.scalar(select(func.count(Chunk.id))) or 0
