"""File-type detection and value normalisation."""

from datetime import date
from decimal import Decimal

import pytest

from app.extraction.normalize import detect_currency, normalize_invoice_number, parse_date, parse_money
from app.pipeline.detect import CorruptedFileError, UnsupportedFileError, detect


# ---- detection by content, not extension ------------------------------------------
def test_detects_pdf_even_with_wrong_extension(invoice_pdf):
    assert detect(invoice_pdf, "scan.jpg").file_type == "pdf"


def test_detects_png_and_xlsx(invoice_png):
    import random

    from eval.generate_dataset import random_invoice
    from tests.conftest import make_xlsx

    assert detect(invoice_png, "x.png").subtype == "png"
    assert detect(make_xlsx([random_invoice(random.Random(1))]), "r.xlsx").file_type == "xlsx"


def test_csv_detected_by_extension_and_text():
    assert detect(b"invoice,total\nA-1,10.00\n", "a.csv").file_type == "csv"


@pytest.mark.parametrize(
    "data,name,exc",
    [
        (b"", "a.pdf", CorruptedFileError),
        (b"\x00\x01garbage", "a.pdf", CorruptedFileError),
        (b"PK\x03\x04broken", "a.xlsx", CorruptedFileError),
        (b"MZ\x90\x00", "virus.exe", UnsupportedFileError),
    ],
)
def test_rejects_bad_files(data, name, exc):
    with pytest.raises(exc):
        detect(data, name)


# ---- money ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1,234.56", "1234.56"),
        ("1.234,56", "1234.56"),
        ("€ 12,50", "12.50"),
        ("$ 1,000", "1000"),
        ("(120.00)", "-120.00"),
        ("BDT 18,975.00", "18975.00"),
        (1234.5, "1234.5000"),
        ("abc", None),
        (None, None),
    ],
)
def test_parse_money(raw, expected):
    got = parse_money(raw)
    assert (got is None and expected is None) or got == Decimal(expected)


# ---- dates ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,expected,ambiguous",
    [
        ("2024-03-15", date(2024, 3, 15), False),
        ("15/03/2024", date(2024, 3, 15), False),
        ("03/15/2024", date(2024, 3, 15), False),
        ("04/05/2024", date(2024, 5, 4), True),  # DMY by default, flagged ambiguous
        ("15 Mar 2024", date(2024, 3, 15), False),
        ("March 15, 2024", date(2024, 3, 15), False),
        ("15.03.2024", date(2024, 3, 15), False),
        ("31/02/2024", None, False),  # impossible date is rejected, not "fixed"
    ],
)
def test_parse_date(raw, expected, ambiguous):
    assert parse_date(raw, "DMY") == (expected, ambiguous)


def test_currency_detection_prefers_explicit_codes():
    assert detect_currency("Total: EUR 1,200.00")[0] == "EUR"
    assert detect_currency("Total Payable Tk 5,000")[0] == "BDT"
    code, conf = detect_currency("Total $ 100.00")
    assert code == "USD" and conf < 0.7  # bare $ is ambiguous
    assert detect_currency("PHP development services")[0] is None  # word, not currency


def test_invoice_number_normalisation():
    assert normalize_invoice_number("inv-2024/001") == normalize_invoice_number("INV 2024 001")
