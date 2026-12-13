"""FastAPI application factory.

Run locally:  uvicorn app.main:app --reload
Interactive API docs: http://localhost:8000/docs"""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .api import documents, invoices, meta, search
from .config import get_settings
from .db import init_db

API_PREFIX = "/api/v1"
log = logging.getLogger("docintel")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_db()
    yield


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title=s.app_name,
        version="1.0.0",
        description="Upload invoices (PDF, scans, images, Excel, CSV), extract structured data with OCR + AI, "
        "validate it, cross-verify across documents and search everything.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-API-Key", "X-Request-ID"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        """Request id for log correlation, timing header and security headers."""
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        start = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        response.headers["X-Response-Time-ms"] = f"{(time.perf_counter() - start) * 1000:.1f}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(API_PREFIX):
            log.info("%s %s %s %s", rid, request.method, request.url.path, response.status_code)
        return response

    for r in (documents.router, documents.export_router, invoices.router, search.router, meta.router, meta.health_router):
        app.include_router(r, prefix=API_PREFIX)
    return app


app = create_app()
