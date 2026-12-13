# Walkthrough Video Script (8–10 minutes)

Recording setup:
- screen recorder such as OBS Studio or the Windows Game Bar (`Win + Alt + R`)
- 1080p
- microphone on

Before recording:
1. Start the stack.
2. Generate the sample files: `python -m eval.generate_dataset --out eval/dataset --large`.
3. Clear old data: delete `backend/data/`, or run `docker compose down -v`.

Upload the files in the order given below. That order makes the duplicate and
cross-verification checks fire on camera.

---

### 0:00 – 0:40 · Introduction
> "Hi, I'm Ashik. This is DocIntel, my solution for the AI-Powered Document Intelligence
> task. It ingests PDFs, scans, photos, Excel and CSV files, extracts invoice data with OCR
> and AI, validates it, cross-verifies documents against each other, and makes everything
> searchable through a REST API and this web interface."

Show the README for 5 seconds: the architecture diagram and the measured-results table.

### 0:40 – 2:30 · Upload and processing (Tasks 1 and 4)
1. Dashboard → **Fields to extract**: point out that the 8 core fields are always on, then
   click **Due Date** and **PO Number**, and type a custom field **"Payment terms"**.
   > "Different departments need different data, so users can pick extra fields or add their
   > own labels and save them as a profile. If a label isn't in the document, the value
   > stays empty. The system never guesses."
2. Drag in together: `digital_000_classic.pdf`, `digital_003_classic.pdf` (wrong total),
   `scan_000_classic_good.pdf`, `scan_001_modern_fair.jpg`, a `.tiff` scan,
   `batch_6_invoices.pdf`, `register.xlsx`, `register_semicolon.csv`, `corrupt_truncated.pdf`,
   `corrupt_random_bytes.pdf`.
3. Show the toast: the random-bytes file is **rejected at upload** (type is checked by content).
4. Show the live progress bars.
   > "OCR and AI run in background workers on Redis; the API returns immediately with job IDs."
5. Show the failed truncated PDF: clear error message, nothing crashed, **Retry failed** button.

### 2:30 – 4:30 · Results and manual correction (Tasks 2, 3, 6)
1. Open `batch_6_invoices.pdf`.
   > "One file, six invoices, split automatically."
   Use the invoice selector; the preview jumps to that invoice's page.
2. Point out the **confidence bars** and the **evidence** snippet under each field.
   > "Every value shows where in the document it came from."
3. Open the **Extracted text** and **Processing history** tabs (stage timings).
4. Open `digital_003_classic.pdf` → validation shows **Total mismatch: subtotal + tax =
   14,970.49 but total is 15,220.49**.
5. Click **Approve** → it is refused while errors remain.
6. Correct the total to the right value → **Save corrections**. It re-validates instantly,
   the status becomes **Corrected**, and the change appears in the **Correction history**
   with who and when. Now **Approve**.

### 4:30 – 5:45 · Cross-verification (scenario: PDF↔PDF, PDF↔Excel)
1. Upload `digital_007_modern.pdf`, then `duplicate_scan_of_digital_007.pdf`.
   **Review queue** → both are flagged **Duplicate invoice**.
2. Upload `digital_001_modern.pdf`, `digital_002_receipt.pdf`, `digital_005_receipt.pdf`,
   then `erp_export_crosscheck.xlsx`. Open `digital_005_receipt.pdf` →
   **Cross-verification** table: **Mismatch, total 6,101.78 vs 6,191.78**.
   Open `digital_001` → **Values match** against the Excel register.

### 5:45 – 6:45 · Search (Task 5)
1. Search: type an invoice number → **keyword** hit.
2. `laptops and office equipment` in **Semantic** mode.
3. **Hybrid** search with filters: supplier "Acme", min total 10,000, date range.

### 6:45 – 7:30 · API and export
1. Open `http://localhost:8000/docs`, the Swagger page listing all endpoints.
   Run `GET /documents/{id}/results` once.
2. Dashboard → **Export Excel** → open the file: an Invoices sheet and a Line items sheet, ready for ERP import.

### 7:30 – 9:00 · Tests, evaluation, design
1. Terminal: `pytest` → **79 passed**.
2. Open `docs/EVALUATION_REPORT.md` and read these lines:
   - 99.86 % field accuracy
   - 0 % hallucination
   - 6 of 6 wrong totals caught with 0 false flags
   - 1,000-page PDF in 5.6 s with 500 of 500 invoices
   - 100 % graceful failure handling
3. Be honest:
   > "The dataset is synthetic; I added a layout the parser had never seen, and I report
   > that its first run got 0 of 6 totals right before a general fix. LLM mode is
   > implemented and tested with mocks; I didn't have an API key during the build, so I
   > didn't claim an LLM accuracy number."
4. Close with the design choices:
   - Python for OCR
   - PostgreSQL + pgvector as one store
   - Redis workers that scale horizontally
   - rules + LLM + hybrid with grounding
   - security measures

> "Thank you. The repository, README and evaluation report have everything needed to run and verify this."
