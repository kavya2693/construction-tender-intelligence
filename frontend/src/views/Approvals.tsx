import { useState } from "react";
import { ApiError, post, useApi } from "../api";
import { useTender } from "../App";
import { Empty, ErrorNotice, Loading, PageHead, State } from "../components/common";
import { aed, dateTime } from "../format";
import type { RunDetail, RunSummary } from "../types";

interface ApprovalRow {
  run_id: string;
  reviewer: string;
  role: string;
  decision: string;
  comment: string;
  tender_version: number;
  recommendation_hash: string;
  authority_limit: string | null;
  decided_at: string;
}

function DecisionForm({ run, onDone }: { run: RunSummary; onDone: () => void }) {
  const { tenderId, user } = useTender();
  const detail = useApi<RunDetail>(`/tenders/${tenderId}/runs/${run.id}`);
  const [comment, setComment] = useState("");
  const [error, setError] = useState<ApiError | Error>();
  const [busy, setBusy] = useState(false);

  async function decide(decision: "approve" | "reject" | "request_clarification") {
    setBusy(true);
    setError(undefined);
    try {
      await post(`/tenders/${tenderId}/runs/${run.id}/decision`, { decision, recommendation_hash: run.recommendation_hash, tender_version: run.tender_version, comment });
      onDone();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  }
  const rec = run.recommendation;
  const acq = detail.data?.result?.recommended_acquisition;
  return (
    <article className="panel" aria-label={`Pending decision for run ${run.id.slice(0, 8)}`}>
      <header>
        <h3>
          {rec.supplier ?? "No eligible bid"} <span className="muted small">· {rec.status?.replace(/_/g, " ")}</span>
        </h3>
        {run.stale ? <State value="stale" /> : <State value="awaiting_approval" label="awaiting decision" />}
      </header>
      <p>{rec.narrative}</p>
      <dl className="facts small">
        <dt>Run</dt>
        <dd>
          {run.id.slice(0, 8)} · {run.trigger} · {run.mode} · {dateTime(run.created_at)}
        </dd>
        <dt>Bound to</dt>
        <dd>
          tender version {run.tender_version}, hash <code>{run.recommendation_hash?.slice(0, 16)}</code>
        </dd>
        <dt>Recommended acquisition</dt>
        <dd>{acq ? `AED ${aed(acq)}` : "-"}</dd>
      </dl>
      {run.stale ? (
        <div className="notice warn">This recommendation was made on an older tender version ({run.stale_reason ?? "documents or parameters changed"}). It cannot be approved; start a new run.</div>
      ) : (
        <>
          <label className="field" style={{ marginTop: "0.5rem" }}>
            <span>Comment (recorded in the audit trail)</span>
            <textarea value={comment} onChange={(e) => setComment(e.target.value)} maxLength={2000} />
          </label>
          <div className="row" style={{ marginTop: "0.5rem" }}>
            <button className="primary" onClick={() => decide("approve")} disabled={busy || !user?.can_approve || rec.status === "no_eligible_bid"}>
              Approve recommendation
            </button>
            <button onClick={() => decide("request_clarification")} disabled={busy || !user?.can_submit}>
              Request clarification
            </button>
            <button className="danger" onClick={() => decide("reject")} disabled={busy || !user?.can_approve}>
              Reject
            </button>
          </div>
          <p className="small muted">
            Acting as {user?.display ?? "unknown"} ({user?.role}
            {user?.authority_limit_aed ? `, authority up to AED ${aed(user.authority_limit_aed)}` : ""}). {!user?.can_approve && "This role cannot approve or reject; switch demo role in the top bar."} Approval records a decision only; it does not award a contract or contact a supplier.
          </p>
        </>
      )}
      {error && (
        <div className="notice error" role="alert">
          <strong>Decision refused{error instanceof ApiError && error.code ? ` (${error.code.replace(/_/g, " ")})` : ""}:</strong> {error.message}
        </div>
      )}
    </article>
  );
}

export function Approvals() {
  const { tenderId, tick, refresh } = useTender();
  const runs = useApi<RunSummary[]>(`/tenders/${tenderId}/runs`, [tick]);
  const approvals = useApi<ApprovalRow[]>(`/tenders/${tenderId}/approvals`, [tick]);
  const audit = useApi<{ actor: string; action: string; detail: Record<string, unknown>; created_at: string }[]>(`/tenders/${tenderId}/audit`, [tick]);
  const pending = (runs.data ?? []).filter((r) => r.status === "awaiting_approval");
  const latestWithResult = (runs.data ?? []).find((r) => r.recommendation_hash);

  return (
    <>
      <PageHead title="Approvals and exports" intro="Each decision is bound to the reviewer, role, authority, time, tender version and recommendation hash. Stale, duplicate, unauthorised and cross-tender decisions are refused by the server." />
      <section className="panel" aria-labelledby="q-h">
        <h2 id="q-h">Approval queue</h2>
        {runs.loading && !runs.data && <Loading />}
        {runs.error && <ErrorNotice error={runs.error} retry={runs.reload} />}
        {runs.data && pending.length === 0 && <Empty>Nothing is waiting for a decision.</Empty>}
        {pending.map((r) => (
          <DecisionForm key={r.id} run={r} onDone={refresh} />
        ))}
      </section>
      <section className="panel" aria-labelledby="ex-h">
        <h2 id="ex-h">Exports</h2>
        <p className="small muted">Generated from the same evaluation the screens show. Every export carries the tender version, mode and recommendation hash.</p>
        <div className="row">
          <a className="button" href={`/api/tenders/${tenderId}/export.pdf`} download>
            Executive summary (PDF), current evaluation
          </a>
          <a className="button" href={`/api/tenders/${tenderId}/export.xlsx`} download>
            Comparison workbook (XLSX), current evaluation
          </a>
          {latestWithResult && (
            <>
              <a className="button" href={`/api/tenders/${tenderId}/export.pdf?run_id=${latestWithResult.id}`} download>
                PDF for run {latestWithResult.id.slice(0, 8)}
              </a>
              <a className="button" href={`/api/tenders/${tenderId}/export.xlsx?run_id=${latestWithResult.id}`} download>
                XLSX for run {latestWithResult.id.slice(0, 8)}
              </a>
            </>
          )}
        </div>
      </section>
      <section className="panel" aria-labelledby="h-h">
        <h2 id="h-h">Decision history</h2>
        {approvals.data && approvals.data.length === 0 && <p className="muted">No decisions recorded.</p>}
        {approvals.data && approvals.data.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Decided</th>
                  <th>Decision</th>
                  <th>Reviewer</th>
                  <th>Authority AED</th>
                  <th>Run</th>
                  <th>Version</th>
                  <th>Hash</th>
                  <th>Comment</th>
                </tr>
              </thead>
              <tbody>
                {approvals.data.map((a) => (
                  <tr key={a.run_id}>
                    <td className="nowrap small">{dateTime(a.decided_at)}</td>
                    <td>
                      <State value={a.decision === "approve" ? "approved" : a.decision === "reject" ? "rejected" : "clarification_requested"} label={a.decision.replace("_", " ")} />
                    </td>
                    <td>
                      {a.reviewer} <span className="muted small">({a.role})</span>
                    </td>
                    <td className="num">{a.authority_limit ? aed(a.authority_limit) : "-"}</td>
                    <td className="mono small">{a.run_id.slice(0, 8)}</td>
                    <td className="num">{a.tender_version}</td>
                    <td className="mono small">{a.recommendation_hash.slice(0, 12)}</td>
                    <td className="small">{a.comment || "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <section className="panel" aria-labelledby="au-h">
        <h2 id="au-h">Audit trail</h2>
        {audit.data && (
          <div className="table-wrap" style={{ maxHeight: 420, overflowY: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {audit.data.map((a, i) => (
                  <tr key={i}>
                    <td className="nowrap small">{dateTime(a.created_at)}</td>
                    <td className="small">{a.actor}</td>
                    <td className="mono small">{a.action}</td>
                    <td className="small">
                      {Object.entries(a.detail ?? {})
                        .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
                        .join(" · ")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
