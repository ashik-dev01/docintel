"use client";

/** Small presentational building blocks shared by every page. */
import { useCallback, useState } from "react";
import { ISSUE_LABELS, type Severity } from "@/lib/api";

// ---- Status badges ---------------------------------------------------------------
const STATUS_CLASS: Record<string, string> = {
  completed: "b-ok",
  ok: "b-ok",
  approved: "b-ok",
  corrected: "b-navy",
  needs_review: "b-warn",
  processing: "b-info",
  queued: "b-muted",
  failed: "b-err",
};
const STATUS_TEXT: Record<string, string> = {
  needs_review: "Needs review",
  ok: "Valid",
  completed: "Completed",
  approved: "Approved",
  corrected: "Corrected",
  processing: "Processing",
  queued: "Queued",
  failed: "Failed",
};

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge ${STATUS_CLASS[status] ?? "b-muted"}`}>{STATUS_TEXT[status] ?? status}</span>;
}

export function SeverityBadge({ severity, code }: { severity: Severity; code: string }) {
  const cls = severity === "error" ? "b-err" : severity === "warning" ? "b-warn" : code === "CROSS_VERIFIED" ? "b-ok" : "b-info";
  return <span className={`badge ${cls}`}>{ISSUE_LABELS[code] ?? code}</span>;
}

// ---- Progress bar ---------------------------------------------------------------
export function Progress({ value, status }: { value: number; status: string }) {
  const cls = status === "failed" ? "failed" : value >= 100 ? "done" : "";
  return (
    <div className={`progress ${cls}`} title={`${Math.round(value)}%`}>
      <span style={{ width: `${Math.max(3, Math.min(100, value))}%` }} />
    </div>
  );
}

// ---- Confidence indicator ----------------------------------------------------------
export function Confidence({ value }: { value: number | undefined }) {
  if (value === undefined || value === null) return null;
  const pct = Math.round(value * 100);
  const color = value >= 0.85 ? "var(--ok)" : value >= 0.6 ? "var(--warn)" : "var(--err)";
  return (
    <span className="conf" title={`Extraction confidence ${pct}%`}>
      <span className="conf-bar">
        <span style={{ width: `${pct}%`, background: color }} />
      </span>
      {pct}%
    </span>
  );
}

// ---- Toast ------------------------------------------------------------------------
export function useToast() {
  const [toast, setToast] = useState<{ msg: string; err?: boolean } | null>(null);
  const show = useCallback((msg: string, err = false) => {
    setToast({ msg, err });
    setTimeout(() => setToast(null), 4200);
  }, []);
  const node = toast ? <div className={`toast ${toast.err ? "err" : ""}`}>{toast.msg}</div> : null;
  return { show, node };
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>;
}
