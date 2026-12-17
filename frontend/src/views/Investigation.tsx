import { useEffect, useState } from "react";
import { post, useApi } from "../api";
import { useTender } from "../App";
import { Cites } from "../components/Evidence";
import { Empty, ErrorNotice, Loading, PageHead, State } from "../components/common";
import { dateTime, humanise } from "../format";
import { useEvaluation } from "../hooks";
import type { RunDetail, RunStep, RunSummary } from "../types";

function StepItem({ s }: { s: RunStep }) {
  const summary = s.outcome ? Object.entries(s.outcome).filter(([, v]) => typeof v !== "object" || v === null) : [];
  return (
    <li className={s.kind}>
      <div className="row" style={{ gap: "0.4rem" }}>
        <strong>{humanise(s.node)}</strong>
        <span className="mono small">{s.name}</span>
        <State value={s.status} />
        <span className="meta">
          #{s.seq} · {s.kind}
          {s.latency_ms !== null ? ` · ${s.latency_ms} ms` : ""}
        </span>
      </div>
      {summary.length > 0 && (
        <div className="small muted">
          {summary
            .slice(0, 5)
            .map(([k, v]) => `${humanise(k)}: ${String(v)}`)
            .join(" · ")}
        </div>
      )}
      {(s.arguments || s.outcome) && (
        <details>
          <summary>Arguments and result</summary>
          <pre>{JSON.stringify({ arguments: s.arguments, outcome: s.outcome }, null, 2)}</pre>
        </details>
      )}
    </li>
  );
}

interface InvestigationIssue {
  supplier: string;
  requirement_id: string | null;
  status: string;
  conclusion?: string;
  summary: string;
  evidence_ids: string[];
  uncertainty: string;
  missing_facts: string[];
  clarification_id?: string | null;
}

interface Figure {
  supplier: string;
  metric: string;
  value: string | null;
  basis: string;
  evidence_ids: string[];
}

interface InvestigationOutput {
  answer?: string | null;
  issues: InvestigationIssue[];
  figures?: Figure[];
  eligible_bidders?: string[] | null;
  action: string;
  escalation_reason: string | null;
  explanation: string;
}

function InvestigationResult({ inv }: { inv: Record<string, unknown> }) {
  const result = inv.result as InvestigationOutput | undefined;
  const question = typeof inv.question === "string" ? inv.question : null;
  return (
    <div className="stack">
      <div className="row">
        <span>Policy:</span>
        <span className="tag">{String(inv.policy)}</span>
        <State value={String(inv.status)} />
        {typeof inv.fallback_after === "string" && <span className="notice warn small" style={{ margin: 0 }}>Model attempt ended ({inv.fallback_after}); deterministic fallback used and labelled.</span>}
      </div>
      {question && (
        <p className="small">
          <strong>Question:</strong> {question}
        </p>
      )}
      {result && (
        <>
          {result.answer && (
            <p>
              <strong>Answer:</strong> {result.answer}
            </p>
          )}
          {result.eligible_bidders && (
            <p className="small">
              <strong>Eligible under the scenario asked about:</strong> {result.eligible_bidders.length ? result.eligible_bidders.join(", ") : "none"}
            </p>
          )}
          {result.figures && result.figures.length > 0 && (
            <ul className="small">
              {result.figures.map((f, k) => (
                <li key={k}>
                  {f.supplier}: {humanise(String(f.metric ?? "").replace(/_aed$/, ""))} {f.value ? `AED ${f.value}` : "unknown"} <span className="tag">{String(f.basis ?? "").replace("_", "-")}</span>
                </li>
              ))}
            </ul>
          )}
          <p>
            <strong>Action:</strong> {humanise(result.action)}
            {result.escalation_reason && (
              <>
                {" "}
                · <strong>Escalation:</strong> {result.escalation_reason}
              </>
            )}
          </p>
          <p className="small">{result.explanation}</p>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Bidder</th>
                  <th>Requirement</th>
                  <th>Outcome</th>
                  <th>Uncertainty</th>
                  <th>Summary</th>
                  <th>Missing facts</th>
                  <th>Draft</th>
                </tr>
              </thead>
              <tbody>
                {(result.issues ?? []).map((i, k) => (
                  <tr key={k}>
                    <td>{i.supplier}</td>
                    <td className="mono small">{i.requirement_id ?? "finding"}</td>
                    <td>
                      <State value={i.status === "resolved" ? (i.conclusion === "does_not_meet" ? "fail" : "pass") : i.status === "escalate" ? "escalate" : "unknown"} label={i.status === "resolved" && i.conclusion ? humanise(i.conclusion) : i.status} />
                    </td>
                    <td>{i.uncertainty}</td>
                    <td className="small">
                      {i.summary}
                      <div className="mono muted">{(i.evidence_ids ?? []).join(" ")}</div>
                    </td>
                    <td className="small">{(i.missing_facts ?? []).join(", ") || "-"}</td>
                    <td className="mono small">{i.clarification_id ? <span title="Stored draft; review it under Clarifications">{i.clarification_id.slice(0, 8)}</span> : "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

export function Investigation() {
  const { tenderId, tick, refresh, user } = useTender();
  const ev = useEvaluation();
  const runs = useApi<RunSummary[]>(`/tenders/${tenderId}/runs`, [tick]);
  const [runId, setRunId] = useState<string>();
  const activeId = runId ?? runs.data?.[0]?.id;
  const run = useApi<RunDetail>(activeId ? `/tenders/${tenderId}/runs/${activeId}` : null, [tick]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const [question, setQuestion] = useState("");
  const [limit, setLimit] = useState("0.05");
  const [authorised, setAuthorised] = useState(false);

  useEffect(() => {
    setRunId(undefined);
    setQuestion("");
  }, [tenderId]);
  // A spending authorisation applies to one run only.
  useEffect(() => {
    setAuthorised(false);
    setLimit("0.05");
  }, [activeId]);
  const q = question.trim();
  const questionTooShort = q.length > 0 && q.length < 5;
  const limitValue = Number(limit);
  const limitValid = limit.trim() !== "" && Number.isFinite(limitValue) && limitValue >= 0.01 && limitValue <= 1;

  async function act(path: string, body: unknown = {}) {
    setBusy(true);
    setError(undefined);
    try {
      const r = await post<RunSummary>(path, body);
      if (r?.id) setRunId(r.id);
      refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  }

  const e = ev.data?.evaluation;
  const d = run.data;
  return (
    <>
      <PageHead
        title="Contract and investigation"
        intro="Contract exceptions by bidder, then each analysis run as a timeline of the supervisor, specialists, tool calls and decisions."
        actions={
          <form
            className="row"
            onSubmit={(ev) => {
              ev.preventDefault();
              if (questionTooShort) return;
              act(`/tenders/${tenderId}/runs`, { pause_before_investigation: false, question: q || null });
            }}
          >
            <label className="row small">
              <span>Question for the investigator (optional)</span>
              <input
                value={question}
                maxLength={500}
                onChange={(ev) => setQuestion(ev.target.value)}
                placeholder="e.g. Is installation priced in every bid?"
                aria-invalid={questionTooShort}
                aria-describedby="q-hint"
                style={{ minWidth: "18rem" }}
              />
            </label>
            <span id="q-hint" className={`small ${questionTooShort ? "" : "muted"}`}>
              {questionTooShort ? "A question needs at least 5 characters." : "5 to 500 characters; leave empty to review all open issues."}
            </span>
            <button className="primary" type="submit" disabled={busy || !user?.can_submit || questionTooShort}>
              Run analysis
            </button>
          </form>
        }
      />
      {error && <ErrorNotice error={error} />}
      <section className="panel" aria-labelledby="ce-h">
        <h2 id="ce-h">Contract exceptions</h2>
        {ev.loading && !e && <Loading />}
        {e && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Bidder</th>
                  <th>Warranty</th>
                  <th>Contract risk score</th>
                  <th>Deductions</th>
                  <th>Findings</th>
                </tr>
              </thead>
              <tbody>
                {e.suppliers.map((s) => {
                  const w = s.requirements.find((r) => r.id === "R-WARRANTY");
                  const risk = s.scores.find((x) => x.criterion === "contract_risk");
                  const findings = [...s.findings, ...e.findings.filter((f) => f.supplier === s.supplier)].filter((f, i, all) => all.findIndex((g) => g.type === f.type && g.message === f.message) === i);
                  return (
                    <tr key={s.supplier}>
                      <th scope="row">{s.supplier}</th>
                      <td>
                        {w ? <State value={w.state} /> : "-"}
                        {w && w.state !== "pass" && <div className="small">{w.detail}</div>}
                        {w && <Cites evidence={w.evidence} max={2} />}
                      </td>
                      <td className="num">{risk ? risk.low : <span className="muted">not scored</span>}</td>
                      <td className="small">{risk?.basis ?? "-"}</td>
                      <td className="small">
                        {findings.length === 0
                          ? "-"
                          : findings.map((f, i) => (
                              <div key={i}>
                                <strong>{humanise(f.type)}</strong>: {f.message} <Cites evidence={f.evidence} max={1} />
                              </div>
                            ))}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <div className="grid-2" style={{ gridTemplateColumns: "minmax(260px, 1fr) minmax(0, 2.4fr)" }}>
        <section className="panel" aria-labelledby="r-h">
          <h2 id="r-h">Runs</h2>
          {runs.loading && !runs.data && <Loading />}
          {runs.error && <ErrorNotice error={runs.error} retry={runs.reload} />}
          {runs.data?.length === 0 && <Empty>No runs yet. Start an analysis.</Empty>}
          <ol className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>
            {runs.data?.map((r) => (
              <li key={r.id}>
                <button style={{ width: "100%", justifyContent: "space-between", textAlign: "left" }} aria-current={r.id === activeId ? "true" : undefined} onClick={() => setRunId(r.id)} className={r.id === activeId ? "primary" : undefined}>
                  <span>
                    {humanise(r.trigger)} · v{r.tender_version}
                    <span className="small" style={{ display: "block", opacity: 0.85 }}>
                      {dateTime(r.created_at)} · {r.mode}
                    </span>
                  </span>
                  <span className="small">{r.stale ? "stale" : r.status.replace(/_/g, " ")}</span>
                </button>
              </li>
            ))}
          </ol>
        </section>
        <section className="panel" aria-labelledby="t-h">
          {run.loading && !d && <Loading lines={6} />}
          {run.error && <ErrorNotice error={run.error} retry={run.reload} />}
          {!activeId && <Empty>Select a run.</Empty>}
          {d && (
            <>
              <header>
                <h2 id="t-h">Run {d.id.slice(0, 8)}</h2>
                <span className="row">
                  <State value={d.stale ? "stale" : d.status} label={d.stale ? `stale (${d.status.replace(/_/g, " ")})` : undefined} />
                  <span className={`tag mode-${d.mode}`}>{d.mode}</span>
                </span>
              </header>
              <p className="small muted">
                {humanise(d.trigger)} by {d.created_by} on tender version {d.tender_version}
                {d.parent_run_id ? ` · follows run ${d.parent_run_id.slice(0, 8)}` : ""}
                {d.stale_reason ? ` · ${d.stale_reason}` : ""}
              </p>
              {d.error && <div className="notice error">{d.error}</div>}
              <div className="row" style={{ margin: "0.4rem 0 0.8rem" }}>
                {d.status === "paused" && !d.stale && (
                  <>
                    {d.mode === "live" && (
                      <fieldset className="row small" style={{ border: "1px solid var(--line, #ccc)", padding: "0.3rem 0.6rem" }}>
                        <legend>Paid model investigation</legend>
                        <label className="row">
                          <span>Spending limit (USD)</span>
                          <input
                            type="number"
                            min="0.01"
                            max="1"
                            step="0.01"
                            required
                            value={limit}
                            aria-invalid={!limitValid}
                            onChange={(ev) => setLimit(ev.target.value)}
                            style={{ width: "5rem" }}
                          />
                        </label>
                        <label className="row">
                          <input type="checkbox" checked={authorised} onChange={(ev) => setAuthorised(ev.target.checked)} />
                          <span>I authorise paid model calls up to this limit</span>
                        </label>
                        <span id="paid-hint" className="muted">
                          {limitValid ? "Applies to this run only." : "Enter a limit between 0.01 and 1.00."}
                        </span>
                      </fieldset>
                    )}
                    <button
                      className="primary"
                      disabled={busy || !user?.can_submit || (d.mode === "live" && !(authorised && limitValid))}
                      aria-describedby={d.mode === "live" ? "paid-hint" : undefined}
                      onClick={() =>
                        act(
                          `/tenders/${tenderId}/runs/${d.id}/resume`,
                          d.mode === "live" ? { skip_investigation: false, confirm_paid: true, paid_max_usd: limitValue } : { skip_investigation: false },
                        )
                      }
                    >
                      Resume investigation
                    </button>
                    <button disabled={busy || !user?.can_submit} onClick={() => act(`/tenders/${tenderId}/runs/${d.id}/resume`, { skip_investigation: true })}>
                      Resume without investigation
                    </button>
                  </>
                )}
                {(d.status === "queued" || d.status === "running") && (
                  <button disabled={busy || !user?.can_submit} onClick={() => act(`/tenders/${tenderId}/runs/${d.id}/pause`)}>
                    Request pause
                  </button>
                )}
                <button disabled={busy || !user?.can_submit} onClick={() => act(`/tenders/${tenderId}/runs/${d.id}/restart`)}>
                  Restart as a new run
                </button>
              </div>
              {d.pending_interrupt && (
                <div className="notice warn">
                  Waiting for a human: {String(d.pending_interrupt.type) === "approval" ? "approval decision (see Approvals)" : String(d.pending_interrupt.reason ?? "paused")}
                </div>
              )}
              {d.result?.investigation && (
                <section style={{ marginBottom: "1rem" }}>
                  <h3 style={{ marginBottom: "0.4rem" }}>Investigation result</h3>
                  <InvestigationResult inv={d.result.investigation} />
                </section>
              )}
              <h3 style={{ marginBottom: "0.4rem" }}>Timeline ({d.steps.length} steps)</h3>
              <p className="small muted">Recorded actions only: node, tool, arguments, result summary, status and latency. No private model reasoning is stored.</p>
              <ol className="timeline">
                {d.steps.map((s) => (
                  <StepItem key={s.seq} s={s} />
                ))}
              </ol>
            </>
          )}
        </section>
      </div>
    </>
  );
}
