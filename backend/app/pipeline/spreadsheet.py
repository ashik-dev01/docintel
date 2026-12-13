"""Spreadsheet ingestion: XLSX, XLS and CSV.

Spreadsheets are already structured, so they are parsed *deterministically* (no LLM
cost, no hallucination risk):

  1. read every sheet (CSV: detect encoding + delimiter)
  2. find the header row (scans the first rows; tolerates titles/logos above the table)
  3. map columns to invoice fields using a synonym dictionary
  4. group rows by invoice number -> one invoice per group, rows -> line items
  5. sheets without a recognisable table ("form-style" invoices) are converted to
     text and handed to the text extractor like an OCR page.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass, field

import pandas as pd

from ..config import get_settings
from ..extraction.base import ExtractionResult, FieldValue, LineItemData
from ..extraction.fields import FieldRequest, FieldSpec
from ..extraction.normalize import clean_text, normalize_currency, parse_date, parse_money
from .detect import CorruptedFileError
from .pdf import PageText

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Column synonym dictionary (canonical name -> header patterns)
# ---------------------------------------------------------------------------
COLUMN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "invoice_number": (r"invoice\s*(no|number|num|#|id)?", r"inv\.?\s*(no|#|number)?", r"bill\s*(no|number)", r"document\s*no"),
    "invoice_date": (r"(invoice\s*)?date", r"issue\s*date", r"bill\s*date"),
    "supplier_name": (r"supplier(\s*name)?", r"vendor(\s*name)?", r"seller", r"from"),
    "customer_name": (r"customer(\s*name)?", r"client(\s*name)?", r"buyer", r"bill\s*to", r"party"),
    "subtotal": (r"sub\s*-?\s*total", r"net\s*(amount|total)", r"taxable\s*(amount|value)", r"amount\s*before\s*tax"),
    "tax": (r"tax(\s*amount)?", r"vat(\s*amount)?", r"gst(\s*amount)?", r"total\s*tax"),
    "total": (r"(grand\s*)?total(\s*amount)?", r"invoice\s*(total|amount)", r"amount\s*due", r"gross(\s*amount)?", r"total\s*incl.*"),
    "currency": (r"currency", r"curr\.?", r"ccy"),
    "description": (r"description", r"item(\s*name)?", r"product", r"service", r"particulars", r"details"),
    "quantity": (r"qty", r"quantity", r"units?", r"hours", r"pcs"),
    "unit_price": (r"unit\s*(price|cost|rate)", r"rate", r"price(\s*per\s*unit)?"),
    "amount": (r"(line\s*)?amount", r"line\s*total", r"value", r"ext(ended)?\.?\s*(price|amount)"),
}  # fmt: skip
EXCLUDE_FOR = {"invoice_date": re.compile(r"due|delivery|ship|order", re.I)}

INVOICE_LEVEL = ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")


@dataclass
class SpreadsheetResult:
    pages: list[PageText] = field(default_factory=list)
    invoices: list[ExtractionResult] = field(default_factory=list)
    form_sheets: list[PageText] = field(default_factory=list)  # need text extraction


# ---------------------------------------------------------------------------
# Step 1 - reading
# ---------------------------------------------------------------------------
def _read_csv(data: bytes) -> dict[str, pd.DataFrame]:
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:  # pragma: no cover - latin-1 never fails
        raise CorruptedFileError("Cannot decode CSV")
    sample = text[:20_000]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    try:
        df = pd.read_csv(
            io.StringIO(text), sep=delimiter, header=None, dtype=str, engine="python",
            skip_blank_lines=True, on_bad_lines="skip", keep_default_na=False,
        )  # fmt: skip
    except (pd.errors.ParserError, ValueError) as exc:
        raise CorruptedFileError(f"Malformed CSV: {exc}") from exc
    return {"CSV": df}


def read_sheets(data: bytes, file_type: str) -> dict[str, pd.DataFrame]:
    settings = get_settings()
    try:
        if file_type == "csv":
            sheets = _read_csv(data)
        else:
            engine = "openpyxl" if file_type == "xlsx" else "xlrd"
            sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None, engine=engine, dtype=object)
    except CorruptedFileError:
        raise
    except Exception as exc:
        raise CorruptedFileError(f"Cannot read {file_type.upper()} workbook: {exc}") from exc

    cleaned: dict[str, pd.DataFrame] = {}
    for name, df in sheets.items():
        df = df.replace(r"^\s*$", None, regex=True).dropna(how="all").dropna(axis=1, how="all")
        if df.empty:
            continue
        if len(df) > settings.max_spreadsheet_rows:
            raise CorruptedFileError(f"Sheet '{name}' has {len(df)} rows; limit is {settings.max_spreadsheet_rows}")
        cleaned[str(name)] = df.reset_index(drop=True)
    if not cleaned:
        raise CorruptedFileError("Workbook contains no data")
    return cleaned


# ---------------------------------------------------------------------------
# Step 2/3 - header detection and column mapping
# ---------------------------------------------------------------------------
def _match_column(header: str) -> str | None:
    h = re.sub(r"[_\s]+", " ", str(header)).strip().lower()
    if not h or len(h) > 40:
        return None
    for canon, pats in COLUMN_SYNONYMS.items():
        for p in pats:
            if re.fullmatch(p, h, re.I) and not (canon in EXCLUDE_FOR and EXCLUDE_FOR[canon].search(h)):
                return canon
    return None


def find_header(df: pd.DataFrame, scan_rows: int = 25) -> tuple[int, dict[str, int]] | None:
    best: tuple[int, dict[str, int]] | None = None
    for r in range(min(scan_rows, len(df))):
        mapping: dict[str, int] = {}
        for c, val in enumerate(df.iloc[r].tolist()):
            if val is None or (isinstance(val, float) and pd.isna(val)):
                continue
            canon = _match_column(val)
            if canon and canon not in mapping:
                mapping[canon] = c
        if len(mapping) >= 2 and (best is None or len(mapping) > len(best[1])):
            best = (r, mapping)
    if best is None:
        return None
    row, mapping = best
    # "Amount" is the invoice total in a register, but a line amount in an item table.
    has_items = "description" in mapping or "quantity" in mapping
    if not has_items and "amount" in mapping and "total" not in mapping:
        mapping["total"] = mapping.pop("amount")
    # ...and in an item table without an "Amount" column, "Total" is the line total.
    if has_items and "total" in mapping and "amount" not in mapping and "invoice_number" not in mapping:
        mapping["amount"] = mapping.pop("total")
    return row, mapping


def _custom_column(df: pd.DataFrame, header_row: int, spec: FieldSpec) -> int | None:
    rx = re.compile(r"^\s*(?:" + "|".join(spec.labels) + r")\s*$", re.I) if spec.labels else None
    for c, val in enumerate(df.iloc[header_row].tolist()):
        if val is None:
            continue
        name = str(val).strip()
        if (rx and rx.match(name)) or name.lower() == spec.label.lower():
            return c
    return None


# ---------------------------------------------------------------------------
# Step 4 - rows -> invoices
# ---------------------------------------------------------------------------
def _cell(row: pd.Series, col: int | None):
    if col is None:
        return None
    v = row.iloc[col]
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    return v


def _convert(canon: str, value):
    if value is None:
        return None
    if canon in ("subtotal", "tax", "total", "quantity", "unit_price", "amount"):
        return parse_money(value)
    if canon == "invoice_date":
        return parse_date(value, get_settings().date_order)[0]
    if canon == "currency":
        return normalize_currency(value)
    if canon == "invoice_number":
        v = value
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return clean_text(v)
    return clean_text(value)


def table_to_invoices(
    sheet: str, df: pd.DataFrame, header_row: int, mapping: dict[str, int], request: FieldRequest | None
) -> list[ExtractionResult]:
    body = df.iloc[header_row + 1 :].copy()
    inv_col = mapping.get("invoice_number")
    if inv_col is not None:
        body.iloc[:, inv_col] = body.iloc[:, inv_col].ffill()  # merged / blank cells below the first row
        keys = body.iloc[:, inv_col].astype(str)
    else:  # one invoice for the whole table (e.g. a single invoice's item list)
        keys = pd.Series(["__single__"] * len(body), index=body.index)

    extra_cols: dict[str, tuple[FieldSpec, int]] = {}
    if request:
        for spec in request.specs:
            col = _custom_column(df, header_row, spec)
            if col is not None:
                extra_cols[spec.key] = (spec, col)

    headers = {canon: str(df.iloc[header_row, col]) for canon, col in mapping.items()}
    results: list[ExtractionResult] = []
    for key, group in body.groupby(keys, sort=False):
        if key in ("nan", "None"):
            continue
        res = ExtractionResult(extractor="spreadsheet")
        first_row = int(group.index[0]) + 1
        last_row = int(group.index[-1]) + 1
        res.source_ref = f"{sheet}!rows {first_row}-{last_row}"
        for canon in INVOICE_LEVEL:
            col = mapping.get(canon)
            if col is None:
                continue
            for idx, row in group.iterrows():
                val = _convert(canon, _cell(row, col))
                if val is not None:
                    res.fields[canon] = FieldValue(val, 0.97, f"{sheet}!R{int(idx) + 1} [{headers[canon]}]")
                    break
        if any(c in mapping for c in ("description", "quantity", "unit_price", "amount")):
            for _, row in group.iterrows():
                li = LineItemData(
                    description=_convert("description", _cell(row, mapping.get("description"))),
                    quantity=_convert("quantity", _cell(row, mapping.get("quantity"))),
                    unit_price=_convert("unit_price", _cell(row, mapping.get("unit_price"))),
                    amount=_convert("amount", _cell(row, mapping.get("amount"))),
                )
                if li.description or li.amount is not None:
                    res.line_items.append(li)
        for spec_key, (spec, col) in extra_cols.items():
            for idx, row in group.iterrows():
                raw = _cell(row, col)
                if raw is None:
                    continue
                if spec.kind == "date":
                    val = parse_date(raw, get_settings().date_order)[0]
                elif spec.kind == "money":
                    val = parse_money(raw)
                else:
                    val = clean_text(raw)
                if val is not None:
                    res.extra[spec_key] = FieldValue(val, 0.95, f"{sheet}!R{int(idx) + 1}")
                    break
            res.extra.setdefault(spec_key, FieldValue())
        if request:
            for spec in request.specs:
                res.extra.setdefault(spec.key, FieldValue())
        results.append(res)
    return results


def sheet_to_text(df: pd.DataFrame, max_rows: int = 5000) -> str:
    lines = []
    for _, row in df.head(max_rows).iterrows():
        cells = [str(v).strip() for v in row.tolist() if v is not None and not (isinstance(v, float) and pd.isna(v))]
        if cells:
            lines.append("   ".join(cells))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def parse_spreadsheet(data: bytes, file_type: str, request: FieldRequest | None = None) -> SpreadsheetResult:
    out = SpreadsheetResult()
    for page_no, (name, df) in enumerate(read_sheets(data, file_type).items(), start=1):
        page = PageText(page_no, sheet_to_text(df), "sheet", None, label=name)
        out.pages.append(page)
        header = find_header(df)
        if header and ("invoice_number" in header[1] or "total" in header[1] or "amount" in header[1]):
            row, mapping = header
            invoices = table_to_invoices(name, df, row, mapping, request)
            if invoices:
                out.invoices.extend(invoices)
                continue
        out.form_sheets.append(page)
    out.invoices = merge_by_number(out.invoices)
    return out


def merge_by_number(invoices: list[ExtractionResult]) -> list[ExtractionResult]:
    """Workbooks often split one invoice across sheets (header sheet + line-item sheet).
    Records with the same invoice number are merged: first non-null value per field
    wins, line items are taken from whichever sheet has them."""
    from ..extraction.normalize import normalize_invoice_number

    merged: dict[str, ExtractionResult] = {}
    order: list[ExtractionResult] = []
    for inv in invoices:
        key = normalize_invoice_number(inv.get("invoice_number"))
        if key is None or key not in merged:
            order.append(inv)
            if key:
                merged[key] = inv
            continue
        base = merged[key]
        for name, fv in inv.fields.items():
            if not base.fields[name].present and fv.present:
                base.fields[name] = fv
        if not base.line_items and inv.line_items:
            base.line_items = inv.line_items
        for k, fv in inv.extra.items():
            if not base.extra.get(k, FieldValue()).present:
                base.extra[k] = fv
        base.source_ref = f"{base.source_ref}; {inv.source_ref}"
    return order
