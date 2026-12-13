"""Normalisation helpers: money, dates, currencies, invoice numbers.

All money is handled as `Decimal` (never float) so validation arithmetic is exact."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}

ISO_CURRENCIES = {
    "USD", "EUR", "GBP", "BDT", "INR", "JPY", "CNY", "AUD", "CAD", "CHF", "SGD", "AED",
    "SAR", "QAR", "KWD", "OMR", "BHD", "MYR", "PKR", "LKR", "NPR", "HKD", "NZD", "ZAR",
    "SEK", "NOK", "DKK", "PLN", "TRY", "THB", "IDR", "PHP", "VND", "KRW", "BRL", "MXN",
}  # fmt: skip
CURRENCY_SYMBOLS = {"€": "EUR", "£": "GBP", "৳": "BDT", "₹": "INR", "¥": "JPY", "₩": "KRW", "$": "USD"}
CURRENCY_WORDS = {"TK": "BDT", "TAKA": "BDT", "RS": "INR", "RUPEES": "INR", "DOLLARS": "USD", "EUROS": "EUR"}

MONEY_RE = re.compile(r"\(?-?[\d][\d,.\s]*\d\)?|\(?-?\d\)?")


def parse_money(value: object) -> Decimal | None:
    """'1,234.56' / '1.234,56' / '$ 1 234.50' / '(120.00)' / 1234.5 -> Decimal."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
            return None
        return Decimal(str(value)).quantize(Decimal("0.0001"))
    s = str(value).strip()
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")") or s.startswith("-") or s.endswith("-")
    s = re.sub(r"[^\d,.]", "", s)
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):  # 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:  # 1,234.56
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):  # 12,5 / 12,50 -> decimal comma
            s = s.replace(",", ".")
        else:  # 1,234 / 1,234,567 -> thousands
            s = s.replace(",", "")
    elif s.count(".") > 1:  # 1.234.567 -> thousands dots
        s = s.replace(".", "")
    try:
        d = Decimal(s.strip("."))
    except InvalidOperation:
        return None
    return -d if negative else d


def money_str(d: Decimal | None) -> str | None:
    if d is None:
        return None
    return f"{d.quantize(Decimal('0.01')):f}"


_DATE_PATTERNS = [
    # 2024-03-15 / 2024/03/15 / 2024.03.15
    (re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b"), "ymd"),
    # 15/03/2024, 03/15/2024, 15-03-24, 15.03.2024
    (re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b"), "xy"),
    # 15 Mar 2024 / 15-Mar-2024 / 15th March, 2024
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s\-]+([A-Za-z]{3,9})\.?,?[\s\-]+(\d{2,4})\b"), "dmy_text"),
    # March 15, 2024 / Mar 15 2024
    (re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"), "mdy_text"),
]


def _year(y: str) -> int:
    v = int(y)
    return v + 2000 if v < 100 else v


def _safe_date(y: int, m: int, d: int) -> date | None:
    if not (1990 <= y <= 2100):
        return None
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_date(value: object, order: str = "DMY") -> tuple[date | None, bool]:
    """Returns (date, ambiguous). `ambiguous` is True for e.g. 04/05/2024 where both
    day-first and month-first readings are valid - the caller lowers confidence."""
    if value is None:
        return None, False
    if isinstance(value, datetime):  # datetime is a subclass of date - normalise first
        return value.date(), False
    if isinstance(value, date):
        return value, False
    if hasattr(value, "date") and callable(value.date):  # datetime / pandas Timestamp
        try:
            return value.date(), False
        except Exception:
            return None, False
    s = str(value).strip()
    for rx, kind in _DATE_PATTERNS:
        m = rx.search(s)
        if not m:
            continue
        a, b, c = m.groups()
        if kind == "ymd":
            d = _safe_date(int(a), int(b), int(c))
            if d:
                return d, False
        elif kind == "xy":
            x, y, yr = int(a), int(b), _year(c)
            if x > 12 and y <= 12:
                d = _safe_date(yr, y, x)
                amb = False
            elif y > 12 and x <= 12:
                d = _safe_date(yr, x, y)
                amb = False
            else:
                d = _safe_date(yr, y, x) if order == "DMY" else _safe_date(yr, x, y)
                amb = x != y
            if d:
                return d, amb
        elif kind == "dmy_text":
            mon = _MONTHS.get(b.lower().rstrip("."))
            if mon:
                d = _safe_date(_year(c), mon, int(a))
                if d:
                    return d, False
        elif kind == "mdy_text":
            mon = _MONTHS.get(a.lower().rstrip("."))
            if mon:
                d = _safe_date(int(c), mon, int(b))
                if d:
                    return d, False
    return None, False


def detect_currency(text: str) -> tuple[str | None, float]:
    """Returns (ISO code, confidence). Explicit ISO codes beat symbols; '$' alone is
    ambiguous (USD/AUD/CAD/SGD...) so it gets a lower confidence."""
    if not text:
        return None, 0.0
    upper = text.upper()
    # 1) explicit label or a code written next to an amount: "Currency: EUR", "EUR 1,200", "1,200 EUR"
    strong: dict[str, int] = {}
    for rx in (
        r"CURRENCY\s*[:\-]?\s*([A-Z]{3})\b",
        r"\b([A-Z]{3})\s{0,20}[\d(]",
        r"\d\s{0,20}([A-Z]{3})\b",
    ):
        for code in re.findall(rx, upper):
            if code in ISO_CURRENCIES:
                strong[code] = strong.get(code, 0) + 1
    if strong:
        return max(strong, key=strong.get), 0.95
    # 2) a bare code anywhere (skip codes that are also common English/tech words)
    weak: dict[str, int] = {}
    for code in re.findall(r"\b([A-Z]{3})\b", upper):
        if code in ISO_CURRENCIES and code not in {"TRY", "PHP", "CAD"}:
            weak[code] = weak.get(code, 0) + 1
    if weak:
        return max(weak, key=weak.get), 0.85
    for word, code in CURRENCY_WORDS.items():
        if re.search(rf"\b{word}\.?\s*\d", upper) or re.search(rf"\b{word}\b", upper):
            return code, 0.8
    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in text:
            return code, 0.6 if sym == "$" else 0.85
    return None, 0.0


def normalize_currency(value: object) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if s.upper() in ISO_CURRENCIES:
        return s.upper()
    code, _ = detect_currency(s)
    return code


def normalize_invoice_number(value: str | None) -> str | None:
    if not value:
        return None
    norm = re.sub(r"[^A-Z0-9]", "", str(value).upper())
    return norm or None


def clean_text(value: object) -> str | None:
    if value is None:
        return None
    s = re.sub(r"\s+", " ", str(value)).strip(" :,-\t")
    return s or None
