"use client";

/**
 * Upload panel
 *  - drag & drop or browse, many files at once
 *  - Field picker: core fields are always extracted; users toggle optional fields,
 *    add custom labels, or load / save a reusable Extraction Profile.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtBytes, type FieldDef, type Profile } from "@/lib/api";

const ACCEPT = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";

interface Props {
  onUploaded: (msg: string, err?: boolean) => void;
}

export function UploadPanel({ onUploaded }: Props) {
  const [files, setFiles] = useState<File[]>([]);
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const [fields, setFields] = useState<FieldDef[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [custom, setCustom] = useState<string[]>([]);
  const [customInput, setCustomInput] = useState("");
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [profileId, setProfileId] = useState("");
  const [profileName, setProfileName] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.fields().then((r) => setFields(r.fields)).catch(() => undefined);
    api.profiles().then(setProfiles).catch(() => undefined);
  }, []);

  const core = useMemo(() => fields.filter((f) => f.core), [fields]);
  const optional = useMemo(() => fields.filter((f) => !f.core), [fields]);

  // ---- file selection ------------------------------------------------------------
  const addFiles = (list: FileList | null) => {
    if (!list) return;
    const incoming = Array.from(list);
    setFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}`));
      return [...prev, ...incoming.filter((f) => !seen.has(`${f.name}:${f.size}`))];
    });
  };

  // ---- field picker ----------------------------------------------------------------
  const toggle = (key: string) =>
    setSelected((s) => (s.includes(key) ? s.filter((k) => k !== key) : [...s, key]));

  const addCustom = () => {
    const parts = customInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!parts.length) return;
    setCustom((c) => Array.from(new Set([...c, ...parts])).slice(0, 30));
    setCustomInput("");
  };

  const applyProfile = (id: string) => {
    setProfileId(id);
    const p = profiles.find((x) => x.id === id);
    if (p) {
      setSelected(p.optional_fields);
      setCustom(p.custom_fields);
    }
  };

  const saveProfile = async () => {
    if (!profileName.trim()) return;
    try {
      const p = await api.createProfile({ name: profileName.trim(), optional_fields: selected, custom_fields: custom });
      setProfiles((ps) => [...ps, p]);
      setProfileId(p.id);
      setProfileName("");
      onUploaded(`Profile “${p.name}” saved`);
    } catch (e) {
      onUploaded((e as Error).message, true);
    }
  };

  // ---- submit ---------------------------------------------------------------------
  const submit = async () => {
    if (!files.length) return;
    setBusy(true);
    try {
      const r = await api.upload(files, selected, custom);
      const dedup = r.accepted.filter((a) => a.deduplicated).length;
      let msg = `${r.accepted.length} file(s) queued for processing`;
      if (dedup) msg += ` · ${dedup} already processed (reused)`;
      if (r.rejected.length) msg += ` · ${r.rejected.length} rejected: ${r.rejected.map((x) => `${x.filename} (${x.error})`).join("; ")}`;
      onUploaded(msg, r.rejected.length > 0 && r.accepted.length === 0);
      setFiles([]);
    } catch (e) {
      onUploaded((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };

  const totalSize = files.reduce((a, f) => a + f.size, 0);

  return (
    <div className="card">
      <div className="card-head">
        <h2>Upload documents</h2>
        <span className="muted small">PDF · JPG · PNG · TIFF · XLSX · XLS · CSV — up to 50 files</span>
      </div>
      <div className="card-pad stack">
        {/* Drop zone */}
        <div
          className={`dropzone ${drag ? "drag" : ""}`}
          onClick={() => inputRef.current?.click()}
          onDragOver={(e) => {
            e.preventDefault();
            setDrag(true);
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDrag(false);
            addFiles(e.dataTransfer.files);
          }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => e.key === "Enter" && inputRef.current?.click()}
        >
          <div className="dropzone-title">Drop invoices here or click to browse</div>
          <div className="muted small">Digital and scanned PDFs, phone photos, multi-page TIFF, Excel and CSV registers</div>
          <input ref={inputRef} type="file" multiple accept={ACCEPT} hidden onChange={(e) => addFiles(e.target.files)} />
        </div>

        {files.length > 0 && (
          <div className="row">
            {files.map((f) => (
              <span key={`${f.name}:${f.size}`} className="file-pill">
                {f.name} <span className="muted">{fmtBytes(f.size)}</span>
                <button className="btn btn-ghost btn-sm" aria-label={`Remove ${f.name}`}
                  onClick={() => setFiles((fs) => fs.filter((x) => x !== f))}>✕</button>
              </span>
            ))}
          </div>
        )}

        {/* Field picker */}
        <div>
          <div className="row" style={{ marginBottom: 8 }}>
            <h3>Fields to extract</h3>
            <span className="spacer" />
            <select className="select" style={{ width: 220 }} value={profileId} onChange={(e) => applyProfile(e.target.value)}>
              <option value="">Load a saved profile…</option>
              {profiles.map((p) => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
          </div>
          <div className="row" style={{ marginBottom: 8 }}>
            {core.map((f) => (
              <span key={f.key} className="chip locked" title="Always extracted">✓ {f.label}</span>
            ))}
          </div>
          <div className="row" style={{ marginBottom: 10 }}>
            {optional.map((f) => (
              <span key={f.key} className={`chip ${selected.includes(f.key) ? "on" : ""}`} onClick={() => toggle(f.key)}
                title={f.description || f.group} role="checkbox" aria-checked={selected.includes(f.key)}>
                {selected.includes(f.key) ? "✓ " : "+ "}
                {f.label}
              </span>
            ))}
            {custom.map((c) => (
              <span key={c} className="chip custom">
                {c}
                <span className="x" role="button" aria-label={`Remove ${c}`} onClick={() => setCustom((cs) => cs.filter((x) => x !== c))}>×</span>
              </span>
            ))}
          </div>
          <div className="row">
            <input className="input" style={{ maxWidth: 320 }} placeholder="Custom field label, e.g. Container No, LC Number"
              value={customInput} onChange={(e) => setCustomInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), addCustom())} />
            <button className="btn btn-sm" onClick={addCustom}>Add field</button>
            <span className="spacer" />
            <input className="input" style={{ maxWidth: 200 }} placeholder="Save selection as profile…"
              value={profileName} onChange={(e) => setProfileName(e.target.value)} />
            <button className="btn btn-sm" onClick={saveProfile} disabled={!profileName.trim()}>Save</button>
          </div>
        </div>

        <div className="row">
          <span className="muted small">
            {files.length ? `${files.length} file(s), ${fmtBytes(totalSize)}` : "No files selected"}
            {selected.length + custom.length > 0 && ` · ${selected.length + custom.length} extra field(s)`}
          </span>
          <span className="spacer" />
          <button className="btn btn-primary" onClick={submit} disabled={!files.length || busy}>
            {busy ? "Uploading…" : "Upload & process"}
          </button>
        </div>
      </div>
    </div>
  );
}
