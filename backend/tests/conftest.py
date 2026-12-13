"""Shared pytest fixtures.

Every API test gets a fresh SQLite database and file store in a temp directory and an
in-process (inline) job queue, so the suite needs no Redis / PostgreSQL / network."""

from __future__ import annotations

import io
import os
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DOCINTEL_ENVIRONMENT", "test")
os.environ.setdefault("DOCINTEL_QUEUE_BACKEND", "inline")
os.environ.setdefault("DOCINTEL_OCR_WORKERS", "1")
os.environ.setdefault("DOCINTEL_EXTRACTOR", "rules")

from eval.generate_dataset import (  # noqa: E402  (after sys.path / env setup)
    Inv,
    Item,
    degrade,
    images_to_pdf,
    random_invoice,
    rasterise,
    render_pdf,
)


def configure(tmp: Path, **env: str) -> None:
    """Point settings + engine at an isolated database / storage directory."""
    # TEST_DATABASE_URL=postgresql+psycopg://... runs the same suite against PostgreSQL
    os.environ["DOCINTEL_DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp / 'test.db'}"
    os.environ["DOCINTEL_STORAGE_DIR"] = str(tmp / "files")
    for k, v in env.items():
        os.environ[k] = v
    from app.config import get_settings
    from app.db import reset_engine
    from app.search.embeddings import get_embedder

    get_settings.cache_clear()
    get_embedder.cache_clear()
    reset_engine()
    if os.environ.get("TEST_DATABASE_URL"):
        from app import models  # noqa: F401
        from app.db import Base, get_engine

        Base.metadata.drop_all(get_engine())  # clean slate per test


@pytest.fixture(autouse=True)
def _fresh_settings():
    """Settings are cached; drop the cache after every test so env changes never leak."""
    yield
    from app.config import get_settings

    get_settings.cache_clear()


@pytest.fixture
def client(tmp_path, monkeypatch):
    for key in ("DOCINTEL_API_KEY", "DOCINTEL_EXTRACTOR"):
        monkeypatch.delenv(key, raising=False)
    configure(tmp_path)
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def wait():
    from app.queue import wait_inline

    return lambda: wait_inline(timeout=300)


# ---------------------------------------------------------------------------
# Sample documents
# ---------------------------------------------------------------------------
@pytest.fixture
def rng():
    return random.Random(1234)


@pytest.fixture
def invoice(rng) -> Inv:
    inv = random_invoice(rng, (3, 4))
    inv.date_style = "iso"
    return inv


@pytest.fixture
def invoice_pdf(invoice) -> bytes:
    return render_pdf([invoice], "classic")


@pytest.fixture
def scanned_pdf(invoice, rng) -> bytes:
    pages = [degrade(p, rng, "good") for p in rasterise(render_pdf([invoice], "modern"), dpi=200)]
    return images_to_pdf(pages)


@pytest.fixture
def invoice_png(invoice, rng) -> bytes:
    from PIL import Image

    page = degrade(rasterise(render_pdf([invoice], "classic"), dpi=200)[0], rng, "fair")
    buf = io.BytesIO()
    Image.fromarray(page).save(buf, format="PNG")
    return buf.getvalue()


def make_xlsx(invs: list[Inv]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Register"
    ws.append(["AP register"])
    ws.append(["Invoice No", "Invoice Date", "Supplier", "Customer", "Subtotal", "VAT", "Total", "Currency"])
    for i in invs:
        ws.append([i.number, i.issued, i.supplier, i.customer, float(i.subtotal), float(i.tax or 0), float(i.total), i.currency])
    items = wb.create_sheet("Items")
    items.append(["Invoice No", "Description", "Qty", "Unit Price", "Amount"])
    for i in invs:
        for li in i.items:
            items.append([i.number, li.description, float(li.quantity), float(li.unit_price), float(li.amount)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


__all__ = ["Inv", "Item", "configure", "make_xlsx", "render_pdf", "random_invoice"]
