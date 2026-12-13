"""Split a multi-page document into individual invoices.

Large batch scans (e.g. a 1000-page PDF holding hundreds of invoices) are common.
A new invoice starts on a page that carries a *different* invoice number from the
current one, or explicitly says "Page 1 of N". Pages without a number (continuation
pages, T&Cs) stay attached to the invoice before them."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..extraction.normalize import normalize_invoice_number
from ..extraction.rules import find_invoice_number
from .pdf import PageText

PAGE_X_OF_N = re.compile(r"\bpage\s+(\d+)\s*(?:of|/)\s*(\d+)\b", re.I)


@dataclass
class Segment:
    pages: list[PageText] = field(default_factory=list)
    invoice_number: str | None = None

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)

    @property
    def ref(self) -> str:
        first, last = self.pages[0].page_no, self.pages[-1].page_no
        return f"page {first}" if first == last else f"pages {first}-{last}"


def split_invoices(pages: list[PageText]) -> list[Segment]:
    segments: list[Segment] = []
    for page in pages:
        header = "\n".join(page.text.splitlines()[:25])
        number = find_invoice_number(header)
        norm = normalize_invoice_number(number)
        m = PAGE_X_OF_N.search(page.text)
        explicit_first = bool(m and m.group(1) == "1")
        explicit_continuation = bool(m and m.group(1) != "1")

        cur = segments[-1] if segments else None
        starts_new = cur is None or (
            not explicit_continuation
            and (
                (norm is not None and cur.invoice_number is not None and norm != normalize_invoice_number(cur.invoice_number))
                or (explicit_first and cur.pages)
                or (norm is not None and cur.invoice_number is None and _has_totals(cur))
            )
        )
        if starts_new:
            segments.append(Segment([page], number))
        else:
            cur.pages.append(page)
            if cur.invoice_number is None and number:
                cur.invoice_number = number
    return segments


def _has_totals(seg: Segment) -> bool:
    return bool(re.search(r"\b(grand\s*total|total\s*due|amount\s*due|total)\b", seg.text, re.I))
