"""Business validation rules for one invoice.

Severity semantics
  error   -> data is wrong or incomplete; invoice goes to the manual-review queue
  warning -> data is suspicious; invoice goes to the manual-review queue
  info    -> noted for the reviewer, does not block straight-through processing

The same rules run after extraction AND after every manual correction, so a
reviewer immediately sees whether the fix made the invoice consistent."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, timedelta
from decimal import Decimal

from ..config import get_settings
from ..extraction.base import MONEY_FIELDS, REQUIRED_FIELDS
from ..models import Invoice

RECOMMENDED_FIELDS = ("customer_name", "subtotal", "tax", "currency")
NOTE_RULES = {
    "UNGROUNDED_VALUES_REMOVED": ("warning", "AI returned values not found in the document; they were discarded"),
    "EXTRACTOR_DISAGREEMENT": ("warning", "Rule-based and AI extraction disagree on some fields"),
    "AMBIGUOUS_DATE_FORMAT": ("info", "Date could be day-first or month-first; interpreted with the configured locale"),
    "TEXT_TRUNCATED_FOR_LLM": ("info", "Very long invoice text was truncated before AI extraction"),
    "LLM_FALLBACK": ("info", "AI extractor unavailable; rule-based extraction used"),
    "NO_TEXT": ("error", "No readable text found"),
}


@dataclass
class Issue:
    code: str
    severity: str
    message: str
    field: str | None = None
    details: dict = dc_field(default_factory=dict)

    @property
    def blocking(self) -> bool:
        return self.severity in ("error", "warning")


def tolerance(amount: Decimal | None) -> Decimal:
    s = get_settings()
    base = Decimal(str(s.amount_tolerance))
    if amount is None:
        return base
    return max(base, abs(amount) * Decimal(str(s.amount_tolerance_pct)))


def _d(v) -> Decimal | None:
    return None if v is None else Decimal(v)


def _extra_value(inv: Invoice, key: str):
    v = (inv.extra_fields or {}).get(key) or {}
    return v.get("value")


def validate_invoice(inv: Invoice, ocr_confidence: float | None = None, today: date | None = None) -> list[Issue]:
    s = get_settings()
    today = today or date.today()
    issues: list[Issue] = []
    add = issues.append

    # ---- 1. completeness -------------------------------------------------------------
    for f in REQUIRED_FIELDS:
        if getattr(inv, f) in (None, ""):
            add(Issue("MISSING_FIELD", "error", f"Required field '{f}' was not found", f))
    for f in RECOMMENDED_FIELDS:
        if getattr(inv, f) in (None, ""):
            add(Issue("MISSING_OPTIONAL_FIELD", "info", f"Field '{f}' was not found in the document", f))
    for key, meta in (inv.extra_fields or {}).items():
        if meta.get("value") in (None, ""):
            add(Issue("REQUESTED_FIELD_MISSING", "info", f"Requested field '{meta.get('label', key)}' not found", key))

    subtotal, tax, total = _d(inv.subtotal), _d(inv.tax), _d(inv.total)
    discount = _d(_extra_value(inv, "discount")) if _extra_value(inv, "discount") is not None else None
    shipping = _d(_extra_value(inv, "shipping")) if _extra_value(inv, "shipping") is not None else None

    # ---- 2. numeric sanity ----------------------------------------------------------
    for f in MONEY_FIELDS:
        v = _d(getattr(inv, f))
        if v is not None and v < 0:
            add(Issue("NEGATIVE_AMOUNT", "warning", f"{f} is negative ({v}) - credit note?", f, {"value": str(v)}))
    if total is not None and total == 0:
        add(Issue("ZERO_TOTAL", "warning", "Total amount is zero", "total"))
    if subtotal is not None and tax is not None and subtotal > 0 and tax > subtotal:
        add(Issue("INVALID_TAX", "error", f"Tax ({tax}) is larger than subtotal ({subtotal})", "tax"))
    if subtotal and tax is not None and subtotal > 0 and tax >= 0:
        rate = tax / subtotal * 100
        if rate > 30:
            add(Issue("UNUSUAL_TAX_RATE", "warning", f"Tax rate {rate:.1f}% is unusually high", "tax", {"rate_pct": float(rate)}))

    # ---- 3. arithmetic consistency ----------------------------------------------------
    if subtotal is not None and tax is not None and total is not None:
        expected = subtotal + tax - (discount or 0) + (shipping or 0)
        diff = total - expected
        if abs(diff) > tolerance(total):
            parts = "subtotal + tax" + (" - discount" if discount else "") + (" + shipping" if shipping else "")
            add(
                Issue(
                    "TOTAL_MISMATCH", "error",
                    f"{parts} = {expected:.2f} but total is {total:.2f} (difference {diff:.2f})", "total",
                    {"expected": str(expected), "actual": str(total), "difference": str(diff)},
                )
            )  # fmt: skip
    elif subtotal is not None and total is not None and tax is None:
        if abs(total - subtotal) > tolerance(total):
            add(
                Issue("TAX_MISSING", "warning", f"Total ({total}) differs from subtotal ({subtotal}) but no tax was found", "tax")
            )

    items = list(inv.line_items)
    if items:
        if all(li.amount is not None for li in items):
            line_sum = sum((Decimal(li.amount) for li in items), Decimal(0))
            target, target_name = (subtotal, "subtotal") if subtotal is not None else (None, None)
            if target is None and total is not None and not tax:
                target, target_name = total, "total"
            if target is not None and abs(line_sum - target) > tolerance(target):
                add(
                    Issue(
                        "LINE_ITEMS_MISMATCH", "error",
                        f"Line items add up to {line_sum:.2f} but {target_name} is {target:.2f}", target_name,
                        {"line_sum": str(line_sum), target_name: str(target)},
                    )
                )  # fmt: skip
        else:
            add(Issue("LINE_ITEM_INCOMPLETE", "warning", "Some line items have no amount", "line_items"))
        for li in items:
            if li.quantity is not None and li.unit_price is not None and li.amount is not None:
                exp = Decimal(li.quantity) * Decimal(li.unit_price)
                if abs(exp - Decimal(li.amount)) > tolerance(Decimal(li.amount)):
                    add(
                        Issue(
                            "LINE_ITEM_MATH", "warning",
                            f"Line {li.position + 1}: {li.quantity} x {li.unit_price} = {exp:.2f}, not {Decimal(li.amount):.2f}",
                            "line_items", {"position": li.position},
                        )
                    )  # fmt: skip

    # ---- 4. dates -------------------------------------------------------------------
    if inv.invoice_date:
        if inv.invoice_date > today + timedelta(days=1):
            add(Issue("FUTURE_DATE", "warning", f"Invoice date {inv.invoice_date} is in the future", "invoice_date"))
        if inv.invoice_date < today - timedelta(days=365 * 10):
            add(Issue("OLD_DATE", "warning", f"Invoice date {inv.invoice_date} is more than 10 years old", "invoice_date"))
        due = _extra_value(inv, "due_date")
        if due and str(due) < inv.invoice_date.isoformat():
            add(Issue("DUE_BEFORE_ISSUE", "warning", f"Due date {due} is before invoice date", "due_date"))

    # ---- 5. extraction quality ----------------------------------------------------------
    if inv.status not in ("corrected", "approved"):
        low = [
            f for f, c in (inv.confidence or {}).items()
            if getattr(inv, f, None) not in (None, "") and c is not None and c < s.min_field_confidence
        ]  # fmt: skip
        if low:
            add(Issue("LOW_CONFIDENCE", "warning", "Low extraction confidence: " + ", ".join(low), None, {"fields": low}))
        if ocr_confidence is not None and ocr_confidence < s.low_ocr_confidence:
            add(Issue("LOW_OCR_QUALITY", "warning", f"Poor scan quality (OCR confidence {ocr_confidence:.0f}/100)", None))
        for note in inv.extraction_notes or []:
            code = note.split(":", 1)[0]
            if code in NOTE_RULES:
                sev, msg = NOTE_RULES[code]
                detail = note.split(":", 1)[1] if ":" in note else ""
                add(Issue(code, sev, msg + (f" ({detail})" if detail else ""), None))
    return issues
