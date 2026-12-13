# DocIntel: AI-Powered Document Intelligence System

DocIntel processes invoices, receipts and registers from **PDF (digital and scanned),
JPG, PNG, TIFF, XLSX, XLS and CSV** files. It:

- extracts structured invoice data with OCR and AI
- **validates** the numbers
- **cross-verifies** each invoice against other documents (PDF↔PDF duplicates, PDF↔Excel registers)
- flags uncertain records for a human reviewer
- makes everything searchable through a REST API and a web UI.

![Architecture](docs/images/architecture.png)

| Measured result (synthetic labelled set, 79 files / 92 invoices) | Value |
|---|---:|
| Field accuracy (8 core fields) | **99.86 %** |
| Hallucinated values | **0 %** |
| Wrong totals detected / false flags | **6 of 6 / 0 of 45** |
| 1,000-page PDF (500 invoices) | **5.6 s**, 500/500 invoices and totals correct |
| Document success rate / corrupted files handled gracefully | **100 % / 100 %** |
| Automated tests (SQLite **and** PostgreSQL) | **79 / 79 passing** |

Full method, per-source numbers and error analysis: **[docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md)**

| Dashboard & upload with field picker | Document review | Review queue |
|---|---|---|
| ![](docs/images/ui-dashboard.png) | ![](docs/images/ui-document-review.png) | ![](docs/images/ui-review-queue.png) |

---

## Contents
1. [Features](#1-features)
2. [Quick start (Docker)](#2-quick-start-docker)
3. [Local development](#3-local-development-without-docker)
4. [How it works](#4-how-it-works)
5. [API](#5-api)
6. [Database schema](#6-database-schema)
7. [Design decisions](#7-design-decisions)
8. [Performance, scalability, reliability, security](#8-performance-scalability-reliability-security)
9. [Testing and evaluation](#9-testing-and-evaluation)
10. [Project structure](#10-project-structure)
11. [Limitations and next steps](#11-limitations-and-next-steps)
12. [AI-assisted development disclosure](#12-ai-assisted-development)

---

## 1. Features

### Assignment scope

| Task | What is implemented |
|---|---|
| **1. Document processing** | Upload many files at once. File type is detected from the **content (magic bytes)**, not the extension. Digital PDF text is read with PyMuPDF. Scanned pages and photos go through **OpenCV clean-up** (deskew, denoise, adaptive threshold, orientation) and then **Tesseract** OCR in a per-page process pool. Multi-page PDFs and multi-frame TIFFs are supported. XLSX/XLS/CSV files are parsed with all sheets, header-row detection, encoding and delimiter sniffing. Corrupted, encrypted, blank and oversized files are handled. |
| **2. AI extraction** | Invoice number, date, supplier, customer, subtotal, tax, total, currency and line items are returned as JSON with a **confidence score and a source snippet (evidence)** for each field. Three engines: `rules` (offline, deterministic), `llm` (Claude or OpenAI with a forced structured output schema) and `hybrid` (both, cross-checked field by field). **A missing value stays `null`**, and every LLM value must be found in the document text or it is removed (*grounding*). |
| **3. Validation** | Missing fields, invalid or negative numbers, subtotal + tax ≠ total, line items ≠ subtotal, qty × price ≠ amount, unusual tax rate, future or old dates, due date before issue date, low confidence, poor scan quality, duplicates and cross-document mismatches. Each issue is an error, a warning or an info note. Invoices with errors or warnings go to the **review queue**. |
| **4. Backend API** | FastAPI endpoints for upload, status, results, pages, preview, history, **manual corrections** (audited and re-validated), approval, **reprocessing (single or all failed)**, search, export, profiles and health. OCR and AI run in **background jobs** (Redis + RQ, with retries and back-off). |
| **5. Database & search** | PostgreSQL holds metadata, page text, invoices, line items, validation issues, corrections (audit trail), processing events (history) and search chunks. **Keyword search** uses field filters plus a GIN full-text index. **Semantic search** uses **pgvector** HNSW embeddings. **Hybrid** search fuses both with Reciprocal Rank Fusion. |
| **6. Frontend** | Next.js 15 + TypeScript. Pages: dashboard with KPIs, multi-file drag-and-drop upload, live progress, a document page (preview, extracted text, processing timeline, editable fields and line items, validation, cross-verification, correction history), review queue, and search with filters. |
| **7. Testing & evaluation** | 79 automated tests covering processing, OCR, spreadsheets, extraction, LLM (mocked), validation, API and failure cases. They run on SQLite and on PostgreSQL. A labelled dataset generator and an evaluation script report **measured** accuracy, speed, success rate and failure rate. |

### Beyond the brief

- **Configurable extraction (Field picker and Extraction Profiles).** Users choose
  optional fields (due date, PO number, supplier/customer VAT-BIN-Tax ID, payment terms,
  bank account/IBAN, SWIFT, discount, shipping) or type any **custom label**
  (e.g. "Container No", "LC Number"). These selections can be saved as reusable profiles.
  Custom fields work with the offline parser too: the parser looks for the label in the
  document, and if the label is not there the value is `null`.
- **Cross-document verification** (from the scenario: "pdf-pdf cross verification,
  pdf-excel cross verification"). Invoices are matched by normalised invoice number and
  supplier. The same source type gives a *duplicate*; a different source type gives
  *cross-verified* or *mismatch*, with a field-level diff shown in the UI.
- **Anti-hallucination grounding.** Every AI value is checked against the source text
  before it is stored.
- **Large batch PDFs.** A 1,000-page file with hundreds of invoices is split
  automatically into individual invoices.
- **Export** to Excel, CSV or JSON, ready for import into an ERP.
- **Server-side page preview.** The same preview works in every browser, including TIFF,
  and jumps to the selected invoice's page.

---

## 2. Quick start (Docker)

Requires Docker Desktop (Windows / macOS) or Docker Engine (Linux).

```bash
git clone <this-repo> docintel && cd docintel
cp .env.example .env          # optional: add an LLM key, change passwords
docker compose up --build
```

| | URL |
|---|---|
| Web UI | http://localhost:3000 |
| API docs (Swagger) | http://localhost:8000/docs |
| Health | http://localhost:8000/api/v1/health |

Services: `postgres` (pgvector), `redis`, `api`, `worker` (×2), `web`.
Scale OCR throughput with `docker compose up --scale worker=6`.

To use AI extraction, set the following in `.env` and restart:

```
DOCINTEL_EXTRACTOR=hybrid
DOCINTEL_LLM_API_KEY=...
```

Without a key the system runs fully offline with the `rules` extractor.

---

## 3. Local development (without Docker)

Prerequisites: Python ≥ 3.11, Node ≥ 20, and Tesseract OCR.

- Windows: [UB Mannheim installer](https://github.com/UB-Mannheim/tesseract/wiki). Add it to `PATH`.
- macOS: `brew install tesseract`
- Debian/Ubuntu: `apt install tesseract-ocr`

```bash
# backend - SQLite + in-process queue, no Redis/PostgreSQL needed
cd backend
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000

# frontend (second terminal)
cd frontend
npm install
npm run dev                                            # http://localhost:3000
```

Sample files to try: `python -m eval.generate_dataset --out eval/dataset` creates about
80 invoices in every supported format, including scans, Excel registers and broken files.

### Configuration (environment variables, prefix `DOCINTEL_`)

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/docintel.db` | `postgresql+psycopg://…` in production |
| `PGVECTOR` | `false` | use the pgvector column + HNSW index |
| `QUEUE_BACKEND` | `inline` | `rq` for Redis workers |
| `EXTRACTOR` | `rules` | `rules` / `llm` / `hybrid` |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` | `anthropic`, `claude-sonnet-5-5`, – | LLM settings |
| `EMBEDDING_PROVIDER` | `hash` | `openai` for neural embeddings |
| `API_KEY` | – | when set, every API call needs `X-API-Key` |
| `MAX_UPLOAD_MB`, `MAX_PDF_PAGES` | `200`, `3000` | input limits |
| `OCR_WORKERS`, `OCR_DPI`, `OCR_LANGUAGES` | cores, `300`, `eng` | OCR tuning (`eng+ben` for Bangla) |
| `DATE_ORDER` | `DMY` | how ambiguous dates such as 04/05/2024 are read |

---

## 4. How it works

```
upload ─► detect type (magic bytes) ─► store (sha256) ─► enqueue ─► worker:
  1  text      PDF text layer │ OCR (deskew/denoise/threshold → Tesseract) │ spreadsheet parser
  2  split     one file → many invoices (invoice number changes / "Page 1 of N")
  3  extract   rules │ LLM (structured output) │ hybrid  → grounding → confidence + evidence
  4  validate  completeness · arithmetic · line items · dates · confidence · duplicates · PDF↔Excel
  5  index     invoice cards + page chunks → embeddings
  ─► status: completed │ needs_review │ failed   (every stage logged with timings)
```

- **OCR quality strategy.** The page is OCR'd once on a cleaned grayscale image. If the
  mean word confidence is low, two heavier variants are tried (denoise + adaptive
  threshold, sharpen + Otsu) and the best result is kept. Pages that are still poor are
  flagged `LOW_OCR_QUALITY` instead of being trusted.
- **Layout reconstruction.** Words from the PDF text layer and from OCR are rebuilt into
  visual rows. Large gaps are kept as column separators, so tables and two-column headers
  parse the same way whatever produced the text.
- **Spreadsheets** are parsed deterministically, not with an LLM. Column names are mapped
  through a synonym dictionary, rows are grouped by invoice number, and invoice and
  line-item sheets are merged. Spreadsheets without a recognisable table go through the
  text extractor.

---

## 5. API

Interactive documentation is at `/docs`. All routes are under `/api/v1`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/documents` | upload 1–50 files (`files[]`, optional `fields`, `custom_fields`, `profile_id`, `force`) → 202 + job ids |
| `GET` | `/documents` | list / filter documents |
| `GET` | `/documents/{id}/status` | lightweight status + progress for polling |
| `GET` | `/documents/{id}/results` | invoices, line items, confidence, evidence, validation issues |
| `GET` | `/documents/{id}/pages` | extracted text per page / sheet |
| `GET` | `/documents/{id}/preview/{page}` | rendered page image (PNG) |
| `GET` | `/documents/{id}/history` | processing timeline with stage durations |
| `GET` | `/documents/{id}/file` | original file |
| `POST` | `/documents/{id}/reprocess` | re-run one document |
| `POST` | `/documents/reprocess-failed` | re-queue every failed job |
| `DELETE` | `/documents/{id}` | delete document and results |
| `GET` | `/invoices?status=needs_review&issue_code=…` | review queue |
| `PATCH` | `/invoices/{id}` | manual correction (fields, line items, extra fields); audited and re-validated |
| `POST` | `/invoices/{id}/approve` | reviewer sign-off (409 while errors remain unless `force=true`) |
| `GET` | `/invoices/{id}/matches` | cross-verification report |
| `GET` | `/search?q=&mode=keyword\|semantic\|hybrid&supplier=&date_from=&min_total=…` | search |
| `GET` | `/export?format=csv\|xlsx\|json` | export for ERP import |
| `GET/POST/DELETE` | `/fields`, `/profiles` | field catalog and extraction profiles |
| `GET` | `/stats`, `/health` | dashboard counters, liveness/readiness |

Example:

```bash
curl -F files=@invoice.pdf -F files=@register.xlsx -F fields=due_date,po_number \
     -F 'custom_fields=["Container No"]' http://localhost:8000/api/v1/documents
curl http://localhost:8000/api/v1/documents/<id>/results
```

---

## 6. Database schema

![ER diagram](docs/images/er-diagram.png)

Full DDL: [docs/schema.sql](docs/schema.sql).

- Money is stored as `NUMERIC(18,4)` and handled as `Decimal` from end to end (no float rounding).
- `invoice_number_norm` is indexed and powers duplicate and cross-verification lookups.
- `document_pages.text` has a GIN full-text index; `chunks.embedding` is `vector(384)` with an HNSW index.
- `corrections` is an append-only audit trail; `processing_events` is the per-document history.

---

## 7. Design decisions

| Decision | Why |
|---|---|
| **Python / FastAPI backend** (instead of NestJS) | OCR, PDF and spreadsheet tooling (Tesseract, OpenCV, PyMuPDF, pandas) is native to Python. One language for the API and the workers avoids a cross-service hop on every page. FastAPI adds typed schemas and OpenAPI docs for free. |
| **Next.js + TypeScript frontend with a BFF proxy** | Typed UI. The browser only talks to Next.js, so the API key stays server-side and there is no CORS surface. |
| **PostgreSQL + pgvector** (instead of a separate vector DB) | One transactional store for metadata, results, audit trail **and** vectors. Filters and vector search run in the same query. Fewer moving parts. |
| **Redis + RQ** (BullMQ equivalent for Python) | Durable jobs, retries with back-off, horizontal workers. An `inline` mode keeps local development and tests dependency-free. |
| **Rules + LLM + hybrid** | Rules are free, fast and deterministic, and work offline. An LLM generalises to unseen layouts. Hybrid mode cross-checks the two and flags disagreements, which turns model uncertainty into a review signal. |
| **Grounding instead of trusting the LLM** | The brief says "without inventing values". Every LLM value must appear in the document text or it is dropped. |
| **Deterministic spreadsheet parsing** | Structured data does not need an LLM: it is exact, free and cannot hallucinate. |
| **Per-page OCR fallback** | Mixed PDFs (digital pages plus scanned attachments) are common. Only pages without a usable text layer are OCR'd. |
| **Hash embeddings by default** | The system and its tests work with no network or API key. `EMBEDDING_PROVIDER=openai` switches to neural embeddings with the same vector size. |

---

## 8. Performance, scalability, reliability, security

**Performance.** A digital page takes about 1 ms of text extraction. A 1,000-page PDF is
processed end to end in about 5.6 s. OCR runs in a process pool on bounded batches, so
memory stays flat on large scans. Progress writes are throttled.

**Scalability.**
- API and workers are stateless; add workers with `--scale worker=N`.
- Files are content-addressed, and storage is behind a small interface (S3/R2-ready).
- Vector search uses an HNSW index.
- Documents are split into invoices, so a huge file becomes many small extraction calls; LLM calls run concurrently.

**Reliability.**
- Each stage runs in its own short transaction and is logged with timings.
- Permanent errors (corrupted or unsupported files) fail fast with a clear message.
- Transient errors are retried by the queue.
- A failed job can be re-run one at a time or all together.
- An LLM outage falls back to the rule-based extractor instead of failing the job.
- Health checks are defined in Docker Compose.

**Security.**
- File type is checked by magic bytes against an allowlist.
- Size, page, row and file-count limits are enforced, along with decompression-bomb guards.
- Filenames are sanitised and files are stored under a hash name, so path traversal is impossible.
- Optional API key, compared in constant time.
- The API key is held by the BFF and never reaches the browser.
- Strict CORS and security headers.
- All queries go through the ORM, with no SQL string building from user input.
- Containers run as non-root users.
- Secrets come only from environment variables (`.env` is git-ignored).

---

## 9. Testing and evaluation

```bash
cd backend
pytest                                      # 79 tests, about 15 s, no external services
TEST_DATABASE_URL=postgresql+psycopg://user@host/db pytest   # same suite on PostgreSQL
ruff check app tests eval                   # lint
python -m eval.run_eval --benchmark         # accuracy / speed / success-rate report
```

| Test file | Covers |
|---|---|
| `test_detect_normalize.py` | magic-byte detection, rejected files, money/date/currency parsing |
| `test_extraction.py` | rule extraction, null-not-guess, optional/custom fields, multi-invoice splitting, EU numbers |
| `test_ocr_spreadsheet.py` | scanned PDF and photo OCR, deskew, multi-page TIFF, XLSX multi-sheet merge, XLS, CP-1252 CSV, corrupted workbooks/PDFs |
| `test_llm.py` | structured output, **hallucination removal**, extra fields, retry on 429, non-retryable errors, fallback, hybrid merge |
| `test_validation.py` | every validation rule incl. tolerance, discount/shipping |
| `test_api.py` | upload → results end to end, dedup, profiles, correction + audit + re-validation, approval, review queue, PDF↔Excel and duplicate detection, keyword/semantic/hybrid search, export, corrupted files, reprocess-failed, API key, size limit, path traversal, security headers |

Recorded results: [docs/test-results/](docs/test-results/): JUnit XML and logs for SQLite and PostgreSQL.

---

## 10. Project structure

```
backend/
  app/
    main.py              FastAPI app, middleware (request id, security headers)
    config.py            all settings (env vars)
    models.py, db.py     SQLAlchemy models / engine
    schemas.py           API contract (Pydantic)
    queue.py, worker.py  Redis/RQ or inline background jobs
    storage.py           content-addressed file store
    api/                 documents · invoices · search · meta (fields, profiles, stats, health)
    pipeline/            detect · pdf · ocr · layout · spreadsheet · segment · orchestrator
    extraction/          fields (catalog) · rules · llm · prompts · grounding · normalize · engine
    validation/          rules · reconcile (duplicates, cross-verification) · service
    search/              embeddings · index · service (keyword / semantic / hybrid)
  tests/                 pytest suite
  eval/                  dataset generator · evaluation runner · results
frontend/
  src/app/               dashboard · documents/[id] · review · search · api proxy
  src/components/        UploadPanel (field picker) · InvoiceEditor · Sidebar · ui
docs/                    architecture · ER diagram · schema.sql · evaluation · prompts · disclosure
docker-compose.yml
```

---

## 11. Limitations and next steps

- **Evaluation data is synthetic.** The same scripts accept real labelled invoices, which is the next step.
- **LLM and hybrid accuracy and cost were not measured** (no API key in the build environment). The code path is unit-tested with mocks, and the evaluation command for it is ready.
- **pgvector and Docker Compose.** The pgvector HNSW path and the Compose stack follow standard
  configuration but could not be executed in the build sandbox (no Docker daemon there).
  The same code and tests were verified on PostgreSQL 16 using the in-process vector
  ranking fallback.
- **Next steps:**
  - auth with roles (reviewer / approver)
  - per-supplier layout learning from corrections
  - table-structure models (e.g. Table Transformer) for complex line items
  - Bangla OCR (`OCR_LANGUAGES=eng+ben`)
  - S3 storage
  - Alembic migrations
  - OpenTelemetry tracing

---

## 12. AI-assisted development

AI assistance was used in building this project, as the brief permits. What was
AI-assisted, what I checked myself, and the prompts used **inside** the product are
described in **[docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md)** and
**[docs/AI_PROMPTS.md](docs/AI_PROMPTS.md)**.
