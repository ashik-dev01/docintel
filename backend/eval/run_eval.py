"""End-to-end evaluation against the labelled dataset.

    python -m eval.run_eval --dataset eval/dataset --out eval/results [--benchmark]

Every file goes through the real system - REST upload -> background job -> OCR /
parsing -> extraction -> validation -> database - and the stored results are compared
with `labels.json`. Reported metrics:

  * field-level accuracy per field and per source type (digital, scanned, image, ...)
  * hallucination rate  - a value returned where the document has none
  * invoice exact-match rate (all 8 core fields correct)
  * line-item precision / recall
  * validation: recall of deliberately injected errors, false-flag rate on clean invoices
  * cross-verification and duplicate detection
  * processing time (mean / p50 / p95), success rate, failure rate, graceful-failure rate
  * optional throughput benchmark on a ~1000-page PDF and a 40-page scanned batch
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]


# ---------------------------------------------------------------------------
# Environment: isolated SQLite database + inline worker
# ---------------------------------------------------------------------------
def setup_env(workdir: Path, extractor: str) -> None:
    os.environ.update(
        DOCINTEL_DATABASE_URL=f"sqlite:///{workdir / 'eval.db'}",
        DOCINTEL_STORAGE_DIR=str(workdir / "files"),
        DOCINTEL_QUEUE_BACKEND="inline",
        DOCINTEL_INLINE_WORKERS="1",  # sequential -> clean per-document timings
        DOCINTEL_EXTRACTOR=extractor,
        DOCINTEL_ENVIRONMENT="test",
    )


# ---------------------------------------------------------------------------
# Comparison helpers
# ---------------------------------------------------------------------------
def norm(v) -> str | None:
    if v is None:
        return None
    return " ".join(str(v).lower().split())


def field_correct(field: str, got, exp) -> bool:
    if exp is None:
        return got is None
    if got is None:
        return False
    if field in ("subtotal", "tax", "total"):
        return abs(float(got) - float(exp)) < 0.011
    if field in ("supplier_name", "customer_name"):
        return SequenceMatcher(None, norm(got), norm(exp)).ratio() >= 0.9
    return norm(got) == norm(exp)


def match_items(got: list[dict], exp: list[dict]) -> tuple[int, int, int]:
    """Greedy matching on amount + description similarity -> (tp, n_pred, n_true)."""
    used: set[int] = set()
    tp = 0
    for e in exp:
        for i, g in enumerate(got):
            if i in used or g.get("amount") is None:
                continue
            if (
                abs(float(g["amount"]) - float(e["amount"])) < 0.011
                and SequenceMatcher(None, norm(g.get("description")) or "", norm(e["description"])).ratio() >= 0.8
            ):
                used.add(i)
                tp += 1
                break
    return tp, len(got), len(exp)


def pct(a: float, b: float) -> float | None:
    return round(100.0 * a / b, 2) if b else None


def percentile(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 1)


# ---------------------------------------------------------------------------
# Main evaluation
# ---------------------------------------------------------------------------
def run(dataset: Path, out: Path, extractor: str, benchmark: bool) -> dict:
    work = Path(tempfile.mkdtemp(prefix="docintel-eval-"))
    setup_env(work, extractor)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.queue import wait_inline

    labels = json.loads((dataset / "labels.json").read_text())
    # Order matters for cross-verification: originals first, then registers / copies.
    labels.sort(key=lambda s: (s["file"].startswith(("erp_", "duplicate_")), s["file"]))

    per_field = defaultdict(lambda: [0, 0])
    per_kind_field = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    halluc = [0, 0]  # predicted non-null where label is null / number of null labels
    exact = defaultdict(lambda: [0, 0])
    items_tp = items_pred = items_true = 0
    times: list[float] = []
    times_by_kind = defaultdict(list)
    seg = [0, 0]
    details: list[dict] = []
    ok_docs = failed_docs = graceful = expected_fail = 0
    injected_found = injected_total = clean_flagged = clean_total = 0
    doc_issue_checks: list[dict] = []

    with TestClient(create_app()) as client:
        t_all = time.perf_counter()
        for s in labels:
            path = dataset / s["file"]
            with path.open("rb") as fh:
                r = client.post("/api/v1/documents", files=[("files", (s["file"], fh.read()))])
            body = r.json()
            if body["rejected"]:
                # rejected at upload (e.g. invalid content) - counts as a graceful failure
                if s["expect_failure"]:
                    expected_fail += 1
                    graceful += 1
                else:
                    failed_docs += 1
                details.append({"file": s["file"], "status": "rejected", "error": body["rejected"][0]["error"]})
                continue
            doc_id = body["accepted"][0]["document_id"]
            wait_inline(timeout=600)
            res = client.get(f"/api/v1/documents/{doc_id}/results").json()
            doc = res["document"]
            if s["expect_failure"]:
                expected_fail += 1
                graceful += doc["status"] == "failed" and bool(doc["error_message"])
                details.append({"file": s["file"], "status": doc["status"], "error": doc["error_message"]})
                continue
            if doc["status"] == "failed":
                failed_docs += 1
                details.append({"file": s["file"], "status": "failed", "error": doc["error_message"]})
                continue
            ok_docs += 1
            times.append(doc["processing_ms"])
            times_by_kind[s["kind"]].append(doc["processing_ms"])

            invs = res["invoices"]
            seg[0] += len(invs) == len(s["invoices"])
            seg[1] += 1
            # pair predicted invoices with labels by invoice number, fall back to order
            by_no = {norm(i["invoice_number"]): i for i in invs}
            for k, exp in enumerate(s["invoices"]):
                got = by_no.get(norm(exp["invoice_number"])) or (invs[k] if k < len(invs) else None)
                kind = s["kind"]
                all_ok = got is not None
                errs = {}
                for f in FIELDS:
                    g = got.get(f) if got else None
                    ok = field_correct(f, g, exp[f])
                    per_field[f][0] += ok
                    per_field[f][1] += 1
                    per_kind_field[kind][f][0] += ok
                    per_kind_field[kind][f][1] += 1
                    if exp[f] is None:
                        halluc[1] += 1
                        halluc[0] += g is not None
                    if not ok:
                        all_ok = False
                        errs[f] = {"got": g, "expected": exp[f]}
                exact[kind][0] += all_ok
                exact[kind][1] += 1
                if got:
                    tp, npred, ntrue = match_items(got["line_items"], exp["line_items"])
                    items_tp, items_pred, items_true = items_tp + tp, items_pred + npred, items_true + ntrue
                    codes = {i["code"] for i in got["issues"] if i["severity"] in ("error", "warning")}
                    if exp.get("expected_issue"):
                        injected_total += 1
                        injected_found += exp["expected_issue"] in codes
                    elif kind in ("digital_pdf", "heldout_pdf"):
                        clean_total += 1
                        clean_flagged += got["status"] == "needs_review" and bool(codes - {"DUPLICATE_INVOICE"})
                if errs:
                    details.append({"file": s["file"], "invoice": exp["invoice_number"], "errors": errs})
            if s.get("expected_document_issues"):
                codes = {i["code"] for inv in invs for i in inv["issues"]}
                for code in s["expected_document_issues"]:
                    doc_issue_checks.append({"file": s["file"], "expected": code, "found": code in codes})
        wall = time.perf_counter() - t_all

        bench = run_benchmark(client, dataset.parent / "benchmark", wait_inline) if benchmark else None

    n_valid = ok_docs + failed_docs
    total_fields = sum(b for _, b in per_field.values())
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "extractor": extractor,
        "machine": {"python": platform.python_version(), "platform": platform.platform(), "cpus": os.cpu_count()},
        "dataset": {
            "files": len(labels),
            "valid_files": n_valid,
            "corrupted_files": expected_fail,
            "invoices": sum(len(s["invoices"]) for s in labels),
        },  # fmt: skip
        "success": {
            "document_success_rate_pct": pct(ok_docs, n_valid),
            "document_failure_rate_pct": pct(failed_docs, n_valid),
            "graceful_failure_rate_pct": pct(graceful, expected_fail),
            "segmentation_accuracy_pct": pct(*seg),
        },
        "accuracy": {
            "overall_field_accuracy_pct": pct(sum(a for a, _ in per_field.values()), total_fields),
            "per_field_pct": {f: pct(*v) for f, v in per_field.items()},
            "per_source_type": {
                kind: {
                    "field_accuracy_pct": pct(sum(a for a, _ in fv.values()), sum(b for _, b in fv.values())),
                    "invoice_exact_match_pct": pct(*exact[kind]),
                    "invoices": exact[kind][1],
                }
                for kind, fv in per_kind_field.items()
            },
            "hallucination_rate_pct": pct(*halluc),
            "null_labels_checked": halluc[1],
            "line_items": {
                "precision_pct": pct(items_tp, items_pred),
                "recall_pct": pct(items_tp, items_true),
                "predicted": items_pred,
                "expected": items_true,
            },  # fmt: skip
        },
        "validation": {
            "injected_error_recall_pct": pct(injected_found, injected_total),
            "injected_errors": injected_total,
            "false_flag_rate_clean_digital_pct": pct(clean_flagged, clean_total),
            "clean_digital_invoices": clean_total,
            "cross_document_checks": doc_issue_checks,
        },
        "timing": {
            "wall_clock_s": round(wall, 1),
            "per_document_ms": {
                "mean": round(statistics.mean(times), 1) if times else None,
                "p50": percentile(times, 0.5),
                "p95": percentile(times, 0.95),
                "max": max(times) if times else None,
            },  # fmt: skip
            "per_source_type_mean_ms": {k: round(statistics.mean(v), 1) for k, v in times_by_kind.items()},
        },
        "benchmark": bench,
        "errors": details,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"metrics_{extractor}.json").write_text(json.dumps(report, indent=2, default=str))
    return report


def run_benchmark(client, bench_dir: Path, wait_inline) -> dict | None:
    meta_path = bench_dir / "benchmark_labels.json"
    if not meta_path.exists():
        return None
    meta = json.loads(meta_path.read_text())
    out = {}
    for key, m in meta.items():
        data = (bench_dir / m["file"]).read_bytes()
        t0 = time.perf_counter()
        r = client.post("/api/v1/documents", files=[("files", (m["file"], data))], data={"force": "true"})
        doc_id = r.json()["accepted"][0]["document_id"]
        wait_inline(timeout=3600)
        wall = time.perf_counter() - t0
        res = client.get(f"/api/v1/documents/{doc_id}/results").json()
        invs = res["invoices"]
        labels = {norm(lab["invoice_number"]): lab for lab in m["labels"]}
        correct_totals = sum(
            1
            for i in invs
            if norm(i["invoice_number"]) in labels
            and field_correct("total", i["total"], labels[norm(i["invoice_number"])]["total"])
        )
        hist = client.get(f"/api/v1/documents/{doc_id}/history").json()
        stage_ms = {e["stage"]: e["duration_ms"] for e in hist if e["status"] == "completed" and e["stage"] != "pipeline"}
        out[key] = {
            "file": m["file"], "pages": m["pages"], "expected_invoices": m["invoices"],
            "detected_invoices": len(invs), "totals_correct": correct_totals,
            "status": res["document"]["status"], "wall_clock_s": round(wall, 2),
            "pages_per_second": round(m["pages"] / wall, 2), "stage_ms": stage_ms,
        }  # fmt: skip
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="eval/dataset")
    ap.add_argument("--out", default="eval/results")
    ap.add_argument("--extractor", default="rules", choices=["rules", "llm", "hybrid"])
    ap.add_argument("--benchmark", action="store_true")
    a = ap.parse_args()
    rep = run(Path(a.dataset), Path(a.out), a.extractor, a.benchmark)
    print(json.dumps({k: rep[k] for k in ("success", "accuracy", "validation", "timing", "benchmark")}, indent=2, default=str))
