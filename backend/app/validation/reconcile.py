"""Cross-document verification (duplicates, PDF<->PDF, PDF<->Excel).

Invoices are matched on the normalised invoice number (and a compatible supplier
name). What a match means depends on where the two records came from:

  same source kind   (PDF vs PDF / scan)  -> DUPLICATE_INVOICE (double submission);
                                             if values also differ -> CONFLICTING_DUPLICATE
  different kind     (PDF vs Excel / CSV) -> cross-verification: identical values give
                                             CROSS_VERIFIED, any difference gives
                                             CROSS_SOURCE_MISMATCH with a field diff.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import Invoice
from .rules import Issue, tolerance

COMPARE_FIELDS = ("invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency")
SPREADSHEET_TYPES = {"xlsx", "xls", "csv"}


def source_kind(file_type: str) -> str:
    return "spreadsheet" if file_type in SPREADSHEET_TYPES else "document"


def _name_similarity(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 1.0  # unknown -> don't block the match
    a, b = a.lower().strip(), b.lower().strip()
    if a in b or b in a:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class FieldDiff:
    field: str
    this: str | None
    other: str | None


def compare(a: Invoice, b: Invoice) -> list[FieldDiff]:
    diffs: list[FieldDiff] = []
    for f in COMPARE_FIELDS:
        va, vb = getattr(a, f), getattr(b, f)
        if va is None or vb is None:
            continue  # absence is reported by completeness rules, not as a conflict
        if f in ("subtotal", "tax", "total"):
            if abs(Decimal(va) - Decimal(vb)) > tolerance(Decimal(va)):
                diffs.append(FieldDiff(f, f"{Decimal(va):.2f}", f"{Decimal(vb):.2f}"))
        elif f in ("supplier_name", "customer_name"):
            if _name_similarity(va, vb) < 0.85:
                diffs.append(FieldDiff(f, va, vb))
        elif str(va) != str(vb):
            diffs.append(FieldDiff(f, str(va), str(vb)))
    return diffs


def find_matches(session: Session, inv: Invoice) -> list[Invoice]:
    if not inv.invoice_number_norm:
        return []
    stmt = (
        select(Invoice)
        .options(selectinload(Invoice.document))
        .where(Invoice.invoice_number_norm == inv.invoice_number_norm, Invoice.id != inv.id)
    )
    return [m for m in session.scalars(stmt) if _name_similarity(inv.supplier_name, m.supplier_name) >= 0.6]


def cross_check(session: Session, inv: Invoice) -> tuple[list[Issue], list[dict]]:
    issues: list[Issue] = []
    report: list[dict] = []
    my_kind = source_kind(inv.document.file_type)
    for other in find_matches(session, inv):
        kind = source_kind(other.document.file_type)
        diffs = compare(inv, other)
        ref = {
            "invoice_id": other.id,
            "document_id": other.document_id,
            "filename": other.document.filename,
            "source_ref": other.source_ref,
            "source_kind": kind,
            "differences": [d.__dict__ for d in diffs],
        }
        if kind == my_kind:
            relation = "duplicate"
            issues.append(
                Issue("DUPLICATE_INVOICE", "warning",
                      f"Invoice {inv.invoice_number} also appears in '{other.document.filename}' ({other.source_ref})",
                      "invoice_number", ref)
            )  # fmt: skip
            if diffs:
                issues.append(
                    Issue("CONFLICTING_DUPLICATE", "error",
                          "Same invoice number with different values: " + ", ".join(d.field for d in diffs),
                          None, ref)
                )  # fmt: skip
        else:
            relation = "cross_source"
            if diffs:
                issues.append(
                    Issue("CROSS_SOURCE_MISMATCH", "error",
                          f"Does not match '{other.document.filename}': "
                          + "; ".join(f"{d.field} {d.this} vs {d.other}" for d in diffs),
                          diffs[0].field, ref)
                )  # fmt: skip
            else:
                issues.append(
                    Issue(
                        "CROSS_VERIFIED", "info", f"Verified against '{other.document.filename}' ({other.source_ref})", None, ref
                    )
                )
        report.append({**ref, "relation": relation, "match": not diffs})
    return issues, report
