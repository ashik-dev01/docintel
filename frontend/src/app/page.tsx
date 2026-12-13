"use client";

/**
 * Dashboard: KPIs, upload panel and the live document list. The list polls every
 * 2 s while anything is queued/processing, and every 10 s otherwise.
 */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { UploadPanel } from "@/components/UploadPanel";
import { Empty, Progress, StatusBadge, useToast } from "@/components/ui";
import { API, api, fmtBytes, fmtDate, fmtMs, type DocumentOut, type Stats } from "@/lib/api";

const TYPE_LABEL: Record<string, string> = { pdf: "PDF", image: "Image", xlsx: "Excel", xls: "Excel 97", csv: "CSV" };

export default function Dashboard() {
  const [docs, setDocs] = useState<DocumentOut[]>([]);
  const [total, setTotal] = useState(0);
  const [stats, setStats] = useState<Stats | null>(null);
  const [filter, setFilter] = useState("");
  const [loaded, setLoaded] = useState(false);
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      const [d, s] = await Promise.all([api.documents(`?limit=100${filter ? `&status=${filter}` : ""}`), api.stats()]);
      setDocs(d.items);
      setTotal(d.total);
      setStats(s);
    } catch (e) {
      toast.show(`Cannot reach the API: ${(e as Error).message}`, true);
    } finally {
      setLoaded(true);
    }
  }, [filter, toast.show]); // eslint-disable-line react-hooks/exhaustive-deps

  const active = docs.some((d) => d.status === "queued" || d.status === "processing");
  useEffect(() => {
    load();
    const t = setInterval(load, active ? 2000 : 10000);
    return () => clearInterval(t);
  }, [load, active]);

  const retryFailed = async () => {
    const r = await api.reprocessFailed();
    toast.show(`${r.count} failed document(s) re-queued`);
    load();
  };

  const d = stats?.documents ?? {};
  const inv = stats?.invoices ?? {};

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Document Intelligence</h1>
          <div className="page-sub">Upload invoices, receipts and registers — data is extracted, validated and cross-verified automatically.</div>
        </div>
        <div className="row">
          <a className="btn" href={`${API}/export?format=xlsx`}>Export Excel</a>
          <a className="btn" href={`${API}/export?format=csv`}>CSV</a>
          <a className="btn" href={`${API}/export?format=json`}>JSON</a>
        </div>
      </div>

      {/* KPIs */}
      <div className="grid grid-4" style={{ marginBottom: 16 }}>
        <div className="card stat">
          <div className="stat-label">Documents</div>
          <div className="stat-value">{d.total ?? 0}</div>
          <div className="stat-note">{stats?.pages ?? 0} pages / sheets processed</div>
        </div>
        <div className="card stat">
          <div className="stat-label">Invoices extracted</div>
          <div className="stat-value">{inv.total ?? 0}</div>
          <div className="stat-note">{(inv.ok ?? 0) + (inv.approved ?? 0) + (inv.corrected ?? 0)} valid / approved</div>
        </div>
        <div className="card stat">
          <div className="stat-label">Needs review</div>
          <div className="stat-value" style={{ color: inv.needs_review ? "var(--warn)" : undefined }}>{inv.needs_review ?? 0}</div>
          <div className="stat-note"><Link href="/review">Open review queue →</Link></div>
        </div>
        <div className="card stat">
          <div className="stat-label">Avg. processing</div>
          <div className="stat-value">{fmtMs(stats?.avg_processing_ms ?? null)}</div>
          <div className="stat-note">
            {d.failed ? <span style={{ color: "var(--err)" }}>{d.failed} failed · </span> : null}
            extractor: {stats?.extractor ?? "—"}
          </div>
        </div>
      </div>

      <div className="stack">
        <UploadPanel onUploaded={(m, e) => { toast.show(m, e); load(); }} />

        {/* Documents */}
        <div className="card">
          <div className="card-head">
            <h2>Documents <span className="muted small">({total})</span></h2>
            <div className="row">
              <select className="select" style={{ width: 170 }} value={filter} onChange={(e) => setFilter(e.target.value)}>
                <option value="">All statuses</option>
                <option value="processing">Processing</option>
                <option value="queued">Queued</option>
                <option value="needs_review">Needs review</option>
                <option value="completed">Completed</option>
                <option value="failed">Failed</option>
              </select>
              {d.failed ? <button className="btn btn-sm" onClick={retryFailed}>Retry failed ({d.failed})</button> : null}
            </div>
          </div>
          {!loaded ? (
            <Empty>Loading…</Empty>
          ) : docs.length === 0 ? (
            <Empty>No documents yet — upload some invoices above.</Empty>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Type</th>
                  <th>Status</th>
                  <th style={{ width: 200 }}>Progress</th>
                  <th className="num">Pages</th>
                  <th className="num">Invoices</th>
                  <th>Method</th>
                  <th className="num">Time</th>
                  <th>Uploaded</th>
                </tr>
              </thead>
              <tbody>
                {docs.map((doc) => (
                  <tr key={doc.id}>
                    <td>
                      <Link href={`/documents/${doc.id}`} style={{ fontWeight: 600 }}>{doc.filename}</Link>
                      <div className="muted small">{fmtBytes(doc.size_bytes)}</div>
                    </td>
                    <td>{TYPE_LABEL[doc.file_type] ?? doc.file_type}</td>
                    <td>
                      <StatusBadge status={doc.status} />
                      {doc.status === "failed" && doc.error_message && (
                        <div className="small" style={{ color: "var(--err)", maxWidth: 260 }}>{doc.error_message}</div>
                      )}
                    </td>
                    <td>
                      <Progress value={doc.progress} status={doc.status} />
                      <div className="muted small">{doc.status === "processing" ? `${doc.stage?.replace("_", " ")} · ${Math.round(doc.progress)}%` : doc.stage === "done" ? "done" : doc.stage}</div>
                    </td>
                    <td className="num">{doc.page_count ?? "—"}</td>
                    <td className="num">
                      {doc.invoice_count}
                      {doc.review_count > 0 && <div className="small" style={{ color: "var(--warn)" }}>{doc.review_count} to review</div>}
                    </td>
                    <td>
                      {doc.text_method ?? "—"}
                      {doc.ocr_confidence !== null && <div className="muted small">OCR {Math.round(doc.ocr_confidence)}%</div>}
                    </td>
                    <td className="num">{fmtMs(doc.processing_ms)}</td>
                    <td className="small">{fmtDate(doc.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
      {toast.node}
    </>
  );
}
