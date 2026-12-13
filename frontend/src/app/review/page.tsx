"use client";

/** Review queue: every invoice flagged by validation, filterable by issue type. */
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Empty, SeverityBadge, StatusBadge } from "@/components/ui";
import { ISSUE_LABELS, api, fmtMoney, type Invoice, type Stats } from "@/lib/api";

export default function ReviewQueue() {
  const [items, setItems] = useState<Invoice[] | null>(null);
  const [total, setTotal] = useState(0);
  const [code, setCode] = useState("");
  const [stats, setStats] = useState<Stats | null>(null);

  const load = useCallback(async () => {
    const r = await api.invoices(`?status=needs_review&limit=200${code ? `&issue_code=${code}` : ""}`);
    setItems(r.items);
    setTotal(r.total);
    setStats(await api.stats());
  }, [code]);

  useEffect(() => {
    load().catch(() => setItems([]));
  }, [load]);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Review queue</h1>
          <div className="page-sub">Invoices that failed a validation rule or were extracted with low confidence. Fix, then approve.</div>
        </div>
      </div>

      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div className="row">
          <span className="chip" style={{ cursor: "pointer" }} onClick={() => setCode("")}>
            {code ? "All issues" : `✓ All issues (${total})`}
          </span>
          {stats?.top_issues.map((t) => (
            <span key={t.code} className={`chip ${code === t.code ? "on" : ""}`} onClick={() => setCode(code === t.code ? "" : t.code)}>
              {ISSUE_LABELS[t.code] ?? t.code} · {t.count}
            </span>
          ))}
        </div>
      </div>

      <div className="card">
        {items === null ? (
          <Empty>Loading…</Empty>
        ) : items.length === 0 ? (
          <Empty>Nothing to review 🎉</Empty>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Invoice</th>
                <th>Supplier</th>
                <th className="num">Total</th>
                <th>Issues</th>
                <th>Status</th>
                <th>Document</th>
              </tr>
            </thead>
            <tbody>
              {items.map((inv) => (
                <tr key={inv.id}>
                  <td>
                    <Link href={`/documents/${inv.document_id}`} style={{ fontWeight: 600 }}>{inv.invoice_number ?? "— no number —"}</Link>
                    <div className="muted small">{inv.invoice_date ?? "no date"}</div>
                  </td>
                  <td>{inv.supplier_name ?? <span className="muted">—</span>}</td>
                  <td className="num">{fmtMoney(inv.total, inv.currency)}</td>
                  <td>
                    <div className="row" style={{ gap: 4 }}>
                      {inv.issues.filter((i) => i.severity !== "info").slice(0, 4).map((i) => (
                        <SeverityBadge key={i.id} severity={i.severity} code={i.code} />
                      ))}
                    </div>
                    <div className="small muted" style={{ maxWidth: 420 }}>{inv.issues.find((i) => i.severity === "error")?.message}</div>
                  </td>
                  <td><StatusBadge status={inv.status} /></td>
                  <td className="small">{inv.filename}<div className="muted">{inv.source_ref}</div></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}
