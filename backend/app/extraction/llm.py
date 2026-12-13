"""LLM extractor (Anthropic Claude or OpenAI) with structured output.

* Anthropic: forced tool call whose `input_schema` is the output schema, so the
  response is always schema-shaped JSON.
* OpenAI: JSON mode + the schema in the prompt.
Retries with exponential backoff on 429 / 5xx / timeouts. Every result is passed
through `grounding.ground()` before it is returned."""

from __future__ import annotations

import json
import logging
import time
from decimal import Decimal

import httpx

from ..config import Settings, get_settings
from .base import ExtractionResult, FieldValue, LineItemData
from .fields import FieldSpec
from .grounding import ground
from .normalize import clean_text, normalize_currency, parse_date, parse_money
from .prompts import CORE_KINDS, PROMPT_VERSION, SYSTEM_PROMPT, output_schema, user_prompt

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Input preparation
# ---------------------------------------------------------------------------
def truncate(text: str, limit: int) -> tuple[str, bool]:
    """Keep the head (parties, number, date) and the tail (totals) of long documents."""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.6)
    tail = limit - head
    return text[:head] + "\n...[content truncated]...\n" + text[-tail:], True


# ---------------------------------------------------------------------------
# Provider calls
# ---------------------------------------------------------------------------
def _call_anthropic(client: httpx.Client, s: Settings, prompt: str, schema: dict) -> dict:
    resp = client.post(
        (s.llm_base_url or "https://api.anthropic.com") + "/v1/messages",
        headers={"x-api-key": s.llm_api_key or "", "anthropic-version": "2023-06-01"},
        json={
            "model": s.llm_model,
            "max_tokens": 4096,
            "temperature": 0,
            "system": SYSTEM_PROMPT,
            "tools": [{"name": "record_invoice", "description": "Record extracted invoice data", "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": "record_invoice"},
            "messages": [{"role": "user", "content": prompt}],
        },
    )
    resp.raise_for_status()
    for block in resp.json().get("content", []):
        if block.get("type") == "tool_use":
            return block["input"]
    raise LLMError("Anthropic response contained no tool_use block")


def _call_openai(client: httpx.Client, s: Settings, prompt: str, schema: dict) -> dict:
    resp = client.post(
        (s.llm_base_url or "https://api.openai.com") + "/v1/chat/completions",
        headers={"Authorization": f"Bearer {s.llm_api_key or ''}"},
        json={
            "model": s.llm_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT + "\nReply with JSON matching this schema:\n" + json.dumps(schema)},
                {"role": "user", "content": prompt},
            ],
        },
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        raise LLMError(f"OpenAI returned invalid JSON: {exc}") from exc


def call_llm(prompt: str, schema: dict, settings: Settings | None = None, client: httpx.Client | None = None) -> dict:
    s = settings or get_settings()
    if not s.llm_api_key:
        raise LLMError("DOCINTEL_LLM_API_KEY is not set")
    own = client is None
    client = client or httpx.Client(timeout=s.llm_timeout_seconds)
    fn = _call_anthropic if s.llm_provider == "anthropic" else _call_openai
    try:
        last: Exception | None = None
        for attempt in range(s.llm_max_retries + 1):
            try:
                return fn(client, s, prompt, schema)
            except httpx.HTTPStatusError as exc:
                last = exc
                if exc.response.status_code not in (408, 409, 429, 500, 502, 503, 504, 529):
                    raise LLMError(f"LLM HTTP {exc.response.status_code}: {exc.response.text[:200]}") from exc
            except (httpx.TimeoutException, httpx.TransportError, LLMError, KeyError) as exc:
                last = exc
            time.sleep(min(2**attempt, 8))
        raise LLMError(f"LLM call failed after retries: {last}")
    finally:
        if own:
            client.close()


# ---------------------------------------------------------------------------
# Response -> ExtractionResult
# ---------------------------------------------------------------------------
def _to_field(obj, kind: str) -> FieldValue:
    if not isinstance(obj, dict):
        return FieldValue()
    raw = obj.get("value")
    try:
        conf = max(0.0, min(1.0, float(obj.get("confidence") or 0)))
    except (TypeError, ValueError):
        conf = 0.0
    evidence = obj.get("evidence")
    if raw in (None, "", "null", "N/A", "n/a"):
        return FieldValue()
    if kind == "money":
        val = parse_money(raw)
    elif kind == "date":
        val = parse_date(raw, "DMY")[0]
    else:
        val = clean_text(raw)
    return FieldValue(val, conf, evidence) if val is not None else FieldValue()


def parse_response(data: dict, extra: list[FieldSpec]) -> ExtractionResult:
    res = ExtractionResult(extractor="llm")
    for key, kind in CORE_KINDS.items():
        fv = _to_field(data.get(key), kind)
        if key == "currency" and fv.present:
            fv.value = normalize_currency(fv.value)
        res.fields[key] = fv
    for item in data.get("line_items") or []:
        if not isinstance(item, dict):
            continue
        li = LineItemData(
            clean_text(item.get("description")),
            parse_money(item.get("quantity")),
            parse_money(item.get("unit_price")),
            parse_money(item.get("amount")),
        )
        if li.description or li.amount is not None:
            res.line_items.append(li)
    extras = data.get("extra_fields") or {}
    for spec in extra:
        res.extra[spec.key] = _to_field(extras.get(spec.key), spec.kind)
    res.raw = {"prompt_version": PROMPT_VERSION, "response": data}
    return res


def extract_llm(text: str, extra: list[FieldSpec] | None = None, client: httpx.Client | None = None) -> ExtractionResult:
    s = get_settings()
    extra = extra or []
    doc_text, truncated = truncate(text, s.llm_max_input_chars)
    data = call_llm(user_prompt(doc_text, extra), output_schema(extra), s, client)
    res = parse_response(data, extra)
    if truncated:
        res.notes.append("TEXT_TRUNCATED_FOR_LLM")
    ground(res, text, {spec.key: spec.kind for spec in extra})
    return res


def _same(a, b) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        try:
            return abs(Decimal(a) - Decimal(b)) <= Decimal("0.01")
        except Exception:
            return False
    return str(a).strip().lower() == str(b).strip().lower()


def merge_hybrid(rules: ExtractionResult, llm: ExtractionResult) -> ExtractionResult:
    """Field-level cross-check of two independent extractors.

    agree -> high confidence; only one found it -> keep, normal confidence;
    disagree -> keep the (grounded) LLM value, low confidence, flag for review."""
    out = ExtractionResult(extractor="hybrid", notes=[*rules.notes, *llm.notes])
    disagreements: list[str] = []
    for key in rules.fields:
        r, m = rules.fields[key], llm.fields[key]
        if r.present and m.present:
            if _same(r.value, m.value):
                out.fields[key] = FieldValue(m.value, max(r.confidence, m.confidence, 0.95), m.evidence or r.evidence)
            else:
                disagreements.append(key)
                out.fields[key] = FieldValue(m.value, 0.5, m.evidence)
        else:
            out.fields[key] = m if m.present else r
    for key in set(rules.extra) | set(llm.extra):
        r, m = rules.extra.get(key, FieldValue()), llm.extra.get(key, FieldValue())
        out.extra[key] = m if m.present else r
    out.line_items = llm.line_items if len(llm.line_items) >= len(rules.line_items) else rules.line_items
    if disagreements:
        out.notes.append("EXTRACTOR_DISAGREEMENT:" + ",".join(disagreements))
    out.raw = {"llm": llm.raw, "rules": rules.to_json()}
    return out
