"""Rule-based extraction, segmentation and the field picker."""

from app.extraction.fields import FieldRequest
from app.extraction.rules import extract_rules
from app.pipeline.pdf import extract_pdf
from app.pipeline.segment import split_invoices
from eval.generate_dataset import random_invoice, render_pdf

SAMPLE = """ACME TRADING LTD                         TAX INVOICE
12 Harbour Road, Chattogram              Invoice No: INV-2024-0142
VAT Reg No: 001234567-0101               Invoice Date: 15/03/2024
Bill To:                                 Due Date: 14/04/2024
Beta Garments Limited                    PO Number: PO-7781
Description            Qty     Unit Price      Amount
Cotton fabric roll       10       1,250.00   12,500.00
Dye chemicals             5         800.00    4,000.00
Subtotal                                    16,500.00
VAT (15%)                                    2,475.00
Grand Total                     BDT         18,975.00
Container No: MSKU 1234567
"""


def test_core_fields_and_line_items():
    r = extract_rules(SAMPLE).to_json()
    assert r["invoice_number"] == "INV-2024-0142"
    assert r["invoice_date"] == "2024-03-15"
    assert r["supplier_name"] == "ACME TRADING LTD"
    assert r["customer_name"] == "Beta Garments Limited"
    assert (r["subtotal"], r["tax"], r["total"], r["currency"]) == ("16500.00", "2475.00", "18975.00", "BDT")
    assert [li["amount"] for li in r["line_items"]] == ["12500.00", "4000.00"]


def test_missing_values_are_null_not_guessed():
    text = "INVOICE\nInvoice No: X-77\nWidget   2   5.00   10.00\nTotal 10.00"
    r = extract_rules(text)
    assert r.get("customer_name") is None
    assert r.get("tax") is None
    assert r.get("invoice_date") is None
    assert r.fields["customer_name"].confidence == 0


def test_optional_and_custom_fields():
    req = FieldRequest(optional=["due_date", "po_number", "supplier_tax_id"], custom=["Container No", "LC Number"])
    r = extract_rules(SAMPLE, req)
    assert str(r.extra["due_date"].value) == "2024-04-14"
    assert r.extra["po_number"].value == "PO-7781"
    assert r.extra["supplier_tax_id"].value == "001234567-0101"
    assert r.extra["custom:container_no"].value == "MSKU 1234567"
    assert r.extra["custom:lc_number"].value is None  # label not in document -> null


def test_digital_pdf_roundtrip(invoice, invoice_pdf):
    pages = extract_pdf(invoice_pdf)
    assert pages[0].method == "text"
    r = extract_rules(pages[0].text)
    assert r.get("invoice_number") == invoice.number
    assert f"{r.get('total'):.2f}" == f"{invoice.total:.2f}"
    assert len(r.line_items) == len(invoice.items)


def test_multi_invoice_pdf_is_split(rng):
    invs = [random_invoice(rng, (2, 3)) for _ in range(4)]
    invs.append(random_invoice(rng, (26, 28)))  # spans 2 pages
    pages = extract_pdf(render_pdf(invs, ["classic", "modern", "receipt"]))
    segs = split_invoices(pages)
    assert [s.invoice_number for s in segs] == [i.number for i in invs]
    assert len(segs[-1].pages) == 2


def test_european_number_format(rng):
    inv = random_invoice(rng, (2, 3))
    inv.euro_numbers = True
    r = extract_rules(extract_pdf(render_pdf([inv], "modern"))[0].text)
    assert f"{r.get('total'):.2f}" == f"{inv.total:.2f}"
