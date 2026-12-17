import { useState } from "react";
import { post } from "../api";
import { useTender } from "../App";
import { Cites } from "../components/Evidence";
import { ErrorNotice, Loading, PageHead, State } from "../components/common";
import { aed, CRITERIA, humanise, num } from "../format";
import { useEvaluation } from "../hooks";
import type { RunSummary } from "../types";

export function RecommendationPanel({ status, narrative, supplier, provisional }: { status: string; narrative: string; supplier: string | null; provisional?: string[] }) {
  const label = status === "no_eligible_bid" ? "No eligible bid" : status === "recommend_for_review_provisional" ? "Provisional recommendation for review" : "Recommendation for review";
  return (
    <section className="panel recommendation" aria-labelledby="rec-h">
      <h2 id="rec-h">{label}</h2>
      <p className="headline">{supplier ?? "No bidder meets every mandatory requirement"}</p>
      <p>{narrative}</p>
      {provisional && provisional.length > 0 && <p className="small">Could overtake once open items are resolved: {provisional.join(", ")}</p>}
      <p className="small muted">The system recommends; a human reviewer decides. Nothing is awarded, sent or committed by this application.</p>
    </section>
  );
}

export function Overview() {
  const { tenderId, tender, refresh, go, user } = useTender();
  const ev = useEvaluation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const [pause, setPause] = useState(false);

  async function start() {
    setBusy(true);
    setError(undefined);
    try {
      await post<RunSummary>(`/tenders/${tenderId}/runs`, { pause_before_investigation: pause });
      refresh();
      go("investigation");
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  }

  const e = ev.data?.evaluation;
  const p = e?.parameters as Record<string, string | number | Record<string, number>> | undefined;
  return (
    <>
      <PageHead
        title={tender.title}
        intro={
          <>
            {tender.ref} · {humanise(tender.category)} · version {tender.version}. Every figure links to the page, cell, section or message it came from.
          </>
        }
        actions={
          <>
            <label className="row small">
              <input type="checkbox" checked={pause} onChange={(x) => setPause(x.target.checked)} /> Pause before investigation
            </label>
            <button className="primary" onClick={start} disabled={busy || !user?.can_submit} title={user?.can_submit ? undefined : "Your demo role is read-only"}>
              {busy ? "Running analysis…" : "Run analysis"}
            </button>
          </>
        }
      />
      {error && <ErrorNotice error={error} />}
      {ev.loading && !e && <Loading lines={6} />}
      {ev.error && <ErrorNotice error={ev.error} retry={ev.reload} />}
      {e && p && (
        <>
          <RecommendationPanel status={e.recommendation.status} narrative={e.recommendation.narrative} supplier={e.recommendation.supplier} provisional={e.recommendation.could_overtake} />
          <div className="grid-2">
            <section className="panel" aria-labelledby="req-h">
              <h2 id="req-h">Tender requirements</h2>
              <dl className="facts">
                <dt>Budget cap</dt>
                <dd>
                  AED {aed(p.budget_cap as string)} on {String(p.budget_basis)}
                </dd>
                <dt>VAT</dt>
                <dd>{num(p.vat_rate as string) !== null ? `${(num(p.vat_rate as string)! * 100).toFixed(0)}%, shown separately` : "unknown"}</dd>
                <dt>Delivery to site</dt>
                <dd>
                  Week {String(p.delivery_target_weeks)} after letter of award <State value="neutral" label={String(p.delivery_status)} />
                </dd>
                <dt>Installation complete</dt>
                <dd>
                  Week {String(p.installation_deadline_weeks)} <State value="neutral" label={String(p.installation_status)} />
                </dd>
                <dt>Handover</dt>
                <dd>
                  Week {String(p.handover_deadline_weeks)} <State value="neutral" label={String(p.handover_status)} />
                </dd>
                <dt>Warranty</dt>
                <dd>At least {String(p.min_warranty_months)} months from handover</dd>
                <dt>Maintenance</dt>
                <dd>{String(p.maintenance_years)} years after handover, compared as five-year ownership cost</dd>
                <dt>Offer validity</dt>
                <dd>At least {String(p.min_validity_days)} days</dd>
              </dl>
              <p className="small muted">Delivery means equipment on site; installation means lifts installed and tested; handover means accepted by the client. Mandatory milestones block eligibility; preferred ones affect the programme score only.</p>
              {e.unknown_parameters.length > 0 && <div className="notice warn">Not found in the tender documents: {e.unknown_parameters.join(", ")}</div>}
            </section>
            <section className="panel" aria-labelledby="w-h">
              <h2 id="w-h">Scoring weights</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Criterion</th>
                      <th className="num">Weight</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries((p.weights as Record<string, number>) ?? {}).map(([k, v]) => (
                      <tr key={k}>
                        <td>{CRITERIA[k] ?? humanise(k)}</td>
                        <td className="num">{v}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="small muted">Source: {String(p.weights_source)}. Weights must sum to 100. Bids within {String(p.tie_threshold)} points are treated as tied.</p>
            </section>
          </div>
          <section className="panel" aria-labelledby="bid-h">
            <header>
              <h2 id="bid-h">Bidders</h2>
              <button className="link" onClick={() => go("comparison")}>
                Open the comparison
              </button>
            </header>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Bidder</th>
                    <th>Eligibility</th>
                    <th className="num">Rank</th>
                    <th className="num">Acquisition (AED)</th>
                    <th className="num">5-year ownership (AED)</th>
                    <th>Blocking items</th>
                  </tr>
                </thead>
                <tbody>
                  {[...e.suppliers]
                    .sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99) || a.supplier.localeCompare(b.supplier))
                    .map((s) => (
                      <tr key={s.supplier}>
                        <th scope="row">{s.supplier}</th>
                        <td>
                          <State value={s.eligibility} />
                        </td>
                        <td className="num">{s.rank ?? "-"}</td>
                        <td className="num">{s.costs.acquisition_state === "range" ? `${aed(s.costs.acquisition_low)} – ${aed(s.costs.acquisition_high)} modelled` : aed(s.costs.acquisition)}</td>
                        <td className="num">{s.costs.ownership_state === "range" ? `${aed(s.costs.ownership_low)} – ${aed(s.costs.ownership_high)} modelled` : aed(s.costs.ownership)}</td>
                        <td className="small">{s.blocking.length ? s.blocking.map((b, i) => <div key={i}>{b}</div>) : <span className="muted">none</span>}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          </section>
          <section className="panel" aria-labelledby="f-h">
            <h2 id="f-h">Evidence findings</h2>
            {e.findings.length === 0 ? (
              <p className="muted">No findings.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Severity</th>
                      <th>Bidder</th>
                      <th>Finding</th>
                      <th>Source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {e.findings.map((f, i) => (
                      <tr key={i}>
                        <td>
                          <State value={f.severity} />
                        </td>
                        <td>{f.supplier ?? "Tender"}</td>
                        <td>
                          <strong>{humanise(f.type)}</strong>
                          <div className="small">{f.message}</div>
                        </td>
                        <td>
                          <Cites evidence={f.evidence} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </>
  );
}
