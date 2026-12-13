/**
 * Typed API client for the DocIntel backend.
 * All calls go through the Next.js proxy at /api/v1 (see app/api/v1/[...path]/route.ts).
 */

// ---------------------------------------------------------------------------
// Types (mirror backend/app/schemas.py)
// ---------------------------------------------------------------------------
export type DocStatus = "queued" | "processing" | "completed" | "needs_review" | "failed";
export type InvoiceStatus = "ok" | "needs_review" | "corrected" | "approved";
export type Severity = "error" | "warning" | "info";

export interface DocumentOut {
  id: string;
  filename: string;
  file_type: string;
  mime_type: string;
  size_bytes: number;
  status: DocStatus;
  stage: string | null;
  progress: number;
  error_message: string | null;
  attempts: number;
  page_count: number | null;
  text_method: string | null;
  ocr_confidence: number | null;
  processing_ms: number | null;
  requested_fields: { optional: string[]; custom: string[] };
  invoice_count: number;
  review_count: number;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface LineItem {
  position: number;
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
}

export interface Issue {
  id: number;
  invoice_id: string | null;
  code: string;
  severity: Severity;
  field: string | null;
  message: string;
  details: Record<string, unknown>;
}

export interface Correction {
  field: string;
  old_value: string | null;
  new_value: string | null;
  corrected_by: string;
  created_at: string;
}

export interface ExtraField {
  label: string;
  value: string | null;
  confidence: number;
  evidence: string | null;
}

export interface Invoice {
  id: string;
  document_id: string;
  position: number;
  source_ref: string | null;
  page_from: number | null;
  page_to: number | null;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  subtotal: string | null;
  tax: string | null;
  total: string | null;
  currency: string | null;
  confidence: Record<string, number>;
  evidence: Record<string, string>;
  extra_fields: Record<string, ExtraField>;
  extractor: string;
  status: InvoiceStatus;
  review_reasons: string[];
  line_items: LineItem[];
  issues: Issue[];
  corrections: Correction[];
  updated_at: string;
  filename?: string;
}

export interface Results {
  document: DocumentOut;
  invoices: Invoice[];
  document_issues: Issue[];
}

export interface EventOut {
  stage: string;
  status: string;
  message: string | null;
  duration_ms: number | null;
  created_at: string;
}

export interface PageOut {
  page_no: number;
  label: string | null;
  method: string;
  ocr_confidence: number | null;
  text: string;
}

export interface FieldDef {
  key: string;
  label: string;
  type: string;
  core: boolean;
  group: string;
  description: string;
}

export interface Profile {
  id: string;
  name: string;
  description: string | null;
  optional_fields: string[];
  custom_fields: string[];
  created_at: string;
}

export interface SearchHit {
  document_id: string;
  filename: string;
  invoice_id: string | null;
  invoice_number: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  invoice_date: string | null;
  total: string | null;
  currency: string | null;
  status: string | null;
  page_no: number | null;
  snippet: string;
  score: number;
  match: string;
}

export interface Match {
  invoice_id: string;
  document_id: string;
  filename: string;
  source_ref: string | null;
  source_kind: string;
  relation: "duplicate" | "cross_source";
  match: boolean;
  differences: { field: string; this: string | null; other: string | null }[];
}

export interface Stats {
  documents: Record<string, number>;
  invoices: Record<string, number>;
  pages: number;
  avg_processing_ms: number | null;
  top_issues: { code: string; count: number }[];
  extractor: string;
}

export interface Paged<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

// ---------------------------------------------------------------------------
// Fetch helpers
// ---------------------------------------------------------------------------
export const API = "/api/v1";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, { cache: "no-store", ...init });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  stats: () => request<Stats>("/stats"),
  fields: () => request<{ fields: FieldDef[] }>("/fields"),
  profiles: () => request<Profile[]>("/profiles"),
  createProfile: (p: { name: string; optional_fields: string[]; custom_fields: string[] }) =>
    request<Profile>("/profiles", json("POST", p)),
  deleteProfile: (id: string) => request<void>(`/profiles/${id}`, { method: "DELETE" }),

  documents: (params = "") => request<Paged<DocumentOut>>(`/documents${params}`),
  results: (id: string) => request<Results>(`/documents/${id}/results`),
  pages: (id: string, from = 1, to?: number) =>
    request<PageOut[]>(`/documents/${id}/pages?page_from=${from}${to ? `&page_to=${to}` : ""}`),
  history: (id: string) => request<EventOut[]>(`/documents/${id}/history`),
  reprocess: (id: string) => request(`/documents/${id}/reprocess`, { method: "POST" }),
  reprocessFailed: () => request<{ count: number }>("/documents/reprocess-failed", { method: "POST" }),
  deleteDocument: (id: string) => request<void>(`/documents/${id}`, { method: "DELETE" }),

  upload: (files: File[], optional: string[], custom: string[], profileId?: string) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    if (optional.length) fd.append("fields", optional.join(","));
    if (custom.length) fd.append("custom_fields", JSON.stringify(custom));
    if (profileId) fd.append("profile_id", profileId);
    return request<{
      accepted: { document_id: string; filename: string; status: string; deduplicated: boolean }[];
      rejected: { filename: string; error: string }[];
    }>("/documents", { method: "POST", body: fd });
  },

  invoices: (params = "") => request<Paged<Invoice>>(`/invoices${params}`),
  updateInvoice: (id: string, body: Record<string, unknown>) => request<Invoice>(`/invoices/${id}`, json("PATCH", body)),
  approveInvoice: (id: string, force = false) =>
    request<Invoice>(`/invoices/${id}/approve?force=${force}`, { method: "POST" }),
  matches: (id: string) => request<{ matches: Match[] }>(`/invoices/${id}/matches`),

  search: (params: URLSearchParams) =>
    request<{ count: number; results: SearchHit[] }>(`/search?${params.toString()}`),
};

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------
export function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 ** 2).toFixed(1)} MB`;
}

export function fmtMoney(v: string | null, currency?: string | null): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  const s = Number.isFinite(n) ? n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : v;
  return currency ? `${currency} ${s}` : s;
}

export function fmtDate(v: string | null): string {
  if (!v) return "—";
  return new Date(v).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: v.length > 10 ? "short" : undefined });
}

export function fmtMs(ms: number | null): string {
  if (ms === null || ms === undefined) return "—";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export const ISSUE_LABELS: Record<string, string> = {
  MISSING_FIELD: "Missing field",
  MISSING_OPTIONAL_FIELD: "Optional field missing",
  REQUESTED_FIELD_MISSING: "Requested field missing",
  TOTAL_MISMATCH: "Total mismatch",
  LINE_ITEMS_MISMATCH: "Line items ≠ subtotal",
  LINE_ITEM_MATH: "Qty × price ≠ amount",
  LINE_ITEM_INCOMPLETE: "Incomplete line item",
  TAX_MISSING: "Tax missing",
  INVALID_TAX: "Invalid tax",
  UNUSUAL_TAX_RATE: "Unusual tax rate",
  NEGATIVE_AMOUNT: "Negative amount",
  ZERO_TOTAL: "Zero total",
  FUTURE_DATE: "Future date",
  OLD_DATE: "Very old date",
  DUE_BEFORE_ISSUE: "Due before issue",
  LOW_CONFIDENCE: "Low confidence",
  LOW_OCR_QUALITY: "Poor scan quality",
  DUPLICATE_INVOICE: "Duplicate invoice",
  CONFLICTING_DUPLICATE: "Conflicting duplicate",
  CROSS_SOURCE_MISMATCH: "Cross-source mismatch",
  CROSS_VERIFIED: "Cross-verified",
  UNGROUNDED_VALUES_REMOVED: "AI value not in document",
  EXTRACTOR_DISAGREEMENT: "Extractors disagree",
  AMBIGUOUS_DATE_FORMAT: "Ambiguous date",
  LLM_FALLBACK: "Rule-based fallback",
  TEXT_TRUNCATED_FOR_LLM: "Text truncated",
  NO_TEXT: "No text",
};
