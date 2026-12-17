import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import { api, useApi } from "../api";
import { useTender } from "../App";
import { Cite, useOpenDocument } from "../components/Evidence";
import { Empty, ErrorNotice, Loading, PageHead, State } from "../components/common";
import { dateTime, humanise } from "../format";
import type { DocumentItem, EvidenceRef } from "../types";

interface UploadResult {
  results: { document: DocumentItem; duplicate: boolean; superseded: string | null }[];
  version: number;
}

function UploadForm({ docs, onDone }: { docs: DocumentItem[]; onDone: (r: UploadResult) => void }) {
  const { tenderId, tender, user } = useTender();
  const [file, setFile] = useState<File | null>(null);
  const [supplier, setSupplier] = useState("");
  const [supersedes, setSupersedes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const candidates = docs.filter((d) => d.status === "active" && (!supplier || d.supplier === supplier));

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(undefined);
    const fd = new FormData();
    fd.append("file", file);
    if (supplier) fd.append("supplier_name", supplier);
    if (supersedes) fd.append("supersedes_id", supersedes);
    try {
      onDone(await api<UploadResult>(`/tenders/${tenderId}/documents`, { method: "POST", body: fd }));
      setFile(null);
      setSupersedes("");
      (e.target as HTMLFormElement).reset();
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} aria-labelledby="up-h">
      <h2 id="up-h">Upload documents</h2>
      <p className="small muted">PDF, DOCX, XLSX, CSV, EML or a ZIP bundle of those, up to 25 MB. Files are processed locally; macros, formulas and external links are never executed. Identical files are detected and not stored twice.</p>
      <div className="form-grid">
        <label className="field">
          <span>File</span>
          <input type="file" accept=".pdf,.docx,.xlsx,.csv,.eml,.txt,.zip" onChange={(e) => setFile(e.target.files?.[0] ?? null)} required />
        </label>
        <label className="field">
          <span>Bidder (leave empty for tender documents)</span>
          <input list="bidders" value={supplier} onChange={(e) => setSupplier(e.target.value)} maxLength={200} />
          <datalist id="bidders">
            {tender.suppliers.map((s) => (
              <option key={s.id} value={s.name} />
            ))}
          </datalist>
        </label>
        <label className="field">
          <span>Replaces an earlier document (revision)</span>
          <select value={supersedes} onChange={(e) => setSupersedes(e.target.value)}>
            <option value="">No, this is a new document</option>
            {candidates.map((d) => (
              <option key={d.id} value={d.id}>
                {d.filename} (rev {d.revision})
              </option>
            ))}
          </select>
        </label>
        <div>
          <button className="primary" type="submit" disabled={busy || !file || !user?.can_submit}>
            {busy ? "Uploading…" : "Upload"}
          </button>
        </div>
      </div>
      {!user?.can_submit && <p className="small muted">Your demo role is read-only.</p>}
      {error && <ErrorNotice error={error} />}
    </form>
  );
}

function Search() {
  const { tenderId } = useTender();
  const [q, setQ] = useState("");
  const [results, setResults] = useState<{ retrieval: string; results: { location: string; score: number; excerpt?: string; text?: string; evidence: EvidenceRef }[] }>();
  const [error, setError] = useState<Error>();
  const [busy, setBusy] = useState(false);
  async function run(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      setResults(await api(`/tenders/${tenderId}/search?q=${encodeURIComponent(q)}`));
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel" aria-labelledby="s-h">
      <h2 id="s-h">Search the bid documents</h2>
      <form className="row" onSubmit={run} role="search">
        <label className="sr-only" htmlFor="q">
          Search text
        </label>
        <input id="q" value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. warranty period from handover" minLength={2} style={{ flex: 1, minWidth: 220 }} />
        <button type="submit" disabled={busy || q.length < 2}>
          Search
        </button>
      </form>
      {error && <ErrorNotice error={error} />}
      {results && (
        <div style={{ marginTop: "0.6rem" }}>
          <p className="small muted">Retrieval: {results.retrieval}. {results.results.length} passages.</p>
          {results.results.length === 0 ? (
            <Empty>No passage matches. Try different words.</Empty>
          ) : (
            <ol className="stack" style={{ paddingLeft: "1.2rem" }}>
              {results.results.map((r, i) => (
                <li key={i}>
                  <Cite evidence={r.evidence} />
                  <div className="small">{r.evidence.excerpt || r.excerpt || r.text}</div>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </section>
  );
}

export function Documents() {
  const { tenderId, tick, refresh } = useTender();
  const docs = useApi<DocumentItem[]>(`/tenders/${tenderId}/documents`, [tick]);
  const open = useOpenDocument();
  const [message, setMessage] = useState<string>();
  const [showSuperseded, setShowSuperseded] = useState(true);

  const groups = useMemo(() => {
    const m = new Map<string, DocumentItem[]>();
    for (const d of docs.data ?? []) {
      if (!showSuperseded && d.status !== "active") continue;
      const k = d.supplier ?? "Tender documents and correspondence";
      m.set(k, [...(m.get(k) ?? []), d]);
    }
    return [...m.entries()].sort((a, b) => (a[0].startsWith("Tender") ? -1 : b[0].startsWith("Tender") ? 1 : a[0].localeCompare(b[0])));
  }, [docs.data, showSuperseded]);

  return (
    <>
      <PageHead title="Documents" intro="Originals with fingerprints, revisions and extraction warnings. Select a document to read it at the cited location." />
      {docs.data && (
        <UploadForm
          docs={docs.data}
          onDone={(r) => {
            const dup = r.results.filter((x) => x.duplicate).length;
            setMessage(`${r.results.length} file(s) processed${dup ? `, ${dup} already present (not stored twice)` : ""}. Tender is now version ${r.version}; earlier results are marked stale.`);
            refresh();
          }}
        />
      )}
      {message && (
        <div className="notice ok" role="status">
          {message}
        </div>
      )}
      <Search />
      <section className="panel" aria-labelledby="d-h">
        <header>
          <h2 id="d-h">Document register</h2>
          <label className="row small">
            <input type="checkbox" checked={showSuperseded} onChange={(e) => setShowSuperseded(e.target.checked)} /> Show superseded revisions
          </label>
        </header>
        {docs.loading && !docs.data && <Loading lines={8} />}
        {docs.error && <ErrorNotice error={docs.error} retry={docs.reload} />}
        {docs.data?.length === 0 && <Empty>No documents yet. Upload the tender documents and bids above.</Empty>}
        {groups.map(([group, items]) => (
          <div key={group} style={{ marginBottom: "1rem" }}>
            <h3 style={{ margin: "0.4rem 0" }}>
              {group} <span className="muted small">({items.length})</span>
            </h3>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Document</th>
                    <th>Type</th>
                    <th className="num">Rev</th>
                    <th>Status</th>
                    <th>Checks</th>
                    <th>Fingerprint</th>
                    <th>Uploaded</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((d) => (
                    <tr key={d.id}>
                      <td>
                        <button className="link" onClick={() => open({ documentId: d.id })}>
                          {d.filename}
                        </button>
                        {d.title && d.title !== d.filename && <div className="small muted">{d.title}</div>}
                      </td>
                      <td>{humanise(d.doc_type)}</td>
                      <td className="num">{d.revision}</td>
                      <td>
                        <State value={d.status === "active" ? "neutral" : d.status} label={d.status} />
                      </td>
                      <td className="small">
                        {d.warnings.length === 0 && d.unreadable_pages.length === 0 ? (
                          <span className="muted">no warnings</span>
                        ) : (
                          <>
                            {d.unreadable_pages.length > 0 && <div>Unreadable pages: {d.unreadable_pages.join(", ")}</div>}
                            {d.warnings.map((w, i) => (
                              <div key={i}>{w}</div>
                            ))}
                          </>
                        )}
                      </td>
                      <td>
                        <code title={d.sha256}>{d.sha256.slice(0, 12)}</code>
                      </td>
                      <td className="small nowrap">
                        {dateTime(d.uploaded_at)}
                        <div className="muted">{d.uploaded_by}</div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ))}
      </section>
    </>
  );
}
