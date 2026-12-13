"""Validation rules (arithmetic, completeness, dates, confidence)."""

from datetime import date, timedelta
from decimal import Decimal

from app.models import Invoice, LineItem
from app.validation.rules import validate_invoice


def make(**kw) -> Invoice:
    base = dict(
        invoice_number="INV-1", invoice_date=date(2024, 5, 1), supplier_name="Acme Ltd", customer_name="Beta",
        subtotal=Decimal("100.00"), tax=Decimal("15.00"), total=Decimal("115.00"), currency="USD",
        confidence={}, extraction_notes=[], extra_fields={}, status="ok",
    )  # fmt: skip
    base.update(kw)
    items = base.pop("items", [("Widget", "2", "50.00", "100.00")])
    inv = Invoice(**base)
    inv.line_items = [
        LineItem(position=i, description=d, quantity=Decimal(q), unit_price=Decimal(u), amount=Decimal(a))
        for i, (d, q, u, a) in enumerate(items)
    ]
    return inv


def codes(inv, **kw):
    return {i.code for i in validate_invoice(inv, **kw) if i.blocking}


def test_clean_invoice_passes():
    assert codes(make()) == set()


def test_total_mismatch():
    assert "TOTAL_MISMATCH" in codes(make(total=Decimal("125.00")))


def test_rounding_within_tolerance_is_accepted():
    assert codes(make(total=Decimal("115.01"))) == set()


def test_line_items_vs_subtotal():
    assert "LINE_ITEMS_MISMATCH" in codes(make(items=[("A", "1", "60.00", "60.00")]))


def test_line_item_math():
    assert "LINE_ITEM_MATH" in codes(make(items=[("A", "3", "50.00", "100.00")]))


def test_missing_required_fields_are_errors():
    issues = validate_invoice(make(invoice_number=None, total=None))
    missing = {i.field for i in issues if i.code == "MISSING_FIELD"}
    assert missing == {"invoice_number", "total"}


def test_missing_optional_is_info_only():
    assert codes(make(customer_name=None)) == set()


def test_invalid_and_negative_amounts():
    assert "INVALID_TAX" in codes(make(tax=Decimal("150.00"), total=Decimal("250.00")))
    assert "NEGATIVE_AMOUNT" in codes(
        make(
            subtotal=Decimal("-100.00"),
            tax=Decimal("-15.00"),
            total=Decimal("-115.00"),
            items=[("Refund", "1", "-100.00", "-100.00")],
        )
    )


def test_future_date_and_due_before_issue():
    inv = make(invoice_date=date.today() + timedelta(days=30))
    assert "FUTURE_DATE" in codes(inv)
    inv2 = make(extra_fields={"due_date": {"label": "Due Date", "value": "2024-04-01"}})
    assert "DUE_BEFORE_ISSUE" in codes(inv2)


def test_low_confidence_and_ocr_quality():
    assert "LOW_CONFIDENCE" in codes(make(confidence={"supplier_name": 0.4}))
    assert "LOW_OCR_QUALITY" in codes(make(), ocr_confidence=35.0)


def test_discount_and_shipping_in_total():
    extra = {"discount": {"value": "10.00"}, "shipping": {"value": "5.00"}}
    assert codes(make(total=Decimal("110.00"), extra_fields=extra)) == set()
