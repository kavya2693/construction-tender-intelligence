import { useMemo, useState } from "react";
import { ScoreRange } from "../components/charts";
import { Cites } from "../components/Evidence";
import { ErrorNotice, Loading, PageHead, State, StateIcon } from "../components/common";
import { aed, CRITERIA, humanise, num } from "../format";
import { useEvaluation } from "../hooks";
import type { Requirement, SupplierResult } from "../types";

function weekCell(week: number | null, deadline: number | undefined, label: string) {
  if (week === null) return <span className="muted">unknown</span>;
  const late = deadline !== undefined && week > deadline;
  return (
    <span title={label}>
      Week {week}
      {late && <span className="small" style={{ color: "var(--status-fail-ink)" }}> ({week - deadline!} late)</span>}
    </span>
  );
}

export function Comparison() {
  const ev = useEvaluation();
  const [selected, setSelected] = useState<{ supplier: string; req: Requirement } | null>(null);
  const [onlyOpen, setOnlyOpen] = useState(false);

  const e = ev.data?.evaluation;
  const suppliers: SupplierResult[] = useMemo(() => (e ? [...e.suppliers].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99) || a.supplier.localeCompare(b.supplier)) : []), [e]);
  const reqs = useMemo(() => {
    const m = new Map<string, Requirement>();
    for (const s of suppliers) for (const r of s.requirements) if (!m.has(r.id)) m.set(r.id, r);
    return [...m.values()].sort((a, b) => (a.kind === b.kind ? 0 : a.kind === "mandatory" ? -1 : 1));
  }, [suppliers]);
  const visibleReqs = onlyOpen ? reqs.filter((r) => suppliers.some((s) => s.requirements.find((x) => x.id === r.id)?.state !== "pass")) : reqs;
  const p = (e?.parameters ?? {}) as Record<string, number>;

  return (
    <>
      <PageHead title="Supplier comparison" intro="Eligibility, scores and programme side by side, then every requirement per bidder. Missing inputs are shown as unknown, never as zero." />
      {ev.loading && !e && <Loading lines={8} />}
      {ev.error && <ErrorNotice error={ev.error} retry={ev.reload} />}
      {e && (
        <>
          <section className="panel" aria-labelledby="m-h">
            <h2 id="m-h">Supplier matrix</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Bidder</th>
                    <th>Eligibility</th>
                    <th className="num">Rank</th>
                    <th>Weighted score (of 100)</th>
                    <th className="num">Acquisition AED</th>
                    <th className="num">5-year ownership AED</th>
                    <th>Delivery</th>
                    <th>Installed</th>
                    <th>Handover</th>
                  </tr>
                </thead>
                <tbody>
                  {suppliers.map((s) => (
                    <tr key={s.supplier}>
                      <th scope="row">{s.supplier}</th>
                      <td>
                        <State value={s.eligibility} />
                      </td>
                      <td className="num">{s.rank ?? "-"}</td>
                      <td>
                        <ScoreRange low={num(s.weighted_low)} high={num(s.weighted_high)} label={`${s.supplier} weighted score`} />
                      </td>
                      <td className="num">{s.costs.acquisition_state === "range" ? `${aed(s.costs.acquisition_low)} – ${aed(s.costs.acquisition_high)}` : aed(s.costs.acquisition)}</td>
                      <td className="num">{s.costs.ownership_state === "range" ? `${aed(s.costs.ownership_low)} – ${aed(s.costs.ownership_high)}` : aed(s.costs.ownership)}</td>
                      <td className="nowrap">{weekCell(s.schedule.delivery_week, undefined, "Delivery to site after letter of award")}</td>
                      <td className="nowrap">{weekCell(s.schedule.install_complete_week, p.installation_deadline_weeks, "Installation complete")}</td>
                      <td className="nowrap">{weekCell(s.schedule.handover_week, p.handover_deadline_weeks, "Handover")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="small muted">Hatched score segments show the spread caused by a modelled range (for example, a missing installation price). Ineligible bids are not scored. Ranges are what-if modelling, not bid prices.</p>
            {e.ties.length > 0 && <div className="notice warn">Tie within threshold: {e.ties.map((t) => t.join(" and ")).join("; ")}. The evaluation policy tie-break applies and a reviewer must confirm.</div>}
          </section>

          <section className="panel" aria-labelledby="h-h">
            <header>
              <h2 id="h-h">Compliance heatmap</h2>
              <label className="row small">
                <input type="checkbox" checked={onlyOpen} onChange={(x) => setOnlyOpen(x.target.checked)} /> Only rows with open items
              </label>
            </header>
            <div className="legend">
              {(["pass", "fail", "unknown", "conflicting"] as const).map((s) => (
                <span key={s}>
                  <State value={s} />
                </span>
              ))}
              <span>Select a cell for the evidence.</span>
            </div>
            <div className="table-wrap">
              <table className="heatmap">
                <thead>
                  <tr>
                    <th>Requirement</th>
                    {suppliers.map((s) => (
                      <th key={s.supplier} scope="col">
                        {s.supplier}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {visibleReqs.map((r) => (
                    <tr key={r.id}>
                      <th scope="row">
                        <span className="mono small">{r.id}</span>
                        <div className="small" style={{ fontWeight: 400 }}>
                          {r.label} <span className="muted">({r.kind})</span>
                        </div>
                      </th>
                      {suppliers.map((s) => {
                        const x = s.requirements.find((q) => q.id === r.id);
                        if (!x) return <td key={s.supplier} className="cell muted small">n/a</td>;
                        const pressed = selected?.supplier === s.supplier && selected.req.id === r.id;
                        return (
                          <td key={s.supplier} className="cell">
                            <button className={x.state} aria-pressed={pressed} aria-label={`${s.supplier}, ${r.id}: ${x.state}. ${x.detail}`} onClick={() => setSelected(pressed ? null : { supplier: s.supplier, req: x })}>
                              <StateIcon state={x.state} />
                              {x.state}
                            </button>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {selected && (
              <div className="panel" style={{ marginTop: "0.8rem", marginBottom: 0 }} aria-live="polite">
                <header>
                  <h3>
                    {selected.supplier} · {selected.req.id}
                  </h3>
                  <State value={selected.req.state} />
                </header>
                <p>{selected.req.label}</p>
                <dl className="facts">
                  <dt>Required</dt>
                  <dd>{selected.req.required ?? "-"}</dd>
                  <dt>Offered</dt>
                  <dd>{selected.req.offered ?? "-"}</dd>
                  <dt>Finding</dt>
                  <dd>{selected.req.detail}</dd>
                  <dt>Evidence</dt>
                  <dd>
                    <Cites evidence={selected.req.evidence} max={5} />
                  </dd>
                </dl>
              </div>
            )}
          </section>

          <div className="grid-2">
            <section className="panel" aria-labelledby="sc-h">
              <h2 id="sc-h">Score breakdown</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Bidder</th>
                      <th>Criterion</th>
                      <th className="num">Weight</th>
                      <th className="num">Score</th>
                      <th>Basis</th>
                    </tr>
                  </thead>
                  <tbody>
                    {suppliers
                      .filter((s) => s.scores.length)
                      .flatMap((s) =>
                        s.scores.map((sc, i) => (
                          <tr key={s.supplier + sc.criterion}>
                            {i === 0 && (
                              <th scope="row" rowSpan={s.scores.length}>
                                {s.supplier}
                              </th>
                            )}
                            <td>{CRITERIA[sc.criterion] ?? humanise(sc.criterion)}</td>
                            <td className="num">{sc.weight}</td>
                            <td className="num">{sc.low === sc.high ? sc.low : `${sc.low}–${sc.high}`}</td>
                            <td className="small">{sc.basis}</td>
                          </tr>
                        )),
                      )}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="panel" aria-labelledby="se-h">
              <h2 id="se-h">Weight sensitivity</h2>
              <p className="small muted">Each criterion moved by ±10 points, the rest rescaled to keep the total at 100.</p>
              {e.sensitivity.length === 0 ? (
                <p className="muted">Not computed: fewer than two scored bids.</p>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Criterion</th>
                        <th className="num">Change</th>
                        <th>Leader</th>
                        <th>Leader changes?</th>
                      </tr>
                    </thead>
                    <tbody>
                      {e.sensitivity.map((x, i) => (
                        <tr key={i}>
                          <td>{CRITERIA[x.criterion] ?? x.criterion}</td>
                          <td className="num">{x.delta > 0 ? `+${x.delta}` : x.delta}</td>
                          <td>{x.leader ?? "none"}</td>
                          <td>{x.changed ? <State value="conflicting" label="yes" /> : <State value="neutral" label="no" />}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        </>
      )}
    </>
  );
}
