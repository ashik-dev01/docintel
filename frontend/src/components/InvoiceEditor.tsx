"use client";

/**
 * Reviewer workspace for one invoice:
 *   extracted fields (with confidence + source evidence) -> editable
 *   requested optional / custom fields                -> editable
 *   line items                                          -> editable table
 *   validation issues, cross-verification matches, audit trail
 * Only changed values are sent to PATCH /invoices/{id}; the backend re-validates.
 */
import { useEffect, useMemo, useState } from "react";
import { api, fmtDate, fmtMoney, type Invoice, type LineItem, type Match } from "@/lib/api";
import { Confidence, SeverityBadge, StatusBadge } from "./ui";

const CORE: { key: keyof Invoice; label: string; type?: string }[] = [
  { key: "invoice_number", label: "Invoice number" },
  { key: "invoice_date", label: "Invoice date", type: "date" },
  { key: "supplier_name", label: "Supplier" },
  { key: "customer_name", label: "Customer" },
  { key: "subtotal", label: "Subtotal" },
  { key: "tax", label: "Tax / VAT" },
  { key: "total", label: "Total" },
  { key: "currency", label: "Currency" },
];

type Draft = Record<string, string>;

const toDraft = (inv: Invoice): Draft =>
  Object.fromEntries(CORE.map((f) => [f.key, (inv[f.key] as string | null) ?? ""]));

interface Props {
  invoice: Invoice;
  onChanged: (inv: Invoice) => void;
  notify: (msg: string, err?: boolean) => void;
}

export function InvoiceEditor({ invoice, onChanged, notify }: Props) {
  const [draft, setDraft] = useState<Draft>(toDraft(invoice));
  const [extra, setExtra] = useState<Record<string, string>>({});
  const [items, setItems] = useState<LineItem[]>(invoice.line_items);
  const [itemsDirty, setItemsDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [matches, setMatches] = useState<Match[] | null>(null);
  const [reviewer, setReviewer] = useState("reviewer");

  useEffect(() => {
    setDraft(toDraft(invoice));
    setExtra(Object.fromEntries(Object.entries(invoice.extra_fields).map(([k, v]) => [k, v.value ?? ""])));
    setItems(invoice.line_items);
    setItemsDirty(false);
    api.matches(invoice.id).then((r) => setMatches(r.matches)).catch(() => setMatches([]));
  }, [invoice]);

  const original = useMemo(() => toDraft(invoice), [invoice]);
  const changed = CORE.filter((f) => draft[f.key] !== original[f.key]).map((f) => f.key);
  const extraChanged = Object.keys(extra).filter((k) => extra[k] !== (invoice.extra_fields[k]?.value ?? ""));
  const dirty = changed.length > 0 || extraChanged.length > 0 || itemsDirty;

  const issueFields = new Set(invoice.issues.filter((i) => i.severity !== "info").map((i) => i.field));
  const lineSum = items.reduce((a, li) => a + (Number(li.amount) || 0), 0);

  // ---- actions ---------------------------------------------------------------------
  const save = async () => {
    const body: Record<string, unknown> = { corrected_by: reviewer || "reviewer" };
    changed.forEach((k) => (body[k] = draft[k]));
    if (extraChanged.length) body.extra_fields = Object.fromEntries(extraChanged.map((k) => [k, extra[k]]));
    if (itemsDirty) body.line_items = items.map(({ description, quantity, unit_price, amount }) => ({ description, quantity, unit_price, amount }));
    setSaving(true);
    try {
      const updated = await api.updateInvoice(invoice.id, body);
      onChanged(updated);
      const errs = updated.issues.filter((i) => i.severity === "error").length;
      notify(errs ? `Saved — ${errs} validation error(s) remain` : "Saved — invoice re-validated", errs > 0);
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      setSaving(false);
    }
  };

  const approve = async () => {
    try {
      onChanged(await api.approveInvoice(invoice.id));
      notify("Invoice approved");
    } catch (e) {
      const msg = (e as Error).message;
      if (confirm(`${msg}\n\nApprove anyway?`)) {
        onChanged(await api.approveInvoice(invoice.id, true));
        notify("Invoice approved (override)");
      }
    }
  };

  const setItem = (i: number, key: keyof LineItem, value: string) => {
    setItems((its) => its.map((li, k) => (k === i ? { ...li, [key]: value } : li)));
    setItemsDirty(true);
  };

  return (
    <div className="stack">
      {/* ---- Header + actions ---- */}
      <div className="card card-pad">
        <div className="row">
          <h2>{invoice.invoice_number ?? "Invoice (no number found)"}</h2>
          <StatusBadge status={invoice.status} />
          <span className="badge b-muted">{invoice.extractor}</span>
          {invoice.source_ref && <span className="muted small">{invoice.source_ref}</span>}
          <span className="spacer" />
          <input className="input" style={{ width: 130 }} value={reviewer} onChange={(e) => setReviewer(e.target.value)} aria-label="Reviewer name" />
          <button className="btn" disabled={!dirty || saving} onClick={save}>{saving ? "Saving…" : "Save corrections"}</button>
          <button className="btn btn-navy" onClick={approve} disabled={invoice.status === "approved" || dirty}>Approve</button>
        </div>
      </div>

      {/* ---- Validation ---- */}
      {invoice.issues.length > 0 && (
        <div className="card">
          <div className="card-head"><h3>Validation ({invoice.issues.filter((i) => i.severity !== "info").length} to resolve)</h3></div>
          {invoice.issues.map((i) => (
            <div key={i.id} className="issue">
              <SeverityBadge severity={i.severity} code={i.code} />
              <div className="issue-msg">{i.message}{i.field && <span className="muted small"> · {i.field}</span>}</div>
            </div>
          ))}
        </div>
      )}

      {/* ---- Core fields ---- */}
      <div className="card">
        <div className="card-head"><h3>Extracted fields</h3><span className="muted small">Edited fields are highlighted</span></div>
        <div className="card-pad field-grid">
          {CORE.map((f) => (
            <div key={f.key}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <label className="label" htmlFor={`f-${f.key}`} style={{ color: issueFields.has(f.key) ? "var(--err)" : undefined }}>{f.label}</label>
                <Confidence value={invoice.confidence[f.key]} />
              </div>
              <input id={`f-${f.key}`} className={`input ${changed.includes(f.key) ? "changed" : ""}`} type={f.type === "date" ? "date" : "text"}
                placeholder="not found in document" value={draft[f.key]} onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))} />
              {invoice.evidence[f.key] && <div className="evidence" title={invoice.evidence[f.key]}>“{invoice.evidence[f.key]}”</div>}
            </div>
          ))}
        </div>
      </div>

      {/* ---- Requested extra fields ---- */}
      {Object.keys(invoice.extra_fields).length > 0 && (
        <div className="card">
          <div className="card-head"><h3>Requested fields</h3></div>
          <div className="card-pad field-grid">
            {Object.entries(invoice.extra_fields).map(([key, f]) => (
              <div key={key}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <label className="label">{f.label}</label>
                  {f.value ? <Confidence value={f.confidence} /> : <span className="muted small">not found</span>}
                </div>
                <input className={`input ${extraChanged.includes(key) ? "changed" : ""}`} value={extra[key] ?? ""} placeholder="not found in document"
                  onChange={(e) => setExtra((x) => ({ ...x, [key]: e.target.value }))} />
                {f.evidence && <div className="evidence" title={f.evidence}>“{f.evidence}”</div>}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ---- Line items ---- */}
      <div className="card">
        <div className="card-head">
          <h3>Line items ({items.length})</h3>
          <span className="muted small">
            Sum {fmtMoney(lineSum.toFixed(2))} · Subtotal {fmtMoney(invoice.subtotal)}
          </span>
        </div>
        <table className="table">
          <thead>
            <tr><th>#</th><th>Description</th><th className="num">Qty</th><th className="num">Unit price</th><th className="num">Amount</th><th /></tr>
          </thead>
          <tbody>
            {items.map((li, i) => (
              <tr key={i}>
                <td className="muted">{i + 1}</td>
                <td><input className="input" value={li.description ?? ""} onChange={(e) => setItem(i, "description", e.target.value)} /></td>
                <td style={{ width: 90 }}><input className="input num" value={li.quantity ?? ""} onChange={(e) => setItem(i, "quantity", e.target.value)} /></td>
                <td style={{ width: 120 }}><input className="input num" value={li.unit_price ?? ""} onChange={(e) => setItem(i, "unit_price", e.target.value)} /></td>
                <td style={{ width: 130 }}><input className="input num" value={li.amount ?? ""} onChange={(e) => setItem(i, "amount", e.target.value)} /></td>
                <td style={{ width: 40 }}>
                  <button className="btn btn-ghost btn-sm btn-danger" aria-label="Remove line" onClick={() => { setItems((its) => its.filter((_, k) => k !== i)); setItemsDirty(true); }}>✕</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="card-pad" style={{ paddingTop: 10 }}>
          <button className="btn btn-sm" onClick={() => { setItems((its) => [...its, { position: its.length, description: "", quantity: "", unit_price: "", amount: "" }]); setItemsDirty(true); }}>
            + Add line
          </button>
        </div>
      </div>

      {/* ---- Cross verification ---- */}
      <div className="card">
        <div className="card-head"><h3>Cross-verification</h3><span className="muted small">PDF ↔ PDF duplicates · PDF ↔ Excel/CSV registers</span></div>
        {matches === null ? (
          <div className="card-pad muted">Checking…</div>
        ) : matches.length === 0 ? (
          <div className="card-pad muted">No other document contains invoice {invoice.invoice_number ?? "—"}.</div>
        ) : (
          <table className="table">
            <thead><tr><th>Document</th><th>Relation</th><th>Result</th><th>Differences</th></tr></thead>
            <tbody>
              {matches.map((m) => (
                <tr key={m.invoice_id}>
                  <td><a href={`/documents/${m.document_id}`}>{m.filename}</a><div className="muted small">{m.source_ref}</div></td>
                  <td>{m.relation === "duplicate" ? <span className="badge b-warn">Duplicate</span> : <span className="badge b-navy">{m.source_kind}</span>}</td>
                  <td>{m.match ? <span className="badge b-ok">Values match</span> : <span className="badge b-err">Mismatch</span>}</td>
                  <td className="small">
                    {m.differences.length === 0 ? "—" : m.differences.map((d) => (
                      <div key={d.field}>{d.field}: <span className="diff-this">{d.this}</span> vs <span className="diff-other">{d.other}</span></div>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* ---- Audit trail ---- */}
      {invoice.corrections.length > 0 && (
        <div className="card">
          <div className="card-head"><h3>Correction history</h3></div>
          <table className="table">
            <thead><tr><th>When</th><th>Who</th><th>Field</th><th>From</th><th>To</th></tr></thead>
            <tbody>
              {[...invoice.corrections].reverse().map((c, i) => (
                <tr key={i}>
                  <td className="small">{fmtDate(c.created_at)}</td>
                  <td>{c.corrected_by}</td>
                  <td><code>{c.field}</code></td>
                  <td className="muted">{c.old_value ?? "—"}</td>
                  <td>{c.new_value ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
