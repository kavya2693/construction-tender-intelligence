import { useEffect, useRef, useState } from "react";
import { fileUrl, useApi } from "../api";
import { evidenceLabel, humanise } from "../format";
import type { DocumentDetail, EvidenceRef, Segment, SheetCell } from "../types";
import { ErrorNotice, Loading, State } from "./common";

function matches(seg: Segment, ev?: EvidenceRef): boolean {
  if (!ev) return false;
  const loc = seg.locator as Record<string, unknown>;
  if (ev.kind === "pdf_page") return loc.page === ev.page;
  if (ev.kind === "docx_section") return loc.section === ev.section;
  if (ev.kind === "xlsx_cell") return loc.sheet === ev.sheet;
  if (ev.kind === "message") return true;
  if (ev.kind === "csv_row") return String(loc.row ?? "") === String(ev.cell ?? "") || seg.text.includes(ev.excerpt);
  return false;
}

function Highlighted({ text, excerpt }: { text: string; excerpt?: string }) {
  const needle = excerpt?.split("\n")[0]?.trim().slice(0, 120);
  if (!needle || needle.length < 3) return <>{text}</>;
  const i = text.indexOf(needle);
  if (i < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, i)}
      <mark>{text.slice(i, i + needle.length)}</mark>
      {text.slice(i + needle.length)}
    </>
  );
}

function locatorLabel(seg: Segment): string {
  const l = seg.locator as Record<string, unknown>;
  if (l.page) return `Page ${l.page}${(seg.data as { ocr?: boolean } | null)?.ocr ? " (OCR)" : ""}`;
  if (l.section) return `Section: ${l.section}`;
  if (l.sheet) return `Sheet: ${l.sheet}`;
  if (l.row) return `Row ${l.row}`;
  return humanise(seg.kind);
}

function Sheets({ tenderId, docId, target }: { tenderId: string; docId: string; target?: EvidenceRef }) {
  const { data, error, loading } = useApi<{ sheets: { name: string; rows: SheetCell[][] }[]; note: string }>(`/tenders/${tenderId}/documents/${docId}/sheets`);
  const wrapRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // The grid arrives after the drawer opens, so the cited cell is brought into view here.
    wrapRef.current?.querySelector("td.target")?.scrollIntoView?.({ block: "center", inline: "center" });
  }, [data, target?.cell, target?.sheet]);
  if (loading) return <Loading />;
  if (error) return <ErrorNotice error={error} />;
  if (!data) return null;
  return (
    <div className="stack" ref={wrapRef}>
      <p className="small muted">{data.note}</p>
      {data.sheets.map((s) => (
        <section key={s.name} aria-label={`Sheet ${s.name}`}>
          <h3 style={{ margin: "0.4rem 0" }}>
            {s.name} {target?.sheet === s.name && <span className="tag">cited</span>}
          </h3>
          <div className="table-wrap">
            <table className="sheet">
              <tbody>
                {s.rows.map((r, i) => (
                  <tr key={i}>
                    {r.map((c) => (
                      <td key={c.ref} title={c.ref} className={[target?.sheet === s.name && target?.cell === c.ref ? "target" : "", c.formula ? "formula" : ""].join(" ")} data-ref={c.ref}>
                        {c.value ?? ""}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </div>
  );
}

export function DocumentViewer({ tenderId, documentId, evidence, onClose, onNavigate }: { tenderId: string; documentId: string; evidence?: EvidenceRef; onClose: () => void; onNavigate: (id: string) => void }) {
  const { data, error, loading } = useApi<DocumentDetail>(`/tenders/${tenderId}/documents/${documentId}`);
  const closeRef = useRef<HTMLButtonElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const [showFacts, setShowFacts] = useState(false);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      previous?.focus?.();
    };
  }, [onClose]);

  useEffect(() => {
    const el = bodyRef.current?.querySelector(".segment.target, td.target");
    el?.scrollIntoView?.({ block: "center" });
  }, [data]);

  const doc = data?.document;
  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-modal="true" aria-labelledby="viewer-title">
        <header>
          <div>
            <h2 id="viewer-title">{doc?.filename ?? "Document"}</h2>
            {doc && (
              <div className="row small muted" style={{ marginTop: "0.25rem" }}>
                <span>{humanise(doc.doc_type)}</span>
                {doc.supplier && <span>· {doc.supplier}</span>}
                <span>· revision {doc.revision}</span>
                <State value={doc.status === "active" ? "neutral" : doc.status} label={doc.status} />
              </div>
            )}
            {evidence && (
              <p className="small" style={{ marginTop: "0.35rem" }}>
                Cited location: <strong>{evidenceLabel(evidence)}</strong>
              </p>
            )}
          </div>
          <div className="row">
            {doc && (
              <a className="button" href={fileUrl(tenderId, doc.id, evidence?.page)} target="_blank" rel="noreferrer noopener">
                {doc.suffix === ".pdf" ? "Open original" : "Download original"}
              </a>
            )}
            <button ref={closeRef} onClick={onClose} aria-label="Close document viewer">
              Close
            </button>
          </div>
        </header>
        <div className="body" ref={bodyRef}>
          {loading && <Loading lines={6} />}
          {error && <ErrorNotice error={error} />}
          {data && doc && (
            <>
              {(data.older_revisions.length > 0 || data.newer_revisions.length > 0) && (
                <div className="notice">
                  {data.newer_revisions.map((r) => (
                    <div key={r.id}>
                      Superseded by{" "}
                      <button className="link" onClick={() => onNavigate(r.id)}>
                        {r.filename} (revision {r.revision})
                      </button>
                    </div>
                  ))}
                  {data.older_revisions.map((r) => (
                    <div key={r.id}>
                      Previous revision:{" "}
                      <button className="link" onClick={() => onNavigate(r.id)}>
                        {r.filename} (revision {r.revision}, {r.status})
                      </button>
                    </div>
                  ))}
                </div>
              )}
              {doc.warnings.length > 0 && (
                <div className="notice warn">
                  {doc.warnings.map((w, i) => (
                    <div key={i}>{w}</div>
                  ))}
                </div>
              )}
              {doc.unreadable_pages.length > 0 && <div className="notice warn">Scanned pages for human review (no reliable text layer; values not extracted): {doc.unreadable_pages.join(", ")}</div>}
              {doc.suffix === ".xlsx" ? (
                <Sheets tenderId={tenderId} docId={doc.id} target={evidence} />
              ) : (
                data.segments.map((s) => {
                  const target = matches(s, evidence);
                  return (
                    <div key={s.ordinal} className={`segment${target ? " target" : ""}`}>
                      <div>{locatorLabel(s)}</div>
                      <pre>{target ? <Highlighted text={s.text} excerpt={evidence?.excerpt} /> : s.text || "(no extractable text)"}</pre>
                    </div>
                  );
                })
              )}
              {data.facts.length > 0 && (
                <section style={{ marginTop: "0.8rem" }}>
                  <button onClick={() => setShowFacts((v) => !v)} aria-expanded={showFacts}>
                    {showFacts ? "Hide" : "Show"} {data.facts.length} extracted facts
                  </button>
                  {showFacts && (
                    <div className="table-wrap" style={{ marginTop: "0.5rem" }}>
                      <table>
                        <thead>
                          <tr>
                            <th>Fact</th>
                            <th>Normalised</th>
                            <th>Original text</th>
                          </tr>
                        </thead>
                        <tbody>
                          {data.facts.map((f, i) => (
                            <tr key={i}>
                              <td className="mono">{f.key}</td>
                              <td>
                                {String(f.value)} {f.unit ?? ""}
                                {f.note && <div className="small muted">{f.note}</div>}
                              </td>
                              <td className="small">{f.raw}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </aside>
    </>
  );
}
