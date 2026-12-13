"""Anti-hallucination guard.

Every value an LLM returns must be traceable to the source text. Money values must
appear as an amount in the text, dates as a date, IDs as a character sequence and
names as a (fuzzy) substring. Anything that cannot be found is removed (set to None)
and reported, so the system never stores an invented value."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

from .base import ExtractionResult, FieldValue
from .normalize import _DATE_PATTERNS, ISO_CURRENCIES, detect_currency, parse_date

_WS = re.compile(r"\s+")


class SourceIndex:
    """Pre-computed lookups over one source text (built once per invoice)."""

    def __init__(self, text: str, date_order: str = "DMY"):
        from .rules import money_tokens  # local import avoids a cycle

        self.text = text
        self.lower = _WS.sub(" ", text.lower())
        self.alnum = re.sub(r"[^a-z0-9]", "", text.lower())
        self.amounts: set[Decimal] = {abs(d) for d in money_tokens(text)}
        self.dates: set[date] = set()
        for rx, _ in _DATE_PATTERNS:
            for m in rx.finditer(text):
                for order in ("DMY", "MDY"):  # accept either reading; ambiguity is scored elsewhere
                    d, _ = parse_date(m.group(0), order)
                    if d:
                        self.dates.add(d)
        self.lines = [_WS.sub(" ", ln.strip().lower()) for ln in text.splitlines() if ln.strip()]

    def has_amount(self, v: Decimal) -> bool:
        v = abs(v)
        return any(abs(a - v) <= Decimal("0.005") for a in self.amounts)

    def has_date(self, v: date) -> bool:
        return v in self.dates

    def has_id(self, v: str) -> bool:
        norm = re.sub(r"[^a-z0-9]", "", str(v).lower())
        return bool(norm) and norm in self.alnum

    def has_text(self, v: str, threshold: float = 0.85) -> bool:
        needle = _WS.sub(" ", str(v).strip().lower())
        if not needle:
            return False
        if needle in self.lower:
            return True
        best = 0.0
        n = len(needle)
        for ln in self.lines:
            if abs(len(ln) - n) <= n * 0.5:
                best = max(best, SequenceMatcher(None, needle, ln).ratio())
            # sliding window for a name embedded in a longer line
            for start in range(0, max(1, len(ln) - n + 1), max(1, n // 4)):
                best = max(best, SequenceMatcher(None, needle, ln[start : start + n]).ratio())
            if best >= threshold:
                return True
        return False

    def has_currency(self, code: str) -> bool:
        if code not in ISO_CURRENCIES:
            return False
        if re.search(rf"\b{code}\b", self.text.upper()):
            return True
        detected, _ = detect_currency(self.text)
        return detected == code


def _grounded(idx: SourceIndex, kind: str, value) -> bool:
    if value is None:
        return True
    if kind == "money":
        return idx.has_amount(Decimal(value))
    if kind == "date":
        return idx.has_date(value)
    if kind == "id":
        return idx.has_id(value)
    if kind == "currency":
        return idx.has_currency(value)
    return idx.has_text(value)


FIELD_KINDS = {
    "invoice_number": "id",
    "invoice_date": "date",
    "supplier_name": "text",
    "customer_name": "text",
    "subtotal": "money",
    "tax": "money",
    "total": "money",
    "currency": "currency",
}


def ground(result: ExtractionResult, text: str, extra_kinds: dict[str, str] | None = None) -> list[str]:
    """Remove values not supported by `text`. Returns the list of rejected fields."""
    idx = SourceIndex(text)
    rejected: list[str] = []

    def check(name: str, fv: FieldValue, kind: str) -> FieldValue:
        if fv.value is None:
            return fv
        if _grounded(idx, kind, fv.value):
            return fv
        rejected.append(name)
        return FieldValue(None, 0.0, None)

    for name, kind in FIELD_KINDS.items():
        result.fields[name] = check(name, result.fields[name], kind)
    for key, fv in list(result.extra.items()):
        kind = (extra_kinds or {}).get(key, "text")
        kind = {"name": "text"}.get(kind, kind)
        result.extra[key] = check(key, fv, kind)

    kept = []
    for li in result.line_items:
        if li.amount is not None and not idx.has_amount(li.amount):
            rejected.append("line_item.amount")
            li.amount = None
        if li.description and not idx.has_text(li.description, threshold=0.75):
            rejected.append("line_item.description")
            li.description = None
        if li.description or li.amount is not None:
            kept.append(li)
    result.line_items = kept
    if rejected:
        result.notes.append("UNGROUNDED_VALUES_REMOVED:" + ",".join(sorted(set(rejected))))
    return rejected
