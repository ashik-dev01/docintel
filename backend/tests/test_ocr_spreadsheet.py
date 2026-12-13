"""OCR (scanned PDFs, photos, multi-page TIFF) and spreadsheet parsing."""

import io

import numpy as np
import pytest
from PIL import Image

from app.extraction.rules import extract_rules
from app.pipeline.detect import CorruptedFileError
from app.pipeline.ocr import estimate_skew, ocr_image
from app.pipeline.pdf import extract_pdf
from app.pipeline.spreadsheet import parse_spreadsheet
from tests.conftest import make_xlsx


def test_scanned_pdf_uses_ocr(invoice, scanned_pdf):
    pages = extract_pdf(scanned_pdf)
    assert pages[0].method == "ocr"
    assert pages[0].ocr_confidence > 70
    r = extract_rules(pages[0].text)
    assert r.get("invoice_number") == invoice.number
    assert f"{r.get('total'):.2f}" == f"{invoice.total:.2f}"


def test_noisy_skewed_photo(invoice, invoice_png):
    res = ocr_image(Image.open(io.BytesIO(invoice_png)))
    assert res.confidence > 60
    assert invoice.number in res.text.replace(" ", "")


def test_skew_estimation_recovers_rotation():
    import cv2

    img = np.full((600, 900), 255, np.uint8)
    for y in range(60, 560, 40):
        cv2.putText(img, "INVOICE TOTAL 1234.56 ACME LTD", (40, y), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2)
    m = cv2.getRotationMatrix2D((450, 300), 3.0, 1.0)
    rotated = cv2.warpAffine(img, m, (900, 600), borderValue=255)
    assert abs(estimate_skew(rotated) + 3.0) <= 0.5


def test_multi_page_tiff(invoice_png):
    from app.pipeline.ocr import load_image_frames

    img = Image.open(io.BytesIO(invoice_png))
    buf = io.BytesIO()
    img.save(buf, format="TIFF", save_all=True, append_images=[img.copy()])
    assert len(load_image_frames(buf.getvalue())) == 2


def test_xlsx_register_with_items_sheet_is_merged(rng):
    from eval.generate_dataset import random_invoice

    invs = [random_invoice(rng, (2, 3)) for _ in range(3)]
    res = parse_spreadsheet(make_xlsx(invs), "xlsx")
    assert len(res.invoices) == 3  # header sheet + item sheet merged by invoice number
    for got, exp in zip(res.invoices, invs, strict=True):
        assert got.get("invoice_number") == exp.number
        assert got.get("invoice_date") == exp.issued
        assert f"{got.get('total'):.2f}" == f"{exp.total:.2f}"
        assert len(got.line_items) == len(exp.items)
        assert got.fields["total"].confidence > 0.9


def test_csv_semicolon_cp1252():
    data = "Invoice No;Date;Vendor;Net Amount;Tax Amount;Grand Total;Currency\nA-1;05/03/2024;Café Nord;100,00;19,00;119,00;EUR\n".encode(
        "cp1252"
    )
    inv = parse_spreadsheet(data, "csv").invoices[0]
    assert inv.get("supplier_name") == "Café Nord"
    assert str(inv.get("total")) == "119.00"


def test_xls_legacy(rng, tmp_path):
    from eval.generate_dataset import random_invoice, write_xls

    invs = [random_invoice(rng, (1, 2)) for _ in range(2)]
    write_xls(tmp_path / "r.xls", invs)
    res = parse_spreadsheet((tmp_path / "r.xls").read_bytes(), "xls")
    assert [i.get("invoice_number") for i in res.invoices] == [i.number for i in invs]


def test_form_style_sheet_goes_to_text_extraction():
    data = b"Invoice No: Q-9\nSupplier: Foo Ltd\nTotal: 50.00\n"
    res = parse_spreadsheet(data, "csv")
    assert not res.invoices and len(res.form_sheets) == 1


@pytest.mark.parametrize("data,kind", [(b"PK\x03\x04xx", "xlsx"), (b"\xd0\xcf\x11\xe0broken", "xls")])
def test_corrupted_workbooks_raise(data, kind):
    with pytest.raises(CorruptedFileError):
        parse_spreadsheet(data, kind)


def test_truncated_pdf_raises(invoice_pdf):
    with pytest.raises(CorruptedFileError):
        extract_pdf(invoice_pdf[: len(invoice_pdf) // 3])
