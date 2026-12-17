import { useState } from "react";
import type { FormEvent } from "react";
import { post } from "../api";
import { useTender } from "../App";
import { ErrorNotice, PageHead, State } from "../components/common";
import { CRITERIA } from "../format";
import { useEvaluation } from "../hooks";
import type { Comparison, Evaluation } from "../types";
import { RecommendationPanel } from "./Overview";
import { ComparisonTable } from "./Clarifications";

interface ScenarioResponse {
  what_if_only: boolean;
  applied: Record<string, unknown>;
  evaluation: Evaluation;
  comparison: Comparison & { status: [string, string] };
  no_eligible_explanation: { supplier: string; eligibility: string; reasons: string[] }[];
}

export function Scenarios() {
  const { tenderId } = useTender();
  const base = useEvaluation();
  const [budget, setBudget] = useState("");
  const [earlier, setEarlier] = useState("");
  const [handover, setHandover] = useState("");
  const [weights, setWeights] = useState<Record<string, number> | null>(null);
  const [result, setResult] = useState<ScenarioResponse>();
  const [error, setError] = useState<Error>();
  const [busy, setBusy] = useState(false);
  const baseWeights = (base.data?.evaluation.parameters.weights ?? {}) as Record<string, number>;
  const w = weights ?? baseWeights;
  const total = Object.values(w).reduce((a, b) => a + b, 0);

  async function run(body: Record<string, unknown>) {
    setBusy(true);
    setError(undefined);
    try {
      setResult(await post<ScenarioResponse>(`/tenders/${tenderId}/scenario`, body));
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const body: Record<string, unknown> = {};
    if (budget) body.budget_cap = budget;
    if (earlier) body.installation_weeks_earlier = Number(earlier);
    if (handover) body.handover_deadline_weeks = Number(handover);
    if (weights) body.weights = weights;
    run(body);
  }

  return (
    <>
      <PageHead title="Scenarios" intro="What-if analysis on a copy of the evaluation. Nothing here changes the tender, its rules or any recorded result." />
      <section className="panel" aria-labelledby="sc-h">
        <header>
          <h2 id="sc-h">Scenario controls</h2>
          <button
            onClick={() => {
              setBudget("4050000");
              setEarlier("4");
              setHandover("");
              setWeights(null);
              run({ budget_cap: "4050000", installation_weeks_earlier: 4 });
            }}
            disabled={busy}
          >
            Budget AED 4,050,000 and installation 4 weeks earlier
          </button>
        </header>
        <form onSubmit={submit} className="stack">
          <div className="form-grid">
            <label className="field">
              <span>Budget cap (AED, acquisition excl. VAT)</span>
              <input inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} placeholder={String(base.data?.evaluation.parameters.budget_cap ?? "")} pattern="[0-9]+(\.[0-9]{1,2})?" />
            </label>
            <label className="field">
              <span>Installation deadline earlier by (weeks)</span>
              <input type="number" min={0} max={52} value={earlier} onChange={(e) => setEarlier(e.target.value)} />
            </label>
            <label className="field">
              <span>Handover deadline (week after award)</span>
              <input type="number" min={1} max={260} value={handover} onChange={(e) => setHandover(e.target.value)} placeholder={String(base.data?.evaluation.parameters.handover_deadline_weeks ?? "")} />
            </label>
          </div>
          <fieldset style={{ border: "1px solid var(--line)", borderRadius: 6, padding: "0.6rem 0.8rem" }}>
            <legend className="small">Weights (must total 100; currently {total})</legend>
            <div className="form-grid">
              {Object.keys(baseWeights).map((k) => (
                <label key={k} className="field">
                  <span>{CRITERIA[k] ?? k}</span>
                  <input type="number" min={0} max={100} value={w[k] ?? 0} onChange={(e) => setWeights({ ...w, [k]: Number(e.target.value) })} />
                </label>
              ))}
            </div>
            {total !== 100 && <p className="small" style={{ color: "var(--status-fail-ink)" }}>Weights total {total}; the scenario is rejected unless they total 100.</p>}
          </fieldset>
          <div className="row">
            <button className="primary" type="submit" disabled={busy || total !== 100}>
              Run scenario
            </button>
            <button
              type="button"
              onClick={() => {
                setBudget("");
                setEarlier("");
                setHandover("");
                setWeights(null);
                setResult(undefined);
              }}
            >
              Reset
            </button>
          </div>
        </form>
        {error && <ErrorNotice error={error} />}
      </section>
      {result && (
        <>
          <div className="notice">
            What-if only. Applied: {Object.entries(result.applied).filter(([k]) => k !== "assumptions").map(([k, v]) => `${k.replace(/_/g, " ")} = ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join("; ") || "no changes"}
          </div>
          <RecommendationPanel status={result.evaluation.recommendation.status} narrative={result.evaluation.recommendation.narrative} supplier={result.evaluation.recommendation.supplier} />
          {result.no_eligible_explanation.length > 0 && (
            <section className="panel" aria-labelledby="ne-h">
              <h2 id="ne-h">Why no bid qualifies</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Bidder</th>
                      <th>Eligibility</th>
                      <th>Blocking requirements</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.no_eligible_explanation.map((x) => (
                      <tr key={x.supplier}>
                        <th scope="row">{x.supplier}</th>
                        <td>
                          <State value={x.eligibility} />
                        </td>
                        <td className="small">
                          {x.reasons.map((r, i) => (
                            <div key={i}>{r}</div>
                          ))}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
          <section className="panel" aria-labelledby="cmp-h">
            <h2 id="cmp-h">Compared with the current evaluation</h2>
            <ComparisonTable c={result.comparison} />
          </section>
        </>
      )}
    </>
  );
}
