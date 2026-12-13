"""Search endpoint: keyword / semantic / hybrid with structured filters."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..search.service import SearchFilters, search
from .deps import require_api_key

router = APIRouter(tags=["search"], dependencies=[Depends(require_api_key)])


@router.get("/search", summary="Search processed documents")
def search_documents(
    q: str = Query(default="", max_length=500, description="Free text, e.g. 'laptops from Nordic' or an invoice number"),
    mode: str = Query(default="hybrid", pattern="^(keyword|semantic|hybrid)$"),
    supplier: str | None = None,
    customer: str | None = None,
    invoice_number: str | None = None,
    status: str | None = None,
    currency: str | None = Query(default=None, max_length=3),
    file_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = None,
    max_total: Decimal | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    filters = SearchFilters(
        supplier, customer, invoice_number, status, currency, file_type, date_from, date_to, min_total, max_total
    )
    hits = search(db, q, mode, filters, limit)
    return {"query": q, "mode": mode, "count": len(hits), "results": [asdict(h) for h in hits]}
