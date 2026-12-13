"""Deterministic, label-driven invoice parser.

Runs without any external service, so the system works offline, is free per page,
and gives the LLM extractor a second opinion in hybrid mode. It only returns values
it can point to in the text (`evidence`); anything it cannot find stays None."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from ..config import get_settings
from .base import ExtractionResult, FieldValue, LineItemData
from .fields import FieldRequest, FieldSpec
from .normalize import clean_text, detect_currency, parse_date, parse_money

SEG_SPLIT = re.compile(r"\s{3,}|\t+|\s*\|\s*")

# A money-looking token: optional sign / currency, digits with optional thousands
# separators and decimals. Must not be glued to letters (INV-2024) or be a percent.
MONEY_TOKEN = re.compile(
    r"(?<![\w/.\-])"
    r"(\(?-?(?:[$€£৳₹]\s?)?(?:\d{1,3}(?:[,.]\d{3})+|\d+)(?:[.,]\d{1,2})?\)?)"
    r"(?![\w%/]|[.,]\d|-\d)"
)

# Words that start another field - used to cut a value that OCR merged with a neighbour.
STOP_LABELS = re.compile(
    r"\s(?:bill(?:ed)?\s*to|ship(?:ped)?\s*to|sold\s*to|invoice\s*(?:no|number|#|date)|date\b|"
    r"customer\b|client\b|supplier\b|vendor\b|from\s*:|phone|tel\b|e-?mail|vat\b|tax\s*id|"
    r"po\s*(?:no|#)|due\s*date|page\s+\d)",
    re.I,
)

# A cell that is itself "Some Label: ..." - never the value of a neighbouring label.
LABEL_CELL = re.compile(r"^[A-Za-z][A-Za-z .#/()]{1,30}:")

COMPANY_HINT = re.compile(
    r"\b(ltd|limited|llc|l\.l\.c|inc|corp(?:oration)?|gmbh|plc|pvt|co\.|company|enterprises?|"
    r"trading|traders|solutions|industries|group|international|services|technologies|"
    r"associates|partners|s\.a\.|b\.v\.|ag)\b",
    re.I,
)
NOT_A_NAME = re.compile(
    r"^(tax\s+)?invoice\b|^receipt\b|^bill\b|^page\b|^date\b|^original|^copy\b|^duplicate|"
    r"@|https?://|www\.|^tel|^phone|^fax|^e-?mail|^vat|^tin\b|^bin\b|^gst|^trn\b|^\+?\d[\d\s\-()]{6,}$|"
    r"^(bill|ship|sold|invoice)\s*to\b|^to\s*:|^customer\b|^client\b|^attn",
    re.I,
)


@dataclass
class _View:
    lines: list[str]
    segs: list[list[str]]

    @classmethod
    def of(cls, text: str) -> _View:
        lines = [ln.rstrip() for ln in text.splitlines()]
        lines = [ln for ln in lines if ln.strip()]
        segs = [[s.strip() for s in SEG_SPLIT.split(ln) if s.strip()] for ln in lines]
        return cls(lines, segs)


def money_tokens(s: str) -> list[Decimal]:
    out = []
    for m in MONEY_TOKEN.finditer(s):
        d = parse_money(m.group(1))
        if d is not None:
            out.append(d)
    return out


def _first_id(s: str) -> str | None:
    for tok in re.split(r"[\s,;]+", s.strip()):
        tok = tok.strip(":#.()[]")
        if 2 <= len(tok) <= 40 and re.search(r"\d", tok) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-/_.]*", tok):
            return tok
    return None


def _cut(s: str) -> str:
    m = STOP_LABELS.search(" " + s)
    if m and m.start() > 1:
        s = (" " + s)[: m.start()].strip()
    return s


def _convert(raw: str, kind: str):
    raw = raw.strip(" :#-\t")
    if not raw:
        return None
    if kind == "id":
        return _first_id(raw)
    if kind == "date":
        d, _ = parse_date(raw, get_settings().date_order)
        return d
    if kind == "money":
        toks = money_tokens(raw)
        return toks[-1] if toks else None
    value = clean_text(_cut(raw))
    if value and re.search(r"[A-Za-z0-9]", value):
        return value
    return None


def find_labeled(
    view: _View,
    labels: tuple[str, ...] | list[str],
    kind: str,
    exclude: tuple[str, ...] = (),
    reverse: bool = False,
    start: int = 0,
    priority: bool = True,
) -> FieldValue:
    """Find `<label> [:] <value>` on the same line, or the value right below the label.

    With `priority=True` labels are tried in the given order (e.g. "Grand Total"
    before a bare "Total"), otherwise the first matching line wins."""
    if priority and len(labels) > 1:
        for lab in labels:
            fv = find_labeled(view, (lab,), kind, exclude, reverse, start, priority=False)
            if fv.present:
                return fv
        return FieldValue()
    label_rx = re.compile(r"(?<![A-Za-z])(?:" + "|".join(labels) + r")(?![A-Za-z])\s*[:#.\-]?\s*(.*)$", re.I)
    excl = re.compile("|".join(exclude), re.I) if exclude else None
    order = range(len(view.lines) - 1, start - 1, -1) if reverse else range(start, len(view.lines))
    for i in order:
        for j, seg in enumerate(view.segs[i]):
            m = label_rx.search(seg)
            if not m:
                continue
            if excl and excl.search(seg[: m.start(1)] if m.group(1) else seg):
                continue
            rest = m.group(1)
            following = view.segs[i][j + 1 :]
            # value in the same cell, else the following cell(s) of the same line
            candidates = [rest] if rest else []
            # "Balance Due (USD)   1,200.00": the label carries a qualifier, value is in the next cell
            if following and (not rest or _convert(rest, kind) is None):
                if kind == "money":
                    candidates.append(" ".join(following))
                elif not LABEL_CELL.match(following[0]):
                    candidates.append(following[0])
            for cand in candidates:
                val = _convert(cand, kind)
                if val is not None:
                    return FieldValue(val, 0.9, view.lines[i].strip())
            if rest and _convert(rest, kind) is not None:
                continue
            # value on the next line, same column if the layout allows it
            if i + 1 < len(view.lines):
                nxt = view.segs[i + 1]
                cell = nxt[j] if j < len(nxt) and len(nxt) == len(view.segs[i]) else (nxt[0] if nxt else "")
                if LABEL_CELL.match(cell) or (kind == "money" and re.search(r"[a-z]", cell)):
                    continue
                val = _convert(cell, kind)
                if val is not None and not (kind in ("text", "name") and NOT_A_NAME.search(cell)):
                    return FieldValue(val, 0.8, f"{view.lines[i].strip()} / {view.lines[i + 1].strip()}")
    return FieldValue()


# --------------------------------------------------------------------------- core fields

INVOICE_NO_LABELS = (
    r"invoice\s*(?:no|number|num|nr|#|id)\.?",
    r"inv\.?\s*(?:no|number|#)\.?",
    r"bill\s*(?:no|number|#)\.?",
    r"receipt\s*(?:no|number|#)\.?",
    r"invoice\s*:",
    r"document\s*(?:no|number)\.?",
)
DATE_LABELS_STRONG = (
    r"invoice\s*date",
    r"date\s*of\s*(?:issue|invoice)",
    r"issue\s*date",
    r"issued\s*on",
    r"billing\s*date",
    r"bill\s*date",
)
DATE_LABELS_WEAK = (r"date",)
DATE_EXCLUDE = (r"due", r"delivery", r"ship", r"order\s*date", r"payment", r"print", r"supply", r"expiry", r"period")
SUPPLIER_LABELS = (
    r"supplier(?:\s*name)?",
    r"vendor(?:\s*name)?",
    r"seller",
    r"sold\s*by",
    r"issued\s*by",
    r"bill\s*from",
    r"^\s*from",
)
CUSTOMER_LABELS = (
    r"bill(?:ed)?\s*to",
    r"invoice\s*to",
    r"sold\s*to",
    r"customer(?:\s*name)?",
    r"client(?:\s*name)?",
    r"buyer",
    r"^\s*to",
)
TOTAL_LABELS = (
    r"grand\s*total",
    r"total\s*amount\s*(?:due|payable)?",
    r"amount\s*due",
    r"total\s*due",
    r"balance\s*due",
    r"invoice\s*total",
    r"total\s*payable",
    r"net\s*payable",
    r"amount\s*payable",
    r"total\s*\(?incl[^)]*\)?",
    r"total",
)
TOTAL_EXCLUDE = (
    r"sub\s*-?\s*total",
    r"total\s*(?:tax|vat|gst|qty|quantity|items?|units|discount|excl|before|net\b|hours)",
    r"tax\s*total",
)
SUBTOTAL_LABELS = (
    r"sub\s*-?\s*total",
    r"net\s*(?:amount|total)",
    r"total\s*before\s*tax",
    r"taxable\s*(?:amount|value)",
    r"total\s*\(?excl[^)]*\)?",
    r"amount\s*before\s*tax",
    r"total\s*net",
)
TAX_LABELS = (r"total\s*(?:tax|vat|gst)", r"(?:sales\s*)?tax(?:\s*amount)?", r"vat(?:\s*amount)?", r"gst", r"hst", r"[cis]gst")
TAX_EXCLUDE = (
    r"tax\s*(?:id|invoice|no|number|reg)",
    r"vat\s*(?:no|number|reg|id|#)",
    r"gstin",
    r"before\s*tax",
    r"excl",
    r"incl",
    r"\btin\b",
    r"taxable",
)


def _supplier_fallback(view: _View, stop_at: int) -> FieldValue:
    """Seller name is usually the most prominent company-like line at the top."""
    top = range(min(stop_at, 12, len(view.lines)))
    candidates: list[tuple[int, str]] = []
    for i in top:
        if len(money_tokens(view.lines[i])) >= 2:  # table rows / totals are never the seller
            continue
        for seg in view.segs[i]:
            seg_c = _cut(seg)
            if not seg_c or NOT_A_NAME.search(seg_c) or len(seg_c) < 3 or len(seg_c) > 80:
                continue
            if re.search(r"\d{3,}", seg_c) and not COMPANY_HINT.search(seg_c):
                continue  # addresses, numbers
            if re.search(r":\s*\S", seg_c):  # "Label: value" lines are not names
                continue
            candidates.append((i, seg_c))
    for i, seg in candidates:
        if COMPANY_HINT.search(seg):
            return FieldValue(clean_text(seg), 0.75, view.lines[i].strip())
    if candidates:
        i, seg = candidates[0]
        return FieldValue(clean_text(seg), 0.5, view.lines[i].strip())
    return FieldValue()


def _customer_line_index(view: _View) -> int:
    rx = re.compile(r"(?<![A-Za-z])(bill(?:ed)?\s*to|invoice\s*to|sold\s*to|customer|client|buyer)\b", re.I)
    for i, ln in enumerate(view.lines):
        if rx.search(ln):
            return i
    return len(view.lines)


def _tax_amount(view: _View) -> FieldValue:
    """Tax may be split across several lines (CGST + SGST). Sum them if so."""
    label_rx = re.compile(r"(?<![A-Za-z])(?:" + "|".join(TAX_LABELS) + r")(?![A-Za-z])", re.I)
    excl = re.compile("|".join(TAX_EXCLUDE), re.I)
    hits: list[tuple[int, Decimal]] = []
    for i in range(len(view.lines)):
        for seg_i, seg in enumerate(view.segs[i]):
            if not label_rx.search(seg) or excl.search(seg):
                continue
            # amount is the last money token after the label (same cell or following cells)
            tail = " ".join([seg[label_rx.search(seg).end() :]] + view.segs[i][seg_i + 1 :])
            toks = money_tokens(tail)
            if toks:
                hits.append((i, toks[-1]))
                break
    if not hits:
        return FieldValue()
    if re.search(r"total\s*(tax|vat|gst)", view.lines[hits[-1][0]], re.I):
        i, v = hits[-1]
        return FieldValue(v, 0.9, view.lines[i].strip())
    if len(hits) > 1 and all(re.search(r"[cis]gst", view.lines[i], re.I) for i, _ in hits):
        total = sum((v for _, v in hits), Decimal(0))
        return FieldValue(total, 0.75, " + ".join(view.lines[i].strip() for i, _ in hits))
    i, v = hits[-1]
    return FieldValue(v, 0.88, view.lines[i].strip())


# --------------------------------------------------------------------------- line items

ITEM_HEADER = re.compile(r"(description|item|product|service|particulars|details|article)", re.I)
QTY_HEADER = re.compile(r"\b(qty|quantity|units?|hrs|hours|pcs|nos)\b", re.I)
AMT_HEADER = re.compile(r"\b(amount|total|price|rate|value|line\s*total)\b", re.I)
END_OF_ITEMS = re.compile(
    r"^\s*(sub\s*-?\s*total|total|grand\s*total|net\s*(?:amount|total)|tax|vat|gst|amount\s*due|balance|discount|shipping|notes?|terms|thank)",
    re.I,
)


def extract_line_items(view: _View) -> list[LineItemData]:
    start = None
    for i, ln in enumerate(view.lines):
        if ITEM_HEADER.search(ln) and QTY_HEADER.search(ln) and AMT_HEADER.search(ln):
            start = i + 1
            break
    if start is None:
        return []
    items: list[LineItemData] = []
    for ln in view.lines[start:]:
        if END_OF_ITEMS.search(ln):
            break
        segs = [s for s in SEG_SPLIT.split(ln.strip()) if s]
        # numeric cells counted from the right
        nums: list[Decimal] = []
        while segs and len(nums) < 4:
            toks = money_tokens(segs[-1])
            if len(toks) == 1 and re.fullmatch(r"[\s$€£৳₹()\-\d.,A-Z]*", segs[-1]) and not re.search(r"[a-z]", segs[-1]):
                nums.insert(0, toks[0])
                segs.pop()
            else:
                break
        desc = " ".join(segs).strip()
        if not nums:
            # single-space separated row (OCR without column gaps): pull trailing numbers
            m = re.match(r"^(.*?[A-Za-z)].*?)\s+((?:\(?-?[$€£৳₹]?[\d.,]+\)?\s+){1,3}\(?-?[$€£৳₹]?[\d.,]+\)?)\s*$", ln.strip())
            if m:
                desc = m.group(1).strip()
                nums = money_tokens(m.group(2))
        desc = re.sub(r"^\d{1,3}[.)]?\s+", "", desc)  # leading serial number
        if not nums:
            if items and desc and len(desc) < 120:  # wrapped description line
                items[-1].description = f"{items[-1].description or ''} {desc}".strip()
            continue
        if not desc or not re.search(r"[A-Za-z]", desc):
            continue
        qty = unit = amt = None
        if len(nums) >= 3:
            qty, unit, amt = nums[0], nums[1], nums[-1]
        elif len(nums) == 2:
            a, b = nums
            if a == a.to_integral_value() and a < 10_000 and b >= a:
                qty, amt = a, b
            else:
                unit, amt = a, b
        else:
            amt = nums[0]
        items.append(LineItemData(clean_text(desc), qty, unit, amt))
    return items


# --------------------------------------------------------------------------- public API


def find_invoice_number(text: str) -> str | None:
    fv = find_labeled(_View.of(text), INVOICE_NO_LABELS, "id")
    return fv.value


def extract_extra(view: _View, spec: FieldSpec, result: ExtractionResult, text: str) -> FieldValue:
    if spec.key == "supplier_address":
        return _supplier_address(view, result)
    if spec.key == "customer_tax_id":
        cust_i = _customer_line_index(view)
        fv = find_labeled(view, spec.labels, spec.kind)
        if fv.present:
            return fv
        from .fields import OPTIONAL_FIELDS

        return find_labeled(view, OPTIONAL_FIELDS["supplier_tax_id"].labels, "id", start=cust_i)
    if spec.key == "supplier_tax_id":
        cust_i = _customer_line_index(view)
        fv = find_labeled(view, spec.labels, spec.kind, exclude=(r"customer", r"buyer"))
        # a tax id that appears inside the customer block belongs to the customer
        if fv.present and fv.evidence and cust_i < len(view.lines):
            idx = next((i for i, ln in enumerate(view.lines) if ln.strip() == fv.evidence.split(" / ")[0]), 0)
            if idx > cust_i and idx < cust_i + 4:
                return FieldValue()
        return fv
    return find_labeled(view, spec.labels, spec.kind, exclude=spec.exclude)


def _supplier_address(view: _View, result: ExtractionResult) -> FieldValue:
    name = result.get("supplier_name")
    if not name:
        return FieldValue()
    for i, ln in enumerate(view.lines[:15]):
        if name.lower() not in ln.lower():
            continue
        parts: list[str] = []
        for k in range(i + 1, min(i + 4, len(view.lines))):
            seg = _cut(view.segs[k][0]) if view.segs[k] else ""
            if not seg or NOT_A_NAME.search(seg) or ":" in seg:
                break
            parts.append(seg)
        if parts:
            return FieldValue(", ".join(parts), 0.6, " / ".join(parts))
        break
    return FieldValue()


def extract_rules(text: str, request: FieldRequest | None = None) -> ExtractionResult:
    view = _View.of(text)
    res = ExtractionResult(extractor="rules")
    if not view.lines:
        res.notes.append("NO_TEXT")
        return res

    res.fields["invoice_number"] = find_labeled(view, INVOICE_NO_LABELS, "id")

    fv = find_labeled(view, DATE_LABELS_STRONG, "date", exclude=DATE_EXCLUDE)
    if not fv.present:
        fv = find_labeled(view, DATE_LABELS_WEAK, "date", exclude=DATE_EXCLUDE)
        fv.confidence = min(fv.confidence, 0.85)
    if fv.present and fv.evidence:
        _, ambiguous = parse_date(fv.evidence.split(":", 1)[-1], get_settings().date_order)
        if ambiguous:  # e.g. 04/05/2024 - resolved with the configured DOCINTEL_DATE_ORDER
            fv.confidence = min(fv.confidence, 0.7)
            res.notes.append(f"AMBIGUOUS_DATE_FORMAT:read as {get_settings().date_order}")
    res.fields["invoice_date"] = fv

    cust_i = _customer_line_index(view)
    sup = find_labeled(view, SUPPLIER_LABELS, "name", exclude=(r"ship\s*from",))
    if not sup.present:
        sup = _supplier_fallback(view, cust_i if cust_i < len(view.lines) else 10)
    res.fields["supplier_name"] = sup

    cust = find_labeled(view, CUSTOMER_LABELS, "name", exclude=(r"ship\s*to", r"customer\s*(?:id|no|number|vat|bin|tin)"))
    res.fields["customer_name"] = cust

    res.fields["total"] = find_labeled(view, TOTAL_LABELS, "money", exclude=TOTAL_EXCLUDE, reverse=True)
    res.fields["subtotal"] = find_labeled(view, SUBTOTAL_LABELS, "money", reverse=True)
    res.fields["tax"] = _tax_amount(view)

    code, conf = detect_currency(text)
    if code:
        ev = next((ln.strip() for ln in view.lines if code in ln.upper()), None)
        res.fields["currency"] = FieldValue(code, conf, ev)

    # A "total" that is really the subtotal line (same evidence) is a parsing artefact.
    t, st = res.fields["total"], res.fields["subtotal"]
    if t.present and st.present and t.evidence == st.evidence:
        res.fields["total"] = FieldValue()

    res.line_items = extract_line_items(view)

    if request:
        for spec in request.specs:
            res.extra[spec.key] = extract_extra(view, spec, res, text)
    return res
