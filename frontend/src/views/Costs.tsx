import { useState } from "react";
import type { FormEvent } from "react";
import { del, post, useApi } from "../api";
import { useTender } from "../App";
import { CostBars } from "../components/charts";
import { Cites } from "../components/Evidence";
import { ErrorNotice, Loading, PageHead, State } from "../components/common";
import { aed, dateTime, num } from "../format";
import { useEvaluation } from "../hooks";
import type { SupplierResult } from "../types";

interface AssumptionRow {
  id: number;
  key: string;
  value: string;
  label: string;
  author: string;
  active: boolean;
  created_at: string;
}

function AssumptionForm({ suppliers, onDone }: { suppliers: SupplierResult[]; onDone: () => void }) {
  const { tenderId, user } = useTender();
  const [supplier, setSupplier] = useState(suppliers[0]?.supplier ?? "");
  const [value, setValue] = useState("");
  const [label, setLabel] = useState("");
  const [error, setError] = useState<Error>();
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await post(`/tenders/${tenderId}/assumptions`, { key: `installation:${supplier}`, value, label: label || `Buyer assumption for ${supplier} installation` });
      setValue("");
      setLabel("");
      onDone();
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
            {suppliers.map((s) => (
              <option key={s.supplier}>{s.supplier}</option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Installation amount (AED, excl. VAT)</span>
          <input inputMode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" value={value} onChange={(e) => setValue(e.target.value)} required />
        </label>
        <label className="field">
          <span>Basis for the assumption</span>
          <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. median of other bids" maxLength={300} />
        </label>
        <div>
          <button className="primary" type="submit" disabled={busy || !user?.can_submit}>
            Apply assumption
          </button>
        </div>
      </div>
      <p className="small muted">An assumption is labelled as such in every view and export, raises the tender version and marks earlier results stale. It never replaces a price the bidder stated.</p>
      {error && <ErrorNotice error={error} />}
    </form>
  );
}

export function Costs() {
  const { tenderId, tick, refresh, user } = useTender();
  const ev = useEvaluation();
  const assumptions = useApi<AssumptionRow[]>(`/tenders/${tenderId}/assumptions`, [tick]);
  const e = ev.data?.evaluation;
  const [error, setError] = useState<Error>();

  async function remove(id: number) {
    try {
      await del(`/tenders/${tenderId}/assumptions/${id}`);
      refresh();
    } catch (err) {
      setError(err as Error);
    }
  }

  return (
    <>
      <PageHead title="Costs" intro="Acquisition cost (compared with the budget) is kept separate from five-year ownership cost (acquisition plus maintenance after the warranty). Amounts are AED excluding VAT unless stated." />
      {ev.loading && !e && <Loading lines={8} />}
      {ev.error && <ErrorNotice error={ev.error} retry={ev.reload} />}
      {e && (
        <>
          <section className="panel" aria-labelledby="c-h">
            <h2 id="c-h">Cost composition by bidder</h2>
            <CostBars suppliers={e.suppliers} budgetCap={num(e.parameters.budget_cap as string)} />
          </section>
          {e.suppliers.map((s) => (
            <section key={s.supplier} className="panel" aria-labelledby={`c-${s.supplier}`}>
              <header>
                <h2 id={`c-${s.supplier}`}>{s.supplier}</h2>
                <span className="row">
                  <State value={s.eligibility} />
                  <span className="small muted">Primary price source: {s.costs.primary_source ?? "none"}</span>
                </span>
              </header>
              <div className="grid-2">
                <div className="table-wrap">
                  <table>
                    <caption className="sr-only">Acquisition cost items for {s.supplier}</caption>
                    <thead>
                      <tr>
                        <th>Item</th>
                        <th>State</th>
                        <th className="num">AED</th>
                        <th>Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.costs.items.map((i, k) => (
                        <tr key={k}>
                          <td>
                            {i.label}
                            {i.note && <div className="small muted">{i.note}</div>}
                          </td>
                          <td>
                            <State value={i.state === "known" ? "neutral" : i.state === "assumption" ? "conditional" : i.state} label={i.state} />
                          </td>
                          <td className="num">{i.amount !== null ? aed(i.amount) : i.high !== null ? `${aed(i.low)} – ${aed(i.high)} modelled` : "unknown"}</td>
                          <td>
                            <Cites evidence={i.evidence} max={2} />
                          </td>
                        </tr>
                      ))}
                      <tr>
                        <th scope="row">Acquisition, excl. VAT</th>
                        <td>
                          <State value={s.costs.acquisition_state === "known" ? "neutral" : s.costs.acquisition_state === "range" ? "unknown" : "unknown"} label={s.costs.acquisition_state} />
                        </td>
                        <td className="num">
                          <strong>{s.costs.acquisition_state === "range" ? `${aed(s.costs.acquisition_low)} – ${aed(s.costs.acquisition_high)}` : aed(s.costs.acquisition)}</strong>
                        </td>
                        <td className="small muted">{s.costs.submitted_total ? `Submitted total ${aed(s.costs.submitted_total)}` : ""}</td>
                      </tr>
                      <tr>
                        <td>VAT {s.costs.vat_rate ? `${(Number(s.costs.vat_rate) * 100).toFixed(0)}%` : ""}</td>
                        <td>
                          <State value={s.costs.vat_basis_state === "conflicting" ? "conflicting" : "neutral"} label={`prices ${s.costs.vat_basis ?? "basis unknown"}`} />
                        </td>
                        <td className="num">{aed(s.costs.vat_amount)}</td>
                        <td className="small muted">shown separately, not in comparisons</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div className="table-wrap">
                  <table>
                    <caption className="sr-only">Maintenance and ownership for {s.supplier}</caption>
                    <thead>
                      <tr>
                        <th>Maintenance year after handover</th>
                        <th className="num">AED</th>
                        <th>Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.costs.maintenance_years.map((y) => (
                        <tr key={y.year}>
                          <td>
                            Year {y.year}
                            {s.costs.warranty_overlap_years.includes(y.year) && <span className="tag" style={{ marginLeft: 6 }}>under warranty</span>}
                            {y.note && <div className="small muted">{y.note}</div>}
                          </td>
                          <td className="num">{y.state === "known" ? aed(y.amount) : y.state}</td>
                          <td>
                            <Cites evidence={y.evidence ?? []} max={2} />
                          </td>
                        </tr>
                      ))}
                      <tr>
                        <th scope="row">Five-year ownership cost</th>
                        <td className="num">
                          <strong>{s.costs.ownership_state === "range" ? `${aed(s.costs.ownership_low)} – ${aed(s.costs.ownership_high)}` : aed(s.costs.ownership)}</strong>
                        </td>
                        <td>
                          <State value={s.costs.ownership_state === "known" ? "neutral" : "unknown"} label={s.costs.ownership_state} />
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
              {(s.costs.assumptions.length > 0 || s.costs.findings.length > 0) && (
                <div style={{ marginTop: "0.6rem" }}>
                  {s.costs.assumptions.map((a, i) => (
                    <div key={i} className="notice">
                      Assumption: {a}
                    </div>
                  ))}
                  {s.costs.findings.map((f, i) => (
                    <div key={i} className={`notice ${f.severity === "critical" ? "error" : "warn"}`}>
                      <strong>{f.type.replace(/_/g, " ")}:</strong> {f.message} <Cites evidence={f.evidence} max={3} />
                    </div>
                  ))}
                </div>
              )}
            </section>
          ))}
          <section className="panel" aria-labelledby="a-h">
            <h2 id="a-h">Buyer assumptions</h2>
            <AssumptionForm suppliers={e.suppliers} onDone={refresh} />
            {error && <ErrorNotice error={error} />}
            {assumptions.data && assumptions.data.length > 0 && (
              <div className="table-wrap" style={{ marginTop: "0.8rem" }}>
                <table>
                  <thead>
                    <tr>
                      <th>Key</th>
                      <th className="num">AED</th>
                      <th>Basis</th>
                      <th>Author</th>
                      <th>Status</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {assumptions.data.map((a) => (
                      <tr key={a.id}>
                        <td className="mono small">{a.key}</td>
                        <td className="num">{aed(a.value)}</td>
                        <td>{a.label}</td>
                        <td className="small">
                          {a.author}
                          <div className="muted">{dateTime(a.created_at)}</div>
                        </td>
                        <td>
                          <State value={a.active ? "neutral" : "superseded"} label={a.active ? "active" : "inactive"} />
                        </td>
                        <td>
                          {a.active && (
                            <button className="danger" onClick={() => remove(a.id)} disabled={!user?.can_submit}>
                              Remove
                            </button>
                          )}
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
