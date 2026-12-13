"use client";

/**
 * Document detail: original preview / extracted text / processing timeline on the
 * left, the invoice review workspace on the right. Polls while processing.
 */
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { InvoiceEditor } from "@/components/InvoiceEditor";
import { Empty, Progress, SeverityBadge, StatusBadge, useToast } from "@/components/ui";
import { API, api, fmtBytes, fmtDate, fmtMoney, fmtMs, type EventOut, type Invoice, type PageOut, type Results } from "@/lib/api";

type Tab = "original" | "text" | "history";

export default function DocumentPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [data, setData] = useState<Results | null>(null);
  const [selected, setSelected] = useState(0);
  const [onlyReview, setOnlyReview] = useState(false);
  const [tab, setTab] = useState<Tab>("original");
  const [viewPage, setViewPage] = useState(1);
  const [pages, setPages] = useState<PageOut[] | null>(null);
  const [events, setEvents] = useState<EventOut[]>([]);
  const [error, setError] = useState<string | null>(null);
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      setData(await api.results(id));
      setEvents(await api.history(id));
    } catch (e) {
      setError((e as Error).message);
    }
  }, [id]);

  const busy = data && (data.document.status === "queued" || data.document.status === "processing");
  useEffect(() => {
    load();
    if (!busy && data) return;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [load, busy]); // eslint-disable-line react-hooks/exhaustive-deps

  const invoices = useMemo(() => {
    const all = data?.invoices ?? [];
    return onlyReview ? all.filter((i) => i.status === "needs_review") : all;
  }, [data, onlyReview]);
  const invoice: Invoice | undefined = invoices[Math.min(selected, Math.max(invoices.length - 1, 0))];

  // keep the preview on the selected invoice's first page
  useEffect(() => {
    if (invoice?.page_from) setViewPage(invoice.page_from);
  }, [invoice?.id, invoice?.page_from]);

  // load extracted text for the selected invoice's pages
  useEffect(() => {
    if (tab !== "text" || !data) return;
    const from = invoice?.page_from ?? 1;
    const to = invoice?.page_to ?? Math.min(from + 19, data.document.page_count ?? from);
    api.pages(id, from, to).then(setPages).catch(() => setPages([]));
  }, [tab, id, data, invoice?.page_from, invoice?.page_to]);

  if (error) return <Empty>{error} — <Link href="/">back to dashboard</Link></Empty>;
  if (!data) return <Empty>Loading…</Empty>;
  const doc = data.document;
  const fileUrl = `${API}/documents/${doc.id}/file`;

  const reprocess = async () => {
    await api.reprocess(doc.id);
    toast.show("Re-processing started");
    load();
  };
  const remove = async () => {
    if (!confirm(`Delete ${doc.filename} and all extracted data?`)) return;
    await api.deleteDocument(doc.id);
    router.push("/");
  };

  // Show the corrected invoice at once, then reload so the document status badge updates too.
  const replaceInvoice = (updated: Invoice) => {
    setData((d) => (d ? { ...d, invoices: d.invoices.map((i) => (i.id === updated.id ? updated : i)) } : d));
    load();
  };

  return (
    <>
      {/* ---- Header ---- */}
      <div className="page-head">
        <div>
          <div className="small"><Link href="/">← Dashboard</Link></div>
          <h1 style={{ marginTop: 4 }}>{doc.filename}</h1>
          <div className="row page-sub">
            <StatusBadge status={doc.status} />
            <span>{doc.file_type.toUpperCase()} · {fmtBytes(doc.size_bytes)}</span>
            <span>· {doc.page_count ?? "—"} page(s)</span>
            <span>· {doc.text_method ?? "—"}{doc.ocr_confidence !== null ? ` (OCR ${Math.round(doc.ocr_confidence)}%)` : ""}</span>
            <span>· {fmtMs(doc.processing_ms)}</span>
            <span>· attempt {doc.attempts}</span>
          </div>
        </div>
        <div className="row">
          <a className="btn" href={`${API}/export?format=xlsx&document_id=${doc.id}`}>Export</a>
          <button className="btn" onClick={reprocess} disabled={!!busy}>Re-process</button>
          <button className="btn btn-danger" onClick={remove} disabled={!!busy}>Delete</button>
        </div>
      </div>

      {busy && (
        <div className="card card-pad" style={{ marginBottom: 16 }}>
          <div className="row"><b>Processing</b><span className="muted">{doc.stage?.replace("_", " ")} · {Math.round(doc.progress)}%</span></div>
          <div style={{ marginTop: 8 }}><Progress value={doc.progress} status={doc.status} /></div>
        </div>
      )}
      {doc.status === "failed" && (
        <div className="card card-pad" style={{ marginBottom: 16, borderColor: "var(--err)" }}>
          <b style={{ color: "var(--err)" }}>Processing failed.</b> {doc.error_message}
          <div className="muted small">The file was kept. Fix the source or press Re-process to try again.</div>
        </div>
      )}
      {data.document_issues.map((i) => (
        <div key={i.id} className="card issue" style={{ marginBottom: 8 }}><SeverityBadge severity={i.severity} code={i.code} /> {i.message}</div>
      ))}

      <div className="split">
        {/* ---- Left: original / text / history ---- */}
        <div className="card" style={{ position: "sticky", top: 16 }}>
          <div className="tabs">
            {(["original", "text", "history"] as Tab[]).map((t) => (
              <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
                {t === "original" ? "Original" : t === "text" ? "Extracted text" : "Processing history"}
              </button>
            ))}
          </div>
          {tab === "original" &&
            (doc.file_type === "pdf" || doc.file_type === "image" ? (
              <div>
                <div className="row card-pad" style={{ padding: "8px 14px", borderBottom: "1px solid var(--border)" }}>
                  <button className="btn btn-sm" disabled={viewPage <= 1} onClick={() => setViewPage((p) => p - 1)}>‹</button>
                  <span className="small">Page {viewPage} of {doc.page_count ?? "…"}</span>
                  <button className="btn btn-sm" disabled={!doc.page_count || viewPage >= doc.page_count} onClick={() => setViewPage((p) => p + 1)}>›</button>
                  <span className="spacer" />
                  <a className="small" href={fileUrl} target="_blank" rel="noreferrer">Open original ↗</a>
                </div>
                <div style={{ maxHeight: "78vh", overflow: "auto", background: "#eef0f5" }}>
                  {doc.page_count ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img className="preview-img" src={`${API}/documents/${doc.id}/preview/${viewPage}`} alt={`${doc.filename} page ${viewPage}`} />
                  ) : (
                    <Empty>Preview available after processing</Empty>
                  )}
                </div>
              </div>
            ) : (
              <div className="card-pad muted">
                Spreadsheet: see “Extracted text” for the parsed sheets, or <a href={fileUrl}>download the original</a>.
              </div>
            ))}
          {tab === "text" && (
            <div>
              {pages === null ? <Empty>Loading…</Empty> : pages.map((p) => (
                <div key={p.page_no}>
                  <div className="card-head" style={{ padding: "8px 14px" }}>
                    <span className="small"><b>{p.label ?? `Page ${p.page_no}`}</b> · {p.method}{p.ocr_confidence !== null ? ` · OCR ${Math.round(p.ocr_confidence)}%` : ""}</span>
                  </div>
                  <pre className="pre">{p.text || "(empty)"}</pre>
                </div>
              ))}
            </div>
          )}
          {tab === "history" && (
            <div className="card-pad">
              <ul className="timeline">
                {events.map((e, i) => (
                  <li key={i}>
                    <span className={`dot ${e.status}`} />
                    <div>
                      <b>{e.stage.replace("_", " ")}</b> <span className="muted">{e.status}</span>
                      {e.message && <div className="small muted">{e.message}</div>}
                    </div>
                    <span className="small muted">{e.duration_ms !== null ? fmtMs(e.duration_ms) : fmtDate(e.created_at)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>

        {/* ---- Right: invoices ---- */}
        <div className="stack">
          {data.invoices.length > 1 && (
            <div className="card card-pad">
              <div className="row">
                <b>{data.invoices.length} invoices in this document</b>
                <label className="small row" style={{ gap: 4 }}>
                  <input type="checkbox" checked={onlyReview} onChange={(e) => { setOnlyReview(e.target.checked); setSelected(0); }} /> only needing review
                </label>
                <span className="spacer" />
                <button className="btn btn-sm" disabled={selected <= 0} onClick={() => setSelected((s) => s - 1)}>‹</button>
                <select className="select" style={{ width: 280 }} value={selected} onChange={(e) => setSelected(Number(e.target.value))}>
                  {invoices.map((inv, i) => (
                    <option key={inv.id} value={i}>
                      {i + 1}. {inv.invoice_number ?? "—"} · {fmtMoney(inv.total, inv.currency)} {inv.status === "needs_review" ? "⚠" : ""}
                    </option>
                  ))}
                </select>
                <button className="btn btn-sm" disabled={selected >= invoices.length - 1} onClick={() => setSelected((s) => s + 1)}>›</button>
              </div>
            </div>
          )}
          {invoice ? (
            <InvoiceEditor invoice={invoice} onChanged={replaceInvoice} notify={toast.show} />
          ) : (
            <div className="card"><Empty>{busy ? "Extraction in progress…" : "No invoices found in this document."}</Empty></div>
          )}
        </div>
      </div>
      {toast.node}
    </>
  );
}
