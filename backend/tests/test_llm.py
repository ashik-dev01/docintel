"""LLM extractor: structured output parsing, grounding (anti-hallucination), retries,
fallback and hybrid merge - all against a mocked HTTP transport (no network)."""

import json

import httpx
import pytest

from app.extraction.fields import FieldRequest
from app.extraction.llm import LLMError, extract_llm, merge_hybrid
from app.extraction.rules import extract_rules
from tests.test_extraction import SAMPLE

GOOD = {
    "invoice_number": {"value": "INV-2024-0142", "confidence": 0.98, "evidence": "Invoice No: INV-2024-0142"},
    "invoice_date": {"value": "2024-03-15", "confidence": 0.95, "evidence": "Invoice Date: 15/03/2024"},
    "supplier_name": {"value": "Acme Trading Ltd", "confidence": 0.9, "evidence": "ACME TRADING LTD"},
    "customer_name": {"value": "Beta Garments Limited", "confidence": 0.95, "evidence": "Beta Garments Limited"},
    "subtotal": {"value": "16500.00", "confidence": 0.95, "evidence": "Subtotal 16,500.00"},
    "tax": {"value": "2475.00", "confidence": 0.95, "evidence": "VAT (15%) 2,475.00"},
    "total": {"value": "18975.00", "confidence": 0.97, "evidence": "Grand Total BDT 18,975.00"},
    "currency": {"value": "BDT", "confidence": 0.95, "evidence": "BDT"},
    "line_items": [{"description": "Cotton fabric roll", "quantity": "10", "unit_price": "1250.00", "amount": "12500.00"}],
}


def anthropic_reply(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"content": [{"type": "tool_use", "name": "record_invoice", "input": payload}]})


@pytest.fixture(autouse=True)
def llm_settings(tmp_path, monkeypatch):
    from tests.conftest import configure

    monkeypatch.setattr("time.sleep", lambda *_: None)  # no real back-off waits in tests
    monkeypatch.setenv("DOCINTEL_LLM_API_KEY", "test-key")
    monkeypatch.setenv("DOCINTEL_LLM_PROVIDER", "anthropic")
    configure(tmp_path)


def client_for(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_structured_output_is_parsed_and_sent_with_schema():
    seen = {}

    def handler(req: httpx.Request):
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers["x-api-key"]
        return anthropic_reply(GOOD)

    r = extract_llm(SAMPLE, client=client_for(handler))
    assert seen["key"] == "test-key"
    assert seen["body"]["tool_choice"]["name"] == "record_invoice"
    assert seen["body"]["temperature"] == 0
    assert r.get("invoice_number") == "INV-2024-0142"
    assert str(r.get("total")) == "18975.00"
    assert not any(n.startswith("UNGROUNDED") for n in r.notes)


def test_hallucinated_values_are_removed():
    fake = json.loads(json.dumps(GOOD))
    fake["total"] = {"value": "99999.00", "confidence": 0.9, "evidence": "Total 99,999.00"}  # not in text
    fake["customer_name"] = {"value": "Imaginary Buyer Corp", "confidence": 0.8, "evidence": None}
    r = extract_llm(SAMPLE, client=client_for(lambda req: anthropic_reply(fake)))
    assert r.get("total") is None
    assert r.get("customer_name") is None
    assert any(n.startswith("UNGROUNDED_VALUES_REMOVED") for n in r.notes)


def test_extra_fields_requested_from_llm():
    payload = {**GOOD, "extra_fields": {"po_number": {"value": "PO-7781", "confidence": 0.9, "evidence": "PO Number: PO-7781"}}}
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return anthropic_reply(payload)

    req = FieldRequest(optional=["po_number"])
    r = extract_llm(SAMPLE, req.specs, client=client_for(handler))
    assert "po_number" in json.dumps(seen["body"]["tools"][0]["input_schema"])
    assert r.extra["po_number"].value == "PO-7781"


def test_retries_on_rate_limit_then_succeeds():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": "rate"}) if calls["n"] < 2 else anthropic_reply(GOOD)

    r = extract_llm(SAMPLE, client=client_for(handler))
    assert calls["n"] == 2 and r.get("total") is not None


def test_non_retryable_error_raises():
    with pytest.raises(LLMError):
        extract_llm(SAMPLE, client=client_for(lambda req: httpx.Response(401, json={"error": "bad key"})))


def test_engine_falls_back_to_rules_when_llm_down(monkeypatch):
    from app.config import get_settings
    from app.extraction import engine

    monkeypatch.setenv("DOCINTEL_EXTRACTOR", "llm")
    get_settings.cache_clear()

    def boom(*a, **k):
        raise LLMError("outage")

    monkeypatch.setattr(engine, "extract_llm", boom)
    r = engine.extract_text(SAMPLE)
    assert r.extractor == "rules" and "LLM_FALLBACK" in r.notes
    assert r.get("invoice_number") == "INV-2024-0142"


def test_hybrid_merge_flags_disagreement():
    rules = extract_rules(SAMPLE)
    llm_payload = json.loads(json.dumps(GOOD))
    llm_payload["tax"]["value"] = "2475.00"
    llm = extract_llm(SAMPLE, client=client_for(lambda req: anthropic_reply(llm_payload)))
    llm.fields["subtotal"].value = rules.get("tax")  # simulate a disagreement on one field
    merged = merge_hybrid(rules, llm)
    assert merged.fields["invoice_number"].confidence >= 0.95  # agreement boosts confidence
    assert merged.fields["subtotal"].confidence == 0.5
    assert any(n.startswith("EXTRACTOR_DISAGREEMENT:subtotal") for n in merged.notes)
