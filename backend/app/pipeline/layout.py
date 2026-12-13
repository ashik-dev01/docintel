"""Layout-aware line reconstruction shared by the PDF text layer and OCR.

Words are grouped into visual rows by their vertical centre and joined left-to-right.
A wide horizontal gap becomes three spaces, which downstream parsers use as a
column separator. This keeps table rows ("Widget  2  10.00  20.00") and two-column
headers ("From: Acme   |   Invoice No: 42") on one line regardless of how the PDF
generator or the OCR engine ordered its text blocks."""

from __future__ import annotations

from collections.abc import Iterable
from statistics import median

Word = tuple[float, float, float, float, str]  # x0, y0, x1, y1, text

COLUMN_GAP = "   "


def words_to_text(words: Iterable[Word]) -> str:
    ws = [w for w in words if w[4].strip()]
    if not ws:
        return ""
    heights = [max(w[3] - w[1], 1.0) for w in ws]
    h_med = median(heights)
    ws.sort(key=lambda w: ((w[1] + w[3]) / 2, w[0]))

    rows: list[list[Word]] = []
    row_center: float | None = None
    for w in ws:
        c = (w[1] + w[3]) / 2
        if row_center is None or abs(c - row_center) > 0.5 * h_med:
            rows.append([w])
            row_center = c
        else:
            rows[-1].append(w)
            # running mean keeps slightly skewed rows together
            row_center = (row_center * (len(rows[-1]) - 1) + c) / len(rows[-1])

    lines: list[str] = []
    for row in rows:
        row.sort(key=lambda w: w[0])
        parts = [row[0][4]]
        for prev, cur in zip(row, row[1:], strict=False):
            gap = cur[0] - prev[2]
            parts.append(COLUMN_GAP if gap > 1.4 * h_med else " ")
            parts.append(cur[4])
        lines.append("".join(parts).strip())
    return "\n".join(lines)
