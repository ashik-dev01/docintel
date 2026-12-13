"""REST API end-to-end tests: upload -> background job -> results -> corrections ->
search -> export, plus security limits and failure handling."""

import io
import json
from decimal import Decimal

import pytest

from eval.generate_dataset import Inv, q2, random_invoice, render_pdf
from tests.conftest import configure, make_xlsx

API = "/api/v1"


def upload(client, *files, **form):
    r = client.post(f"{API}/documents", files=[("files", f) for f in files], data=form)
    assert r.status_code == 202, r.text
    return r.json()


def results(client, doc_id):
    return client.get(f"{API}/documents/{doc_id}/results").json()


# ---------------------------------------------------------------------------
# Upload, background processing, status, results
# ---------------------------------------------------------------------------
def test_upload_many_files_and_get_results(client, wait, invoice, invoice_pdf, scanned_pdf, rng):
    xlsx = make_xlsx([random_invoice(rng, (1, 2)) for _ in range(2)])
    body = upload(client, ("a.pdf", invoice_pdf), ("b.pdf", scanned_pdf), ("c.xlsx", xlsx))
    assert len(body["accepted"]) == 3 and body["rejected"] == []
    wait()

    ids = [a["document_id"] for a in body["accepted"]]
    st = client.get(f"{API}/documents/{ids[0]}/status").json()
    assert st["status"] in ("completed", "needs_review") and st["progress"] == 100

    digital = results(client, ids[0])
    inv = digital["invoices"][0]
    assert inv["invoice_number"] == invoice.number
    assert inv["total"] == f"{invoice.total:.2f}"
    assert digital["document"]["text_method"] == "digital"
    assert len(inv["line_items"]) == len(invoice.items)

    scan = results(client, ids[1])
    assert scan["document"]["text_method"] == "ocr" and scan["document"]["ocr_confidence"] > 60
    assert scan["invoices"][0]["invoice_number"] == invoice.number

    sheet = results(client, ids[2])
    assert sheet["document"]["text_method"] == "spreadsheet" and len(sheet["invoices"]) == 2

    hist = client.get(f"{API}/documents/{ids[0]}/history").json()
    assert [e["stage"] for e in hist if e["status"] == "completed"] == [
        "text_extraction",
        "extraction",
        "validation",
        "indexing",
        "pipeline",
    ]
    pages = client.get(f"{API}/documents/{ids[0]}/pages").json()
    assert pages[0]["method"] == "text" and invoice.number in pages[0]["text"]
    assert client.get(f"{API}/documents/{ids[0]}/preview/1").headers["content-type"] == "image/png"
    assert client.get(f"{API}/documents/{ids[0]}/file").content == invoice_pdf

    listing = client.get(f"{API}/documents?limit=10").json()
    assert listing["total"] == 3


def test_same_file_is_deduplicated_unless_forced(client, wait, invoice_pdf):
    first = upload(client, ("a.pdf", invoice_pdf))["accepted"][0]
    wait()
    again = upload(client, ("copy.pdf", invoice_pdf))["accepted"][0]
    assert again["deduplicated"] and again["document_id"] == first["document_id"]
    forced = upload(client, ("copy.pdf", invoice_pdf), force="true")["accepted"][0]
    assert not forced["deduplicated"]
    wait()


# ---------------------------------------------------------------------------
# Field picker / extraction profiles
# ---------------------------------------------------------------------------
def test_field_catalog_and_profiles(client, wait, rng):
    fields = client.get(f"{API}/fields").json()["fields"]
    assert sum(f["core"] for f in fields) == 8 and any(f["key"] == "po_number" for f in fields)

    prof = client.post(
        f"{API}/profiles",
        json={"name": "LC docs", "optional_fields": ["po_number", "due_date"], "custom_fields": ["Container No"]},
    )
    assert prof.status_code == 201
    assert client.post(f"{API}/profiles", json={"name": "LC docs"}).status_code == 409
    assert client.post(f"{API}/profiles", json={"name": "x", "optional_fields": ["nope"]}).status_code == 422

    inv = random_invoice(rng, (2, 3))
    inv.po_number = "PO-4242"
    doc = upload(client, ("a.pdf", render_pdf([inv], "classic")), profile_id=prof.json()["id"])["accepted"][0]
    wait()
    extra = results(client, doc["document_id"])["invoices"][0]["extra_fields"]
    assert extra["po_number"]["value"] == "PO-4242"
    assert extra["due_date"]["value"] == inv.due.isoformat()
    assert extra["custom:container_no"]["value"] is None  # not printed -> null


def test_unknown_optional_field_rejected(client, invoice_pdf):
    r = client.post(f"{API}/documents", files=[("files", ("a.pdf", invoice_pdf))], data={"fields": "bogus"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Validation, manual correction, approval
# ---------------------------------------------------------------------------
def test_correction_revalidates_and_is_audited(client, wait, rng):
    inv = random_invoice(rng, (2, 3))
    inv.total = q2(inv.total + Decimal("100"))  # printed total is wrong
    doc = upload(client, ("bad.pdf", render_pdf([inv], "classic")))["accepted"][0]
    wait()
    res = results(client, doc["document_id"])
    invoice = res["invoices"][0]
    assert res["document"]["status"] == "needs_review"
    assert "TOTAL_MISMATCH" in invoice["review_reasons"]

    # approving with errors needs an explicit override
    assert client.post(f"{API}/invoices/{invoice['id']}/approve").status_code == 409

    fixed = f"{inv.total - Decimal('100'):.2f}"
    r = client.patch(f"{API}/invoices/{invoice['id']}", json={"total": fixed, "corrected_by": "alice"})
    assert r.status_code == 200
    out = r.json()
    assert out["total"] == fixed and out["status"] == "corrected" and out["review_reasons"] == []
    assert out["corrections"][0]["field"] == "total" and out["corrections"][0]["corrected_by"] == "alice"
    assert out["confidence"]["total"] == 1.0
    assert client.get(f"{API}/documents/{doc['document_id']}").json()["status"] == "completed"

    approved = client.post(f"{API}/invoices/{invoice['id']}/approve").json()
    assert approved["status"] == "approved"


def test_correction_input_validation(client, wait, invoice_pdf):
    doc = upload(client, ("a.pdf", invoice_pdf))["accepted"][0]
    wait()
    inv_id = results(client, doc["document_id"])["invoices"][0]["id"]
    assert client.patch(f"{API}/invoices/{inv_id}", json={"total": "abc"}).status_code == 422
    assert client.patch(f"{API}/invoices/{inv_id}", json={"invoice_date": "31/02/2024"}).status_code == 422
    assert client.patch(f"{API}/invoices/{inv_id}", json={"currency": "XYZ"}).status_code == 422
    r = client.patch(
        f"{API}/invoices/{inv_id}",
        json={"line_items": [{"description": "Only line", "quantity": "1", "unit_price": "5", "amount": "5"}]},
    )
    assert r.status_code == 200 and len(r.json()["line_items"]) == 1
    assert "LINE_ITEMS_MISMATCH" in r.json()["review_reasons"]


def test_review_queue_filters(client, wait, rng):
    bad = random_invoice(rng, (2, 3))
    bad.total = q2(bad.total + 50)
    upload(client, ("bad.pdf", render_pdf([bad], "modern")), ("good.pdf", render_pdf([random_invoice(rng, (2, 3))], "modern")))
    wait()
    q = client.get(f"{API}/invoices?status=needs_review").json()
    assert q["total"] == 1 and q["items"][0]["invoice_number"] == bad.number
    assert client.get(f"{API}/invoices?issue_code=TOTAL_MISMATCH").json()["total"] == 1
    stats = client.get(f"{API}/stats").json()
    assert stats["invoices"]["needs_review"] == 1 and stats["documents"]["total"] == 2


# ---------------------------------------------------------------------------
# Cross-document verification
# ---------------------------------------------------------------------------
def test_pdf_vs_excel_cross_verification(client, wait, rng):
    a, b = random_invoice(rng, (2, 3)), random_invoice(rng, (2, 3))
    upload(client, ("a.pdf", render_pdf([a], "classic")), ("b.pdf", render_pdf([b], "receipt")))
    wait()
    b_wrong = Inv(**{**b.__dict__, "items": b.items})
    b_wrong.total = q2(b.total + 90)
    upload(client, ("register.xlsx", make_xlsx([a, b_wrong])))
    wait()
    by_no = {
        i["invoice_number"]: i
        for i in client.get(f"{API}/invoices?limit=50").json()["items"]
        if i["filename"] == "a.pdf" or i["filename"] == "b.pdf"
    }
    ok_codes = {i["code"] for i in by_no[a.number]["issues"]}
    bad_codes = {i["code"] for i in by_no[b.number]["issues"]}
    assert "CROSS_VERIFIED" in ok_codes and "CROSS_SOURCE_MISMATCH" not in ok_codes
    assert "CROSS_SOURCE_MISMATCH" in bad_codes
    m = client.get(f"{API}/invoices/{by_no[b.number]['id']}/matches").json()["matches"]
    assert m[0]["relation"] == "cross_source" and m[0]["differences"][0]["field"] == "total"


def test_duplicate_invoice_detected_across_pdfs(client, wait, invoice, scanned_pdf, invoice_pdf):
    upload(client, ("original.pdf", invoice_pdf))
    wait()
    upload(client, ("scan-copy.pdf", scanned_pdf))
    wait()
    items = client.get(f"{API}/invoices?issue_code=DUPLICATE_INVOICE").json()["items"]
    assert {i["filename"] for i in items} == {"original.pdf", "scan-copy.pdf"}  # both sides flagged


# ---------------------------------------------------------------------------
# Search + export
# ---------------------------------------------------------------------------
def test_keyword_semantic_hybrid_search(client, wait, rng):
    invs = [random_invoice(rng, (2, 4)) for _ in range(4)]
    upload(client, *[(f"{i}.pdf", render_pdf([inv], "classic")) for i, inv in enumerate(invs)])
    wait()
    target = invs[2]
    hits = client.get(f"{API}/search", params={"q": target.number, "mode": "keyword"}).json()["results"]
    assert hits[0]["invoice_number"] == target.number and hits[0]["match"] == "field"

    word = target.items[0].description.split()[0]
    sem = client.get(f"{API}/search", params={"q": word.lower(), "mode": "semantic"}).json()["results"]
    assert any(h["invoice_number"] == target.number for h in sem[:4])

    hyb = client.get(f"{API}/search", params={"q": target.supplier, "mode": "hybrid"}).json()["results"]
    assert any(h["invoice_number"] == target.number for h in hyb)

    filt = client.get(f"{API}/search", params={"q": "", "min_total": str(target.total), "max_total": str(target.total)}).json()[
        "results"
    ]
    assert [h["invoice_number"] for h in filt] == [target.number]


@pytest.mark.parametrize("fmt,ctype", [("csv", "text/csv"), ("json", "application/json"), ("xlsx", "spreadsheetml")])
def test_export(client, wait, invoice_pdf, invoice, fmt, ctype):
    upload(client, ("a.pdf", invoice_pdf), fields="po_number")
    wait()
    r = client.get(f"{API}/export", params={"format": fmt})
    assert r.status_code == 200 and ctype in r.headers["content-type"]
    if fmt == "json":
        assert json.loads(r.content)[0]["invoice_number"] == invoice.number
    if fmt == "csv":
        assert invoice.number in r.content.decode("utf-8-sig")
    if fmt == "xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(r.content))
        assert wb.sheetnames == ["Invoices", "Line items"]
        assert "PO Number" in [c.value for c in wb["Invoices"][1]]


# ---------------------------------------------------------------------------
# Failures, reprocessing, security
# ---------------------------------------------------------------------------
def test_corrupted_and_unsupported_files(client, wait, invoice_pdf):
    body = upload(
        client,
        ("broken.pdf", invoice_pdf[: len(invoice_pdf) // 3]),
        ("random.pdf", b"\x00\x01\x02 not a pdf"),
        ("malware.exe", b"MZ\x90\x00"),
        ("empty.csv", b""),
    )
    assert {r["filename"] for r in body["rejected"]} == {"random.pdf", "malware.exe", "empty.csv"}
    doc_id = body["accepted"][0]["document_id"]
    wait()
    doc = client.get(f"{API}/documents/{doc_id}").json()
    assert doc["status"] == "failed" and "Cannot open PDF" in doc["error_message"]
    events = client.get(f"{API}/documents/{doc_id}/history").json()
    assert events[-1]["status"] == "failed"


def test_reprocess_failed_jobs(client, wait, invoice_pdf, monkeypatch):
    from app.pipeline import orchestrator

    real = orchestrator.extract_pdf
    monkeypatch.setattr(orchestrator, "extract_pdf", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("worker crashed")))
    doc_id = upload(client, ("a.pdf", invoice_pdf))["accepted"][0]["document_id"]
    wait()
    assert client.get(f"{API}/documents/{doc_id}").json()["status"] == "failed"

    monkeypatch.setattr(orchestrator, "extract_pdf", real)  # "infrastructure recovered"
    r = client.post(f"{API}/documents/reprocess-failed").json()
    assert r["count"] == 1
    wait()
    doc = client.get(f"{API}/documents/{doc_id}").json()
    assert doc["status"] in ("completed", "needs_review") and doc["attempts"] == 2
    assert client.post(f"{API}/documents/{doc_id}/reprocess").status_code == 202
    wait()


def test_api_key_and_size_limits(tmp_path, monkeypatch, invoice_pdf):
    monkeypatch.setenv("DOCINTEL_API_KEY", "s3cret")
    monkeypatch.setenv("DOCINTEL_MAX_UPLOAD_MB", "0")
    configure(tmp_path)
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        assert c.get(f"{API}/documents").status_code == 401
        assert c.get(f"{API}/documents", headers={"X-API-Key": "wrong"}).status_code == 401
        assert c.get(f"{API}/health").status_code == 200  # health stays public
        r = c.post(f"{API}/documents", files=[("files", ("a.pdf", invoice_pdf))], headers={"X-API-Key": "s3cret"})
        assert r.json()["rejected"][0]["error"].startswith("File exceeds")


def test_path_traversal_filename_is_sanitised(client, wait, invoice_pdf):
    doc = upload(client, ("../../etc/passwd.pdf", invoice_pdf))["accepted"][0]
    assert doc["filename"] == "passwd.pdf"
    wait()


def test_security_headers_and_404(client):
    r = client.get(f"{API}/documents/does-not-exist")
    assert r.status_code == 404
    assert r.headers["x-content-type-options"] == "nosniff" and "x-request-id" in r.headers
