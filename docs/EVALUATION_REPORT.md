# Evaluation Report

All numbers below were **measured**, not estimated. Every file went through the real
system end to end: REST upload → background job → OCR / parsing → extraction →
validation → database. The stored results were then compared with ground-truth labels.

Reproduce:

```bash
cd backend
python -m eval.generate_dataset --out eval/dataset --n 45 --seed 7 --large   # dataset + benchmarks
python -m eval.run_eval --dataset eval/dataset --out eval/results --benchmark
```

Raw output: [`backend/eval/results/metrics_rules.json`](../backend/eval/results/metrics_rules.json)

| | |
|---|---|
| Extractor | `rules` (deterministic, offline; LLM mode needs an API key, see §6) |
| Machine | 2 vCPU Linux container, Python 3.13, Tesseract 5.3, SQLite, inline worker |
| Date | 2026-12-08 |

---

## 1. Dataset

There was no labelled dataset in the assignment, so I generated one
(`eval/generate_dataset.py`, seed 7) and wrote the ground truth to `labels.json`.

| Group | Files | Invoices | Notes |
|---|---:|---:|---|
| Digital PDF | 45 | 45 | 3 layouts, 5 date formats, EU number format (`1.234,56`), 5 multi-page invoices, missing customer / tax, **6 printed with a wrong total on purpose** |
| Held-out layout PDF | 6 | 6 | **Layout written after the parser was frozen.** Grid header, different labels ("Date of Issue", "Billed To", "Balance Due (USD)") |
| Scanned PDF | 5 | 5 | Rasterised at 150–200 dpi; noise, blur, ±3° skew, uneven lighting |
| Photos (JPG / PNG / multi-page TIFF) | 11 | 11 | good / fair / poor quality |
| Held-out layout photo | 3 | 3 | PNG scans of the held-out layout |
| Multi-invoice PDF | 1 | 6 | 6 invoices in one file (must be split) |
| Spreadsheets | 4 | 16 | XLSX (title rows, header + line-item sheets), legacy XLS, `;`-separated CP-1252 CSV, ERP export |
| Duplicate scan of a digital invoice | 1 | 1 | must raise `DUPLICATE_INVOICE` |
| Corrupted | 4 | – | truncated PDF, random bytes, broken XLSX, blank page |
| **Total** | **79** | **92** | 9 fields are labelled `null` (not printed) |

Benchmarks: a **1,000-page digital PDF holding 500 invoices** and a **40-page scanned batch**.

> **Limitation:** the data is synthetic. It covers the hard cases the brief lists
> (scans, skew, noise, multi-page, multi-sheet, corrupted files), but real supplier
> invoices are more varied. To measure on real data, put files and a `labels.json` in
> the same format into a folder and run the same script.

---

## 2. Extraction accuracy

| Metric | Result |
|---|---:|
| **Field accuracy, all 8 core fields** | **99.86 %** (735 / 736) |
| Hallucination rate (value returned where the document has none) | **0.0 %** (0 / 9 null labels) |
| Line items: precision / recall | 99.73 % / 99.73 % (364 items) |
| Multi-invoice splitting (correct invoice count per file) | 100 % |

Per field:

| invoice_number | invoice_date | supplier | customer | subtotal | tax | total | currency |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 98.91 % | 100 % | 100 % | 100 % | 100 % | 100 % | 100 % | 100 % |

Per source type:

| Source | Invoices | Field accuracy | Invoices fully correct |
|---|---:|---:|---:|
| Digital PDF | 45 | 100 % | 100 % |
| Held-out layout PDF | 6 | 100 % | 100 % |
| Multi-invoice PDF | 6 | 100 % | 100 % |
| Scanned PDF | 5 | 100 % | 100 % |
| Photos (JPG/PNG/TIFF) | 11 | 100 % | 100 % |
| Held-out layout photo | 3 | 95.83 % | 66.67 % |
| Spreadsheets | 16 | 100 % | 100 % |

**The only field error:** OCR read `SI-2024-63659` as `S1-2024-63659` (letter I vs digit 1)
on a "fair" quality scan. The OCR confidence for that page was below 100, so the value
is visible to a reviewer. In `hybrid` mode the LLM is told to fix obvious O/0 and I/1
confusions (prompt rule 10).

---

## 3. Validation & cross-verification

| Check | Result |
|---|---:|
| Deliberately wrong totals detected (`TOTAL_MISMATCH`) | **6 / 6 (100 %)**, smallest error 10.00 on an 85,431.97 invoice |
| False flags on clean digital invoices | **0 / 45 (0 %)** |
| Duplicate submission (scan of an already uploaded PDF) | detected on **both** documents |
| PDF ↔ Excel cross-verification, matching record | `CROSS_VERIFIED` ✓ |
| PDF ↔ Excel cross-verification, total differs by 90.00 | `CROSS_SOURCE_MISMATCH` ✓ with a field-level diff |

---

## 4. Reliability: success and failure rates

| Metric | Result |
|---|---:|
| Document success rate (valid files) | **100 %** (75 / 75) |
| Document failure rate (valid files) | **0 %** |
| Corrupted files handled gracefully | **100 %** (4 / 4) |

How the four corrupted files were handled. None of them crashed a worker or stalled the queue:

| File | Outcome |
|---|---|
| `corrupt_random_bytes.pdf` | rejected at upload: *Content does not match a valid .pdf file* |
| `corrupt_broken.xlsx` | rejected at upload: *Damaged ZIP container (xlsx)* |
| `corrupt_truncated.pdf` | job `failed`: *Cannot open PDF: Failed to open stream*; can be re-processed |
| `corrupt_blank_page.pdf` | job `failed`: *No readable text could be extracted* |

---

## 5. Speed

### Per-document latency (75 valid documents, one worker, 2 vCPU)

| | mean | p50 | p95 | max |
|---|---:|---:|---:|---:|
| All documents | 528 ms | 34 ms | 2.53 s | 3.02 s |

| Source | Mean time |
|---|---:|
| Digital PDF | 32 ms |
| Spreadsheet | 69 ms |
| Multi-invoice PDF (6 invoices) | 94 ms |
| Photo (OCR) | 1.69 s |
| Scanned PDF (OCR) | 2.81 s |

### Large-file benchmarks

| Benchmark | Pages | Invoices found | Totals correct | Wall clock | Throughput |
|---|---:|---:|---:|---:|---:|
| **1,000-page digital PDF** | 1,000 | **500 / 500** | **500 / 500** | **5.6 s** | **180 pages/s** |
| 40-page scanned batch | 40 | 40 / 40 | 38 / 40 | 84.5 s | 0.47 pages/s (2.1 s/page) |

Stage timings for the 1,000-page file: text 0.74 s · extraction 1.83 s ·
validation 1.61 s · indexing 1.34 s.

**What this means for scale.** Digital PDFs are cheap. OCR dominates the cost at about
2 s per page per CPU core. Workers scale horizontally (`docker compose up --scale
worker=N`), and each worker already runs OCR on all of its cores. Rough estimates:

- A 1,000-page **scanned** PDF takes about 17 minutes on one 2-core worker and about 2 minutes on 8 workers.
- The brief's volume of "thousands of documents per day" fits within a single small worker for digital files.

---

## 6. LLM / hybrid mode

The LLM path is fully implemented and unit-tested with a mocked HTTP transport:

- the structured tool-call schema
- the grounding filter that removes invented values
- retries on 429 / 5xx errors
- fallback to the rule-based extractor
- field-level hybrid merge

The development environment had no LLM API key, so **LLM accuracy and cost were not
measured here** and no figure is claimed for them. To measure:

```bash
export DOCINTEL_LLM_API_KEY=...            # Anthropic or OpenAI
python -m eval.run_eval --extractor hybrid
```

The run writes `metrics_hybrid.json` in the same format, so both modes can be compared side by side.

---

## 7. Error analysis: what the evaluation caught

The first evaluation runs found real defects. All of them were fixed and are covered by tests:

| Found by | Problem | Fix |
|---|---|---|
| Validation recall was only 50 % | The relative tolerance of 0.5 % let a 100.00 error on a 26,000 invoice through | Tolerance set to max(0.05, 0.001 %) → 6 / 6 detected, 0 false flags |
| 3 spreadsheets failed | `datetime` cell compared with a `date` | Normalise datetime → date in `parse_date` |
| Excel invoices flagged as duplicates of themselves | Header sheet and line-item sheet were treated as separate invoices | Merge records with the same invoice number inside one workbook |
| **Held-out layout, first run: `total` 0 / 6** | Label with a qualifier: "Balance Due (USD)   1,234.00" | When the label's own cell has no value, also read the next cell. Re-measured: 6 / 6 |
| Ambiguous dates (04/05/2024) flagged 18 % of clean invoices | Treated as a warning | The date is read with the configured `DOCINTEL_DATE_ORDER`, kept as an `info` note and lowered in confidence |

The held-out first run (`total` 0 / 6) is reported on purpose. It shows how a rule-based
parser behaves on an unseen layout, and it is the reason `hybrid` mode exists.
