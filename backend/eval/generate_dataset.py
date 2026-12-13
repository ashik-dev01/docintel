"""Generate a labelled evaluation dataset of invoices in every supported format.

    python -m eval.generate_dataset --out eval/dataset --n 60 --seed 7

Produces digital PDFs (3 layouts, several date / number formats, multi-page),
scanned PDFs, JPG / PNG / multi-page TIFF photos with noise, blur and skew, a
multi-invoice PDF, XLSX / XLS / CSV registers, deliberately inconsistent invoices
(to test validation), duplicates and PDF<->Excel mismatches (to test
cross-verification) and corrupted files (to test failure handling).

Ground truth is written to `labels.json`. Values that are *not printed* on a document
are labelled null - the system must return null for them, not a guess."""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------
SUPPLIERS = [
    ("Acme Trading Ltd", "12 Harbour Road, Chattogram 4100"),
    ("Nordic Supplies GmbH", "Industriestrasse 45, 20457 Hamburg"),
    ("Brightline Office Solutions LLC", "880 Market Street, San Francisco CA"),
    ("Meghna Packaging Industries", "Plot 7, Tongi Industrial Area, Gazipur"),
    ("Sterling Logistics PLC", "3 Riverside Way, Manchester M1 2AB"),
    ("Lotus Chemicals Pvt Ltd", "45 MG Road, Pune 411001"),
    ("Pacific Electronics Inc", "2200 Lakeshore Blvd, Toronto"),
    ("Delta Textile Mills Limited", "Savar EPZ, Dhaka 1349"),
]
CUSTOMERS = [
    "Beta Garments Limited", "Contoso Retail Inc", "Fabrikam Manufacturing Co.", "Northwind Traders",
    "Green Valley Foods Ltd", "Orion Pharmaceuticals", "Summit Construction Group", "Blue Ocean Shipping Ltd",
]  # fmt: skip
ITEMS = [
    ("Cotton fabric roll 60in", 300, 1800), ("Industrial dye - reactive red", 40, 350),
    ("A4 copier paper (box of 5 reams)", 20, 45), ("Laptop - 14in business model", 650, 1400),
    ("Wireless keyboard and mouse set", 25, 60), ("Corrugated carton 5-ply", 1, 4),
    ("Freight forwarding service", 150, 900), ("Consulting services (hours)", 40, 120),
    ("Polyethylene shrink film", 15, 80), ("Office chair ergonomic", 90, 260),
    ("LED panel light 60x60", 18, 45), ("Annual software maintenance", 300, 2500),
    ("Safety helmets", 6, 20), ("Stainless steel bolts M10 (pack)", 3, 12),
    ("Thermal printer labels roll", 2, 9), ("Customs clearance fee", 80, 400),
]  # fmt: skip
CURRENCIES = [("BDT", "Tk"), ("USD", "$"), ("EUR", "€"), ("GBP", "£"), ("INR", "Rs")]
TAX_RATES = [Decimal("0.15"), Decimal("0.05"), Decimal("0.075"), Decimal("0.19"), Decimal("0.20"), Decimal("0.18")]

Q = Decimal("0.01")


def q2(d: Decimal) -> Decimal:
    return d.quantize(Q, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Invoice model
# ---------------------------------------------------------------------------
@dataclass
class Item:
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


@dataclass
class Inv:
    number: str
    issued: date
    supplier: str
    supplier_addr: str
    customer: str | None
    currency: str
    symbol: str
    items: list[Item]
    tax_rate: Decimal | None
    subtotal: Decimal = Decimal(0)
    tax: Decimal | None = None
    total: Decimal = Decimal(0)
    date_style: str = "dmy"
    euro_numbers: bool = False
    injected_error: str | None = None
    po_number: str | None = None
    due: date | None = None

    def finalize(self) -> Inv:
        self.subtotal = q2(sum((i.amount for i in self.items), Decimal(0)))
        self.tax = q2(self.subtotal * self.tax_rate) if self.tax_rate is not None else None
        self.total = q2(self.subtotal + (self.tax or 0))
        return self

    def money(self, d: Decimal) -> str:
        s = f"{d:,.2f}"
        if self.euro_numbers:
            s = s.replace(",", "X").replace(".", ",").replace("X", ".")
        return s

    def date_str(self, d: date | None = None) -> str:
        d = d or self.issued
        return {
            "dmy": d.strftime("%d/%m/%Y"),
            "iso": d.isoformat(),
            "long": d.strftime("%B %d, %Y"),
            "short": d.strftime("%d %b %Y"),
            "dot": d.strftime("%d.%m.%Y"),
        }[self.date_style]

    def label(self) -> dict:
        return {
            "invoice_number": self.number,
            "invoice_date": self.issued.isoformat(),
            "supplier_name": self.supplier,
            "customer_name": self.customer,
            "subtotal": f"{self.subtotal:.2f}",
            "tax": f"{self.tax:.2f}" if self.tax is not None else None,
            "total": f"{self.total:.2f}",
            "currency": self.currency,
            "line_items": [
                {
                    "description": i.description,
                    "quantity": f"{i.quantity:.2f}",
                    "unit_price": f"{i.unit_price:.2f}",
                    "amount": f"{i.amount:.2f}",
                }
                for i in self.items
            ],
            "expected_issue": self.injected_error,
        }


def random_invoice(rng: random.Random, n_items: tuple[int, int] = (2, 6), number: str | None = None) -> Inv:
    sup, addr = rng.choice(SUPPLIERS)
    cur, sym = rng.choice(CURRENCIES)
    items = []
    k = rng.randint(*n_items)
    picks = rng.sample(ITEMS, k) if k <= len(ITEMS) else rng.sample(ITEMS, len(ITEMS)) + rng.choices(ITEMS, k=k - len(ITEMS))
    for desc, lo, hi in picks:
        qty = Decimal(rng.choice([1, 2, 3, 4, 5, 6, 8, 10, 12, 20, 25, 50, 100]))
        unit = q2(Decimal(str(rng.uniform(lo, hi))))
        items.append(Item(desc, qty, unit, q2(qty * unit)))
    prefix = rng.choice(["INV", "IN", "SI", "BILL", "INV"])
    number = number or f"{prefix}-{rng.randint(2023, 2025)}-{rng.randint(100, 99999):05d}"
    issued = date(2024, 1, 1) + timedelta(days=rng.randint(0, 600))
    inv = Inv(
        number=number, issued=issued, supplier=sup, supplier_addr=addr, customer=rng.choice(CUSTOMERS),
        currency=cur, symbol=sym, items=items, tax_rate=rng.choice(TAX_RATES),
        date_style=rng.choice(["dmy", "iso", "long", "short", "dot"]),
        po_number=f"PO-{rng.randint(1000, 9999)}" if rng.random() < 0.5 else None,
    )  # fmt: skip
    inv.due = issued + timedelta(days=30)
    return inv.finalize()


# ---------------------------------------------------------------------------
# PDF layouts (ReportLab)
# ---------------------------------------------------------------------------
W, H = A4


def _rows_per_page(first: bool) -> int:
    return 22 if first else 34


def _table(c: canvas.Canvas, inv: Inv, items: list[Item], y: float, cols: list[tuple[str, float, str]], serial: bool) -> float:
    c.setFont("Helvetica-Bold", 10)
    for title, x, align in cols:
        (c.drawRightString if align == "r" else c.drawString)(x, y, title)
    c.line(45, y - 5, W - 45, y - 5)
    y -= 20
    c.setFont("Helvetica", 10)
    for n, it in enumerate(items, start=1):
        vals = [it.description, f"{it.quantity:g}", inv.money(it.unit_price), inv.money(it.amount)]
        if serial:
            vals = [str(n)] + vals
        for (_title, x, align), v in zip(cols, vals, strict=True):
            (c.drawRightString if align == "r" else c.drawString)(x, y, v)
        y -= 17
    return y


def _paginate(c: canvas.Canvas, inv: Inv, header, cols, serial: bool, totals) -> None:
    pages, rest, first = [], list(inv.items), True
    while rest:
        n = _rows_per_page(first)
        pages.append(rest[:n])
        rest = rest[n:]
        first = False
    for pi, chunk in enumerate(pages):
        if pi == 0:
            y = header(c)
        else:
            c.setFont("Helvetica", 9)
            c.drawString(50, H - 50, f"{inv.supplier} - Invoice No: {inv.number} (continued)")
            y = H - 90
        y = _table(c, inv, chunk, y, cols, serial)
        if len(pages) > 1:
            c.setFont("Helvetica", 8)
            c.drawRightString(W - 50, 30, f"Page {pi + 1} of {len(pages)}")
        if pi == len(pages) - 1:
            totals(c, y - 10)
        c.showPage()


def layout_classic(c: canvas.Canvas, inv: Inv) -> None:
    def header(c):
        c.setFont("Helvetica-Bold", 16)
        c.drawString(50, H - 60, inv.supplier)
        c.setFont("Helvetica", 9)
        c.drawString(50, H - 76, inv.supplier_addr)
        c.drawString(50, H - 89, f"VAT Reg No: {sum(map(ord, inv.supplier)) * 7919 % 10**9:09d}-0101")
        c.setFont("Helvetica-Bold", 20)
        c.drawString(380, H - 60, "INVOICE")
        c.setFont("Helvetica", 10)
        c.drawString(380, H - 80, f"Invoice No: {inv.number}")
        c.drawString(380, H - 94, f"Invoice Date: {inv.date_str()}")
        if inv.po_number:
            c.drawString(380, H - 108, f"PO Number: {inv.po_number}")
        if inv.customer:
            c.setFont("Helvetica-Bold", 10)
            c.drawString(50, H - 140, "Bill To:")
            c.setFont("Helvetica", 10)
            c.drawString(50, H - 155, inv.customer)
            c.drawString(50, H - 168, "Accounts Payable Department")
        return H - 210

    def totals(c, y):
        c.setFont("Helvetica", 10)
        rows = [("Subtotal", inv.subtotal)]
        if inv.tax is not None:
            rows.append((f"VAT ({inv.tax_rate * 100:g}%)", inv.tax))
        for label, val in rows:
            c.drawString(360, y, label)
            c.drawRightString(540, y, inv.money(val))
            y -= 16
        c.setFont("Helvetica-Bold", 11)
        c.drawString(360, y, "Grand Total")
        c.drawRightString(540, y, f"{inv.currency} {inv.money(inv.total)}")
        c.setFont("Helvetica", 8)
        c.drawString(50, 60, f"Payment terms: Net 30. Due date: {inv.date_str(inv.due)}. Thank you for your business.")

    cols = [("Description", 50, "l"), ("Qty", 340, "r"), ("Unit Price", 440, "r"), ("Amount", 540, "r")]
    _paginate(c, inv, header, cols, False, totals)


def layout_modern(c: canvas.Canvas, inv: Inv) -> None:
    def header(c):
        c.setFont("Helvetica-Bold", 22)
        c.drawCentredString(W / 2, H - 55, "TAX INVOICE")
        c.setFont("Helvetica", 10)
        c.drawString(50, H - 95, f"Supplier: {inv.supplier}")
        c.drawString(50, H - 109, inv.supplier_addr)
        if inv.customer:
            c.drawString(50, H - 135, f"Customer: {inv.customer}")
        c.drawString(360, H - 95, f"Invoice #: {inv.number}")
        c.drawString(360, H - 109, f"Issue Date: {inv.date_str()}")
        c.drawString(360, H - 123, f"Currency: {inv.currency}")
        return H - 180

    def totals(c, y):
        c.setFont("Helvetica", 10)
        c.drawString(360, y, "Sub-total")
        c.drawRightString(540, y, inv.money(inv.subtotal))
        y -= 16
        if inv.tax is not None:
            c.drawString(360, y, f"VAT {inv.tax_rate * 100:g}%")
            c.drawRightString(540, y, inv.money(inv.tax))
            y -= 16
        c.setFont("Helvetica-Bold", 11)
        c.drawString(360, y, "Amount Due")
        c.drawRightString(540, y, inv.money(inv.total))

    cols = [("#", 50, "l"), ("Item", 70, "l"), ("Qty", 340, "r"), ("Rate", 440, "r"), ("Line Total", 540, "r")]
    _paginate(c, inv, header, cols, True, totals)


def layout_receipt(c: canvas.Canvas, inv: Inv) -> None:
    def header(c):
        c.setFont("Helvetica-Bold", 15)
        c.drawCentredString(W / 2, H - 55, inv.supplier.upper())
        c.setFont("Helvetica", 9)
        c.drawCentredString(W / 2, H - 70, inv.supplier_addr)
        c.setFont("Helvetica", 10)
        c.drawString(50, H - 105, f"Bill No. {inv.number}")
        c.drawString(360, H - 105, f"Date {inv.date_str()}")
        if inv.customer:
            c.drawString(50, H - 121, f"Sold To: {inv.customer}")
        return H - 165

    def totals(c, y):
        c.setFont("Helvetica", 10)
        c.drawString(330, y, "Net Amount")
        c.drawRightString(540, y, inv.money(inv.subtotal))
        y -= 16
        if inv.tax is not None:
            c.drawString(330, y, "Tax")
            c.drawRightString(540, y, inv.money(inv.tax))
            y -= 16
        c.setFont("Helvetica-Bold", 11)
        c.drawString(330, y, "Total Payable")
        c.drawRightString(540, y, f"{inv.symbol} {inv.money(inv.total)}")

    cols = [("Product", 50, "l"), ("Qty", 340, "r"), ("Price", 440, "r"), ("Amount", 540, "r")]
    _paginate(c, inv, header, cols, False, totals)


def layout_heldout(c: canvas.Canvas, inv: Inv) -> None:
    """HELD-OUT layout: written after the rule parser was frozen and never used to tune it.
    Grid-style header (labels in one row, values in the row below), different wording."""

    def header(c):
        c.setFont("Helvetica-Bold", 13)
        c.drawRightString(545, H - 50, inv.supplier)
        c.setFont("Helvetica", 9)
        c.drawRightString(545, H - 64, inv.supplier_addr)
        c.setFont("Helvetica-Bold", 24)
        c.drawString(50, H - 60, "Invoice")
        c.setFont("Helvetica-Bold", 9)
        for x, t in ((50, "Invoice Number"), (200, "Date of Issue"), (350, "Terms")):
            c.drawString(x, H - 100, t)
        c.setFont("Helvetica", 10)
        for x, t in ((50, inv.number), (200, inv.date_str()), (350, "Due on receipt")):
            c.drawString(x, H - 114, t)
        if inv.customer:
            c.setFont("Helvetica-Bold", 9)
            c.drawString(50, H - 145, "Billed To")
            c.setFont("Helvetica", 10)
            c.drawString(50, H - 159, inv.customer)
        return H - 200

    def totals(c, y):
        c.setFont("Helvetica", 10)
        rows = [("Net Total", inv.money(inv.subtotal))]
        if inv.tax is not None:
            rows.append((f"Sales Tax ({inv.tax_rate * 100:g}%)", inv.money(inv.tax)))
        rows.append((f"Balance Due ({inv.currency})", inv.money(inv.total)))
        for label, val in rows:
            c.drawString(350, y, label)
            c.drawRightString(540, y, val)
            y -= 16

    cols = [("Particulars", 50, "l"), ("Units", 340, "r"), ("Unit Cost", 440, "r"), ("Value", 540, "r")]
    _paginate(c, inv, header, cols, False, totals)


LAYOUTS = {"classic": layout_classic, "modern": layout_modern, "receipt": layout_receipt}
HELDOUT = {"heldout": layout_heldout}


def render_pdf(invoices: list[Inv], layout: str | list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for i, inv in enumerate(invoices):
        lay = layout[i % len(layout)] if isinstance(layout, list) else layout
        {**LAYOUTS, **HELDOUT}[lay](c, inv)
    c.save()
    return buf.getvalue()


# ---------------------------------------------------------------------------
# "Scanning": rasterise + degrade
# ---------------------------------------------------------------------------
def degrade(gray: np.ndarray, rng: random.Random, quality: str) -> np.ndarray:
    noise, angle, blur = {"good": (6, 0.8, 0), "fair": (14, 1.8, 1), "poor": (26, 3.0, 1)}[quality]
    img = gray.astype(np.float32)
    img += np.random.default_rng(rng.randint(0, 10**6)).normal(0, noise, img.shape)
    img = np.clip(img, 0, 255).astype(np.uint8)
    if blur:
        img = cv2.GaussianBlur(img, (3, 3), 0.9)
    h, w = img.shape
    a = rng.uniform(-angle, angle)
    m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    img = cv2.warpAffine(img, m, (w, h), borderValue=255)
    if quality == "poor":  # uneven lighting
        grad = np.tile(np.linspace(0, 40, w, dtype=np.float32), (h, 1))
        img = np.clip(img.astype(np.float32) - grad, 0, 255).astype(np.uint8)
    return img


def rasterise(pdf: bytes, dpi: int) -> list[np.ndarray]:
    doc = fitz.open(stream=pdf, filetype="pdf")
    out = []
    for page in doc:
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        out.append(np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy())
    return out


def images_to_pdf(images: list[np.ndarray]) -> bytes:
    doc = fitz.open()
    for img in images:
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        page = doc.new_page(width=W, height=H)
        page.insert_image(page.rect, stream=jpg.tobytes())
    return doc.tobytes()


# ---------------------------------------------------------------------------
# Spreadsheets
# ---------------------------------------------------------------------------
REGISTER_HEADER = ["Invoice No", "Invoice Date", "Supplier", "Customer", "Subtotal", "VAT", "Total", "Currency"]


def register_rows(invs: list[Inv]) -> list[list]:
    return [
        [i.number, i.issued, i.supplier, i.customer, float(i.subtotal), float(i.tax or 0), float(i.total), i.currency]
        for i in invs
    ]


def write_xlsx(path: Path, invs: list[Inv], with_items: bool) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Register"
    ws.append(["Accounts payable register - exported from ERP"])  # title row above the header
    ws.append([])
    ws.append(REGISTER_HEADER)
    for r in register_rows(invs):
        ws.append(r)
        ws.cell(ws.max_row, 2).number_format = "DD/MM/YYYY"
    if with_items:
        it = wb.create_sheet("Line Items")
        it.append(["Invoice No", "Description", "Qty", "Unit Price", "Amount"])
        for inv in invs:
            for li in inv.items:
                it.append([inv.number, li.description, float(li.quantity), float(li.unit_price), float(li.amount)])
    wb.save(path)


def write_xls(path: Path, invs: list[Inv]) -> None:
    import xlwt

    wb = xlwt.Workbook()
    ws = wb.add_sheet("Invoices")
    datefmt = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    for c, h in enumerate(REGISTER_HEADER):
        ws.write(0, c, h)
    for r, row in enumerate(register_rows(invs), start=1):
        for c, v in enumerate(row):
            ws.write(r, c, v, datefmt) if c == 1 else ws.write(r, c, v)
    wb.save(str(path))


def write_csv(path: Path, invs: list[Inv], delimiter: str, encoding: str) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter)
    w.writerow(["invoice_number", "date", "vendor", "client", "net amount", "tax amount", "grand total", "currency"])
    for i in invs:
        w.writerow(
            [
                i.number,
                i.issued.strftime("%d/%m/%Y"),
                i.supplier,
                i.customer,
                f"{i.subtotal:.2f}",
                f"{(i.tax or 0):.2f}",
                f"{i.total:.2f}",
                i.currency,
            ]
        )
    path.write_bytes(buf.getvalue().encode(encoding))


# ---------------------------------------------------------------------------
# Dataset assembly
# ---------------------------------------------------------------------------
@dataclass
class Sample:
    file: str
    kind: str  # digital_pdf | scanned_pdf | image | spreadsheet | multi_invoice_pdf | corrupted
    quality: str | None = None
    expect_failure: bool = False
    invoices: list[dict] = field(default_factory=list)
    expected_document_issues: list[str] = field(default_factory=list)


def build(out: Path, n: int, seed: int) -> list[Sample]:
    rng = random.Random(seed)
    np.random.seed(seed)
    out.mkdir(parents=True, exist_ok=True)
    samples: list[Sample] = []
    layouts = list(LAYOUTS)

    def save(name: str, data: bytes) -> None:
        (out / name).write_bytes(data)

    # 1) digital PDFs ---------------------------------------------------------------
    digital: list[Inv] = []
    for k in range(n):
        inv = random_invoice(rng, (2, 30) if k % 10 == 0 else (2, 7))  # every 10th is multi-page
        lay = layouts[k % 3]
        if lay == "modern" and inv.currency == "EUR":
            inv.euro_numbers = True
        if k % 9 == 4:  # missing optional data must stay null
            inv.customer = None
        if k % 11 == 6:  # no tax line printed
            inv.tax_rate = None
            inv.finalize()
        if k % 8 == 3:  # deliberately wrong total printed -> must be flagged
            inv.total = q2(inv.total + Decimal(rng.choice([10, 100, 250])))
            inv.injected_error = "TOTAL_MISMATCH"
        name = f"digital_{k:03d}_{lay}.pdf"
        save(name, render_pdf([inv], lay))
        samples.append(Sample(name, "digital_pdf", invoices=[inv.label()]))
        digital.append(inv)

    # 2) scanned PDFs + images ------------------------------------------------------------
    n_scan = max(6, n // 3)
    for k in range(n_scan):
        inv = random_invoice(rng, (2, 5))
        lay = layouts[k % 3]
        quality = ["good", "fair", "poor"][k % 3]
        pages = [degrade(p, rng, quality) for p in rasterise(render_pdf([inv], lay), dpi=200 if quality != "poor" else 150)]
        fmt = ["pdf", "jpg", "png", "tiff"][k % 4]
        name = f"scan_{k:03d}_{lay}_{quality}.{fmt}"
        if fmt == "pdf":
            save(name, images_to_pdf(pages))
            kind = "scanned_pdf"
        else:
            pil = [Image.fromarray(p) for p in pages]
            buf = io.BytesIO()
            if fmt == "tiff":
                pil[0].save(buf, format="TIFF", save_all=True, append_images=pil[1:], compression="tiff_deflate")
            else:
                pil[0].save(buf, format="JPEG" if fmt == "jpg" else "PNG", quality=75)
            save(name, buf.getvalue())
            kind = "image"
        samples.append(Sample(name, kind, quality=quality, invoices=[inv.label()]))

    # 2b) held-out layout (never used while writing the rule parser) ---------------------
    for k in range(9):
        inv = random_invoice(rng, (2, 6))
        if k < 6:
            name = f"heldout_{k:03d}.pdf"
            save(name, render_pdf([inv], "heldout"))
            samples.append(Sample(name, "heldout_pdf", invoices=[inv.label()]))
        else:
            pages = [degrade(p, rng, "fair") for p in rasterise(render_pdf([inv], "heldout"), dpi=200)]
            name = f"heldout_scan_{k:03d}.png"
            buf = io.BytesIO()
            Image.fromarray(pages[0]).save(buf, format="PNG")
            save(name, buf.getvalue())
            samples.append(Sample(name, "heldout_image", quality="fair", invoices=[inv.label()]))

    # 3) multi-invoice PDF (batch scan of several invoices in one file) -----------------------
    batch = [random_invoice(rng, (2, 5)) for _ in range(6)]
    save("batch_6_invoices.pdf", render_pdf(batch, layouts))
    samples.append(Sample("batch_6_invoices.pdf", "multi_invoice_pdf", invoices=[i.label() for i in batch]))

    # 4) spreadsheets (registers that mirror some PDFs -> cross-verification) ---------------
    reg = [random_invoice(rng, (1, 4)) for _ in range(5)]
    write_xlsx(out / "register.xlsx", reg, with_items=True)
    samples.append(Sample("register.xlsx", "spreadsheet", invoices=[i.label() for i in reg]))
    reg2 = [random_invoice(rng, (1, 3)) for _ in range(4)]
    write_xls(out / "register_legacy.xls", reg2)
    samples.append(Sample("register_legacy.xls", "spreadsheet", invoices=[{**i.label(), "line_items": []} for i in reg2]))
    reg3 = [random_invoice(rng, (1, 3)) for _ in range(4)]
    write_csv(out / "register_semicolon.csv", reg3, ";", "cp1252")
    samples.append(Sample("register_semicolon.csv", "spreadsheet", invoices=[{**i.label(), "line_items": []} for i in reg3]))

    # ERP export that should match 3 of the digital PDFs - one with a typo in the total
    erp = [digital[1], digital[2], digital[5]]
    erp_copy = [Inv(**{**asdict(e), "items": e.items}) for e in erp]
    erp_copy[2].total = q2(erp_copy[2].total + Decimal("90.00"))
    write_xlsx(out / "erp_export_crosscheck.xlsx", erp_copy, with_items=False)
    samples.append(
        Sample("erp_export_crosscheck.xlsx", "spreadsheet",
               invoices=[{**e.label(), "line_items": [], "tax": f"{(e.tax or 0):.2f}"} for e in erp_copy],
               expected_document_issues=["CROSS_VERIFIED", "CROSS_SOURCE_MISMATCH"])
    )  # fmt: skip

    # duplicate submission: a scanned copy of an already uploaded digital invoice
    dup = digital[7]
    pages = [degrade(p, rng, "good") for p in rasterise(render_pdf([dup], "classic"), dpi=200)]
    save("duplicate_scan_of_digital_007.pdf", images_to_pdf(pages))
    samples.append(
        Sample(
            "duplicate_scan_of_digital_007.pdf",
            "scanned_pdf",
            "good",
            invoices=[dup.label()],
            expected_document_issues=["DUPLICATE_INVOICE"],
        )
    )

    # 5) corrupted / invalid files -----------------------------------------------------------
    good_pdf = (out / samples[0].file).read_bytes()
    save("corrupt_truncated.pdf", good_pdf[: len(good_pdf) // 3])
    save("corrupt_random_bytes.pdf", bytes(rng.getrandbits(8) for _ in range(4096)))
    save("corrupt_broken.xlsx", b"PK\x03\x04" + bytes(rng.getrandbits(8) for _ in range(2048)))
    save("corrupt_blank_page.pdf", _blank_pdf())
    for name in ("corrupt_truncated.pdf", "corrupt_random_bytes.pdf", "corrupt_broken.xlsx", "corrupt_blank_page.pdf"):
        samples.append(Sample(name, "corrupted", expect_failure=True))

    (out / "labels.json").write_text(json.dumps([asdict(s) for s in samples], indent=2, default=str))
    return samples


def _blank_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_large_pdf(path: Path, n_invoices: int = 500, seed: int = 11) -> dict:
    """~1000-page digital PDF (each invoice is 2 pages) for throughput testing."""
    rng = random.Random(seed)
    invs = [random_invoice(rng, (23, 30)) for _ in range(n_invoices)]  # 23+ items -> 2 pages each
    data = render_pdf(invs, list(LAYOUTS))
    path.write_bytes(data)
    pages = fitz.open(stream=data, filetype="pdf").page_count
    return {"file": path.name, "invoices": n_invoices, "pages": pages, "labels": [i.label() for i in invs]}


def build_scanned_batch(path: Path, n_pages: int = 40, seed: int = 13) -> dict:
    rng = random.Random(seed)
    invs = [random_invoice(rng, (2, 6)) for _ in range(n_pages)]
    imgs = []
    for k, inv in enumerate(invs):
        imgs += [degrade(p, rng, "fair") for p in rasterise(render_pdf([inv], list(LAYOUTS)[k % 3]), dpi=200)]
    path.write_bytes(images_to_pdf(imgs))
    return {"file": path.name, "invoices": len(invs), "pages": len(imgs), "labels": [i.label() for i in invs]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/dataset")
    ap.add_argument("--n", type=int, default=45, help="number of digital PDFs")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--large", action="store_true", help="also build the 1000-page and scanned-batch benchmarks")
    a = ap.parse_args()
    out = Path(a.out)
    res = build(out, a.n, a.seed)
    print(f"wrote {len(res)} samples to {out}")
    if a.large:
        bench = out.parent / "benchmark"
        bench.mkdir(exist_ok=True)
        meta = {
            "large": build_large_pdf(bench / "large_1000_pages.pdf"),
            "scanned": build_scanned_batch(bench / "scanned_40_pages.pdf"),
        }
        (bench / "benchmark_labels.json").write_text(json.dumps(meta, indent=1, default=str))
        print("benchmark:", {k: (v["pages"], v["invoices"]) for k, v in meta.items()})
