"use client";

/** Search: free text (keyword / semantic / hybrid) combined with structured filters. */
import Link from "next/link";
import { useState } from "react";
import { Empty, StatusBadge } from "@/components/ui";
import { api, fmtMoney, type SearchHit } from "@/lib/api";

const EXAMPLES = ["laptops and office equipment", "freight charges", "Acme Trading", "consulting services"];

export default function SearchPage() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [f, setF] = useState({ supplier: "", status: "", currency: "", date_from: "", date_to: "", min_total: "", max_total: "" });
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [took, setTook] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const run = async (query = q) => {
    const p = new URLSearchParams({ q: query, mode, limit: "50" });
    Object.entries(f).forEach(([k, v]) => v && p.set(k, v));
    const t0 = performance.now();
    try {
      const r = await api.search(p);
      setHits(r.results);
      setErr(null);
    } catch (e) {
      setErr((e as Error).message);
    }
    setTook(Math.round(performance.now() - t0));
  };

  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF((x) => ({ ...x, [k]: e.target.value }));

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Search documents</h1>
          <div className="page-sub">Keyword search over every extracted field and page, semantic search over meaning, or both (hybrid).</div>
        </div>
      </div>

      <div className="card card-pad stack" style={{ marginBottom: 16 }}>
        <form className="row" onSubmit={(e) => { e.preventDefault(); run(); }}>
          <input className="input" style={{ flex: 1, minWidth: 260, fontSize: 15, padding: "10px 12px" }} autoFocus
            placeholder="Invoice number, supplier, product… or describe what you need" value={q} onChange={(e) => setQ(e.target.value)} />
          <select className="select" style={{ width: 150 }} value={mode} onChange={(e) => setMode(e.target.value)} aria-label="Search mode">
            <option value="hybrid">Hybrid</option>
            <option value="keyword">Keyword</option>
            <option value="semantic">Semantic</option>
          </select>
          <button className="btn btn-primary" type="submit">Search</button>
        </form>
        <div className="grid" style={{ gridTemplateColumns: "repeat(7, minmax(0,1fr))", gap: 10 }}>
          <div><label className="label">Supplier</label><input className="input" value={f.supplier} onChange={set("supplier")} /></div>
          <div>
            <label className="label">Status</label>
            <select className="select" value={f.status} onChange={set("status")}>
              <option value="">Any</option><option value="ok">Valid</option><option value="needs_review">Needs review</option>
              <option value="corrected">Corrected</option><option value="approved">Approved</option>
            </select>
          </div>
          <div><label className="label">Currency</label><input className="input" maxLength={3} value={f.currency} onChange={set("currency")} placeholder="BDT" /></div>
          <div><label className="label">Date from</label><input className="input" type="date" value={f.date_from} onChange={set("date_from")} /></div>
          <div><label className="label">Date to</label><input className="input" type="date" value={f.date_to} onChange={set("date_to")} /></div>
          <div><label className="label">Min total</label><input className="input" inputMode="decimal" value={f.min_total} onChange={set("min_total")} /></div>
          <div><label className="label">Max total</label><input className="input" inputMode="decimal" value={f.max_total} onChange={set("max_total")} /></div>
        </div>
        <div className="row small muted">
          Try:
          {EXAMPLES.map((e) => (
            <span key={e} className="chip" onClick={() => { setQ(e); run(e); }}>{e}</span>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <h2>Results</h2>
          {hits && <span className="muted small">{hits.length} result(s){took !== null ? ` · ${took} ms` : ""}</span>}
        </div>
        {err ? (
          <Empty>{err}</Empty>
        ) : hits === null ? (
          <Empty>Enter a query or set filters, then press Search.</Empty>
        ) : hits.length === 0 ? (
          <Empty>No matching documents.</Empty>
        ) : (
          <table className="table">
            <thead>
              <tr><th>Invoice</th><th>Supplier → Customer</th><th>Date</th><th className="num">Total</th><th>Match</th><th>Snippet</th></tr>
            </thead>
            <tbody>
              {hits.map((h, i) => (
                <tr key={`${h.document_id}-${h.invoice_id}-${i}`}>
                  <td>
                    <Link href={`/documents/${h.document_id}`} style={{ fontWeight: 600 }}>{h.invoice_number ?? h.filename}</Link>
                    <div className="muted small">{h.filename}{h.page_no ? ` · p.${h.page_no}` : ""}</div>
                  </td>
                  <td>{h.supplier_name ?? "—"}<div className="muted small">{h.customer_name ?? ""}</div></td>
                  <td>{h.invoice_date ?? "—"}</td>
                  <td className="num">{fmtMoney(h.total, h.currency)}</td>
                  <td>
                    <span className="badge b-navy">{h.match}</span>
                    <div className="muted small">score {h.score}</div>
                    {h.status && <StatusBadge status={h.status} />}
                  </td>
                  <td className="small" style={{ maxWidth: 380 }}>{h.snippet}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}
