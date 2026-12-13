"""Prompt and output schema for the LLM extractor (also listed in docs/AI_PROMPTS.md)."""

from __future__ import annotations

from .fields import FieldSpec

PROMPT_VERSION = "invoice-extract-v3"

SYSTEM_PROMPT = """You are a meticulous accounts-payable data-entry specialist.
You extract invoice data from text produced by PDF parsing or OCR.

Rules - follow all of them:
1. Use ONLY information that is literally present in the document text. Never guess,
   never calculate a missing value, never fill a field from general knowledge.
2. If a field is absent, unreadable or you are unsure, return null for its value and
   a low confidence. A null is always better than a wrong value.
3. For every non-null value give `evidence`: the shortest verbatim snippet (max 120
   characters) copied from the text that contains the value.
4. Amounts: return plain decimal strings without currency symbols or thousands
   separators ("1234.50"). Keep the sign; credit notes may be negative.
5. Dates: return ISO format YYYY-MM-DD. If the day/month order is ambiguous
   (e.g. 04/05/2024) use the document's locale clues; if there are none, lower confidence.
6. supplier_name is the party that ISSUES the invoice (seller); customer_name is the
   party billed (Bill To / Customer). Do not swap them.
7. total is the final amount payable including tax; subtotal is before tax.
8. currency: ISO-4217 code (USD, EUR, BDT...). A bare "$" without other clues is USD
   with confidence <= 0.6.
9. confidence is a number between 0 and 1 reflecting how certain you are.
10. OCR text may contain broken characters (O/0, l/1, S/5). Correct obvious OCR digit
    confusions only when the surrounding text makes the correct value unambiguous.
"""


def _field_schema(kind: str) -> dict:
    value_type = {"money": ["string", "null"], "date": ["string", "null"]}.get(kind, ["string", "null"])
    return {
        "type": "object",
        "properties": {
            "value": {"type": value_type},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "evidence": {"type": ["string", "null"]},
        },
        "required": ["value", "confidence", "evidence"],
    }


CORE_KINDS = {
    "invoice_number": "id",
    "invoice_date": "date",
    "supplier_name": "name",
    "customer_name": "name",
    "subtotal": "money",
    "tax": "money",
    "total": "money",
    "currency": "text",
}


def output_schema(extra: list[FieldSpec]) -> dict:
    props: dict = {k: _field_schema(kind) for k, kind in CORE_KINDS.items()}
    props["line_items"] = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "description": {"type": ["string", "null"]},
                "quantity": {"type": ["string", "null"]},
                "unit_price": {"type": ["string", "null"]},
                "amount": {"type": ["string", "null"]},
            },
            "required": ["description", "quantity", "unit_price", "amount"],
        },
    }
    if extra:
        props["extra_fields"] = {
            "type": "object",
            "properties": {spec.key: _field_schema(spec.kind) for spec in extra},
            "required": [spec.key for spec in extra],
        }
    return {"type": "object", "properties": props, "required": list(props.keys())}


def user_prompt(text: str, extra: list[FieldSpec]) -> str:
    extra_txt = ""
    if extra:
        lines = "\n".join(f'- "{s.key}": {s.label} ({s.kind}){" - " + s.description if s.description else ""}' for s in extra)
        extra_txt = (
            "\nAlso extract these additional fields into `extra_fields` (same value/confidence/"
            f"evidence structure, null when absent):\n{lines}\n"
        )
    return f"Extract the invoice fields and line items from the document below.{extra_txt}\n<document>\n{text}\n</document>"
