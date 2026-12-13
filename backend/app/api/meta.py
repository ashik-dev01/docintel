"""Field catalog, extraction profiles, dashboard statistics and health checks."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..extraction.fields import OPTIONAL_FIELDS, catalog
from ..models import Document, ExtractionProfile, Invoice, ValidationIssue
from ..queue import queue_health
from ..schemas import ProfileIn, ProfileOut
from .deps import not_found, require_api_key

router = APIRouter(tags=["meta"], dependencies=[Depends(require_api_key)])
health_router = APIRouter(tags=["meta"])


# ---------------------------------------------------------------------------
# Field catalog + extraction profiles
# ---------------------------------------------------------------------------
@router.get("/fields", summary="Fields that can be extracted (core + optional)")
def list_fields() -> dict:
    return {"fields": catalog(), "custom_fields_supported": True}


def _profile_out(p: ExtractionProfile) -> ProfileOut:
    return ProfileOut(id=p.id, name=p.name, description=p.description, optional_fields=p.optional_fields or [],
                      custom_fields=p.custom_fields or [], created_at=p.created_at)  # fmt: skip


@router.get("/profiles", response_model=list[ProfileOut])
def list_profiles(db: Session = Depends(get_db)) -> list[ProfileOut]:
    return [_profile_out(p) for p in db.scalars(select(ExtractionProfile).order_by(ExtractionProfile.name))]


@router.post("/profiles", response_model=ProfileOut, status_code=status.HTTP_201_CREATED)
def create_profile(body: ProfileIn, db: Session = Depends(get_db)) -> ProfileOut:
    unknown = [f for f in body.optional_fields if f not in OPTIONAL_FIELDS]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown field(s): {', '.join(unknown)}")
    p = ExtractionProfile(name=body.name.strip(), description=body.description,
                          optional_fields=list(dict.fromkeys(body.optional_fields)), custom_fields=body.custom_fields)  # fmt: skip
    db.add(p)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A profile with this name already exists") from exc
    return _profile_out(p)


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_profile(profile_id: str, db: Session = Depends(get_db)) -> Response:
    p = db.get(ExtractionProfile, profile_id)
    if p is None:
        raise not_found("Profile")
    db.delete(p)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Dashboard statistics
# ---------------------------------------------------------------------------
@router.get("/stats", summary="Counts for the dashboard")
def stats(db: Session = Depends(get_db)) -> dict:
    by_status = dict(db.execute(select(Document.status, func.count()).group_by(Document.status)).all())
    inv_status = dict(db.execute(select(Invoice.status, func.count()).group_by(Invoice.status)).all())
    top_issues = db.execute(
        select(ValidationIssue.code, func.count()).where(ValidationIssue.severity != "info")
        .group_by(ValidationIssue.code).order_by(func.count().desc()).limit(8)
    ).all()  # fmt: skip
    avg_ms = db.scalar(select(func.avg(Document.processing_ms)).where(Document.status.in_(["completed", "needs_review"])))
    return {
        "documents": {"total": sum(by_status.values()), **by_status},
        "invoices": {"total": sum(inv_status.values()), **inv_status},
        "pages": db.scalar(select(func.sum(Document.page_count))) or 0,
        "avg_processing_ms": int(avg_ms) if avg_ms else None,
        "top_issues": [{"code": c, "count": n} for c, n in top_issues],
        "extractor": get_settings().extractor,
    }


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------
@health_router.get("/health", summary="Liveness / readiness")
def health(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # pragma: no cover
        db_ok = False
    s = get_settings()
    return {
        "status": "ok" if db_ok else "degraded",
        "database": db_ok,
        "queue": queue_health(),
        "extractor": s.extractor,
        "llm_configured": bool(s.llm_api_key),
        "embedding_provider": s.embedding_provider,
    }
