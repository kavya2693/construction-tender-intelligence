import { useState } from "react";
import type { FormEvent } from "react";
import { api, patch, useApi } from "../api";
import { useTender } from "../App";
import { Cites } from "../components/Evidence";
import { Empty, ErrorNotice, Loading, PageHead, State } from "../components/common";
import { aed, dateTime } from "../format";
import type { Clarification, Comparison, DocumentItem, RunDetail, RunSummary } from "../types";

function Draft({ c, onChange }: { c: Clarification; onChange: () => void }) {
  const { tenderId, user } = useTender();
  const [text, setText] = useState(c.question);
  const [error, setError] = useState<Error>();
  const dirty = text !== c.question;
  async function save(body: Record<string, string>) {
    setError(undefined);
    try {
      await patch(`/tenders/${tenderId}/clarifications/${c.id}`, body);
      onChange();
    } catch (e) {
      setError(e as Error);
    }
  }
  return (
    <article className="panel" style={{ marginBottom: "0.6rem" }} aria-label={`Clarification to ${c.supplier} on ${c.requirement_id}`}>
      <header>
        <h3>
          {c.supplier} · <span className="mono">{c.requirement_id}</span>
        </h3>
        <span className="row">
          <State value={c.status === "draft" ? "draft" : c.status === "answered" ? "pass" : c.status === "withdrawn" ? "superseded" : "pending"} label={c.status.replace("_", " ")} />
          <span className="small muted">drafted by {c.drafted_by}</span>
        </span>
      </header>
      <p className="small muted">{c.subject}</p>
      <label className="field">
        <span>Question to the bidder</span>
        <textarea value={text} onChange={(e) => setText(e.target.value)} disabled={!user?.can_submit || c.status !== "draft"} />
      </label>
      <div className="row small" style={{ margin: "0.3rem 0" }}>
        Cited: <Cites evidence={c.evidence} />
      </div>
      <div className="row">
        {dirty && (
          <button className="primary" onClick={() => save({ question: text })}>
            Save wording
          </button>
        )}
        {c.status === "draft" && (
          <button onClick={() => save({ status: "marked_sent" })} disabled={!user?.can_submit || dirty}>
            Mark as sent outside the system
          </button>
        )}
        {c.status === "marked_sent" && (
          <button onClick={() => save({ status: "answered" })} disabled={!user?.can_submit}>
            Mark answered
          </button>
        )}
        {c.status !== "withdrawn" && c.status !== "answered" && (
          <button className="danger" onClick={() => save({ status: "withdrawn" })} disabled={!user?.can_submit}>
            Withdraw
          </button>
        )}
      </div>
      {error && <ErrorNotice error={error} />}
    </article>
  );
}

export function ComparisonTable({ c }: { c: Comparison }) {
  const changed = c.suppliers.filter((s) => s.requirement_changes.length || s.rank[0] !== s.rank[1] || s.eligibility[0] !== s.eligibility[1] || s.acquisition[0] !== s.acquisition[1]);
  return (
    <div className="stack">
      <dl className="facts">
        <dt>Recommended</dt>
        <dd>
          <span className="diff-before">{c.recommended[0] ?? "none"}</span>
          <span className="arrow">→</span>
          <strong>{c.recommended[1] ?? "none"}</strong>
        </dd>
        <dt>Ranking</dt>
        <dd>
          <span className="diff-before">{c.ranking[0].join(", ") || "none"}</span>
          <span className="arrow">→</span>
          {c.ranking[1].join(", ") || "none"}
        </dd>
        <dt>Best five-year value</dt>
        <dd>
          <span className="diff-before">{c.best_five_year_value[0] ?? "none"}</span>
          <span className="arrow">→</span>
          {c.best_five_year_value[1] ?? "none"}
        </dd>
      </dl>
      {changed.length === 0 ? (
        <p className="muted">No bidder-level changes.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Bidder</th>
                <th>Eligibility</th>
                <th>Rank</th>
                <th className="num">Acquisition AED</th>
                <th className="num">5-year ownership AED</th>
                <th>Requirement changes and evidence</th>
              </tr>
            </thead>
            <tbody>
              {changed.map((s) => (
                <tr key={s.supplier}>
                  <th scope="row">{s.supplier}</th>
                  <td className="nowrap">
                    {s.eligibility[0]} <span className="arrow">→</span> <State value={s.eligibility[1] ?? "unknown"} />
                  </td>
                  <td className="nowrap">
                    {s.rank[0] ?? "-"} <span className="arrow">→</span> {s.rank[1] ?? "-"}
                  </td>
                  <td className="num">
                    <span className="diff-before">{aed(s.acquisition[0])}</span>
                    <br />
                    {aed(s.acquisition[1])}
                  </td>
                  <td className="num">
                    <span className="diff-before">{aed(s.ownership[0])}</span>
                    <br />
                    {aed(s.ownership[1])}
                  </td>
                  <td className="small">
                    {s.requirement_changes.map((r) => (
                      <div key={r.id} style={{ marginBottom: "0.3rem" }}>
                        <span className="mono">{r.id}</span> {r.before} <span className="arrow">→</span> <State value={r.after ?? "unknown"} /> <Cites evidence={r.evidence} max={2} />
                      </div>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function AmendmentForm({ onDone }: { onDone: (runId: string) => void }) {
  const { tenderId, tender, user } = useTender();
  const [supplier, setSupplier] = useState(tender.suppliers[0]?.name ?? "");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(undefined);
    const fd = new FormData();
    fd.append("file", file);
    fd.append("supplier_name", supplier);
    try {
      const r = await api<{ document: DocumentItem; run: RunSummary }>(`/tenders/${tenderId}/amendments`, { method: "POST", body: fd });
      (e.target as HTMLFormElement).reset();
      setFile(null);
      onDone(r.run.id);
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={submit} className="stack">
      <div className="form-grid">
        <label className="field">
          <span>Bidder</span>
          <select value={supplier} onChange={(e) => setSupplier(e.target.value)}>
            {tender.suppliers.map((s) => (
              <option key={s.id}>{s.name}</option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Revised document or clarification reply</span>
          <input type="file" accept=".pdf,.docx,.xlsx,.eml,.csv,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} required />
        </label>
        <div>
          <button className="primary" type="submit" disabled={busy || !file || !user?.can_submit}>
            {busy ? "Re-analysing…" : "Upload and re-analyse"}
          </button>
        </div>
      </div>
      <p className="small muted">A revised quotation replaces the bidder&apos;s previous quotation. Earlier results become stale, only this bidder is re-extracted, and the new recommendation needs a fresh approval.</p>
      {error && <ErrorNotice error={error} />}
    </form>
  );
}

export function Clarifications() {
  const { tenderId, tick, refresh } = useTender();
  const list = useApi<Clarification[]>(`/tenders/${tenderId}/clarifications`, [tick]);
  const runs = useApi<RunSummary[]>(`/tenders/${tenderId}/runs`, [tick]);
  const [focusRun, setFocusRun] = useState<string>();
  const amendmentRun = focusRun ?? runs.data?.find((r) => r.parent_run_id)?.id;
  const detail = useApi<RunDetail>(amendmentRun ? `/tenders/${tenderId}/runs/${amendmentRun}` : null, [tick]);

  const open = (list.data ?? []).filter((c) => c.status === "draft" || c.status === "marked_sent");
  const closed = (list.data ?? []).filter((c) => !(c.status === "draft" || c.status === "marked_sent"));
  return (
    <>
      <PageHead title="Clarifications and amendments" intro="Draft questions for unresolved mandatory items. The application never sends messages: a buyer reviews, edits and sends them through the normal channel." />
      <section className="panel" aria-labelledby="cl-h">
        <h2 id="cl-h">Open clarifications ({open.length})</h2>
        {list.loading && !list.data && <Loading />}
        {list.error && <ErrorNotice error={list.error} retry={list.reload} />}
        {list.data && open.length === 0 && <Empty>No open clarifications. Run an analysis to draft questions for unresolved items.</Empty>}
        {open.map((c) => (
          <Draft key={c.id} c={c} onChange={refresh} />
        ))}
        {closed.length > 0 && (
          <details>
            <summary>{closed.length} answered or withdrawn</summary>
            {closed.map((c) => (
              <p key={c.id} className="small">
                {c.supplier} · {c.requirement_id} · {c.status} · {dateTime(c.created_at)}
              </p>
            ))}
          </details>
        )}
      </section>
      <section className="panel" aria-labelledby="am-h">
        <h2 id="am-h">Record an amendment</h2>
        <AmendmentForm
          onDone={(id) => {
            setFocusRun(id);
            refresh();
          }}
        />
      </section>
      <section className="panel" aria-labelledby="ba-h">
        <h2 id="ba-h">Before and after</h2>
        {!amendmentRun && <Empty>No amendment has been analysed yet.</Empty>}
        {detail.loading && !detail.data && <Loading />}
        {detail.error && <ErrorNotice error={detail.error} />}
        {detail.data && (
          <>
            <p className="small muted">
              Run {detail.data.id.slice(0, 8)} (tender version {detail.data.tender_version}) compared with run {detail.data.parent_run_id?.slice(0, 8)}. Status: {detail.data.status.replace(/_/g, " ")}
              {detail.data.stale ? " (stale)" : ""}.
            </p>
            {detail.data.comparison ? <ComparisonTable c={detail.data.comparison} /> : <p className="muted">No earlier result to compare with.</p>}
          </>
        )}
      </section>
    </>
  );
}
