"use client";

/** Left navigation with a live count of invoices waiting for review. */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

const NAV = [
  { href: "/", label: "Dashboard", icon: "▦" },
  { href: "/review", label: "Review queue", icon: "✓", count: true },
  { href: "/search", label: "Search", icon: "⌕" },
];

export function Sidebar() {
  const path = usePathname();
  const [review, setReview] = useState<number | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .stats()
        .then((s) => alive && setReview(s.invoices.needs_review ?? 0))
        .catch(() => undefined);
    load();
    const t = setInterval(load, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">D</div>
        <div>
          <div className="brand-name">DocIntel</div>
          <div className="brand-sub">AI Document Intelligence</div>
        </div>
      </div>
      {NAV.map((n) => {
        const active = n.href === "/" ? path === "/" || path.startsWith("/documents") : path.startsWith(n.href);
        return (
          <Link key={n.href} href={n.href} className={`nav-link ${active ? "active" : ""}`}>
            <span aria-hidden>{n.icon}</span>
            {n.label}
            {n.count && review ? <span className="nav-count">{review}</span> : null}
          </Link>
        );
      })}
      <a className="nav-link" href={process.env.NEXT_PUBLIC_API_DOCS_URL ?? "http://localhost:8000/docs"} target="_blank" rel="noreferrer">
        <span aria-hidden>{"{}"}</span>API docs
      </a>
      <div className="sidebar-foot">
        PDF · JPG · PNG · TIFF · XLSX · XLS · CSV
        <br />
        OCR · AI extraction · validation
      </div>
    </aside>
  );
}
