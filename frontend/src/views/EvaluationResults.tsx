import { useApi } from "../api";
import { useTender } from "../App";
import { Empty, ErrorNotice, Loading, PageHead, State } from "../components/common";
import { dateTime } from "../format";

interface Metric {
  name: string;
  numerator: number;
  denominator: number;
  note?: string;
}

interface Case {
  id: string;
  group: string;
  seed?: number;
  variant?: string;
  passed: boolean | null;
  checks: { name: string; passed: boolean | null; detail?: string }[];
}

interface ModeResult {
  status: string;
  note?: string;
  generated_at?: string;
  model?: string;
  metrics?: Metric[];
  cases?: Case[];
  usage?: Record<string, unknown>;
  limitations?: string[];
}

const MODES: { key: "deterministic" | "mock" | "live"; title: string; intro: string }[] = [
  { key: "deterministic", title: "Deterministic engine", intro: "Extraction, compliance, costs, scoring and governance checked against answer keys that are kept outside the application database and never shown to a model." },
  { key: "mock", title: "Mock model", intro: "The full agent loop with scripted model responses. Tests the controls (tool limits, citation checks, fallbacks, refusals), not model quality." },
  { key: "live", title: "Live model", intro: "Real model calls on synthetic data only, run with an explicit spending authorisation. Measures tool choice, escalation and citation quality." },
];

function pct(m: Metric) {
  return m.denominator ? `${((m.numerator / m.denominator) * 100).toFixed(1)}%` : "n/a";
}

function ModeSection({ title, intro, r }: { title: string; intro: string; r: ModeResult }) {
  const failed = (r.cases ?? []).filter((c) => c.passed === false);
  return (
    <section className="panel" aria-label={title}>
      <header>
        <h2>{title}</h2>
        <State value={r.status === "complete" ? "complete" : r.status === "pending" ? "pending" : r.status} />
      </header>
      <p className="small muted">{intro}</p>
      {r.status !== "complete" && <div className="notice">{r.note ?? "Not run."}</div>}
      {r.generated_at && (
        <p className="small muted">
          Generated {dateTime(r.generated_at)}
          {r.model ? ` · model ${r.model}` : ""}
        </p>
      )}
      {r.metrics && r.metrics.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Metric</th>
                <th className="num">Result</th>
                <th className="num">Rate</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {r.metrics.map((m) => (
                <tr key={m.name}>
                  <td>{m.name}</td>
                  <td className="num">
                    {m.numerator} / {m.denominator}
                  </td>
                  <td className="num">{pct(m)}</td>
                  <td className="small">{m.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {r.cases && (
        <details style={{ marginTop: "0.6rem" }}>
          <summary>
            {r.cases.length} cases{failed.length ? `, ${failed.length} failed` : ""}
          </summary>
          <div className="table-wrap" style={{ marginTop: "0.5rem" }}>
            <table>
              <thead>
                <tr>
                  <th>Case</th>
                  <th>Group</th>
                  <th>Result</th>
                  <th>Checks</th>
                </tr>
              </thead>
              <tbody>
                {r.cases.map((c) => (
                  <tr key={c.id}>
                    <td className="mono small">{c.id}</td>
                    <td className="small">{c.group}</td>
                    <td>{c.passed === null ? <State value="pending" /> : <State value={c.passed ? "pass" : "fail"} />}</td>
                    <td className="small">
                      {c.checks
                        .filter((k) => k.passed !== true)
                        .map((k) => (
                          <div key={k.name}>
                            {k.name}: {k.detail ?? (k.passed === null ? "pending" : "failed")}
                          </div>
                        ))}
                      {c.checks.every((k) => k.passed === true) && <span className="muted">{c.checks.length} checks passed</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
      {r.limitations && r.limitations.length > 0 && (
        <ul className="small">
          {r.limitations.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

interface Usage {
  ledger: Record<string, unknown> & { error?: string };
  entries: { id: string; status: string; provider: string; model: string; purpose: string; reserved_usd: string; actual_usd: string | null; created_at: string; usage: Record<string, number> | null }[];
}

export function EvaluationResults() {
  const { tick, system } = useTender();
  const results = useApi<Record<string, ModeResult>>("/evaluations", [tick]);
  const usage = useApi<Usage>("/llm/usage", [tick]);
  const s = system?.settings;
  return (
    <>
      <PageHead title="Evaluation results" intro="Offline, mock and live results are kept apart. Rates show their denominators; anything not run is labelled pending." />
      {results.loading && !results.data && <Loading lines={6} />}
      {results.error && <ErrorNotice error={results.error} retry={results.reload} />}
      {results.data && MODES.map((m) => <ModeSection key={m.key} title={m.title} intro={m.intro} r={results.data![m.key] ?? { status: "pending" }} />)}
      <section className="panel" aria-labelledby="sp-h">
        <h2 id="sp-h">Model spending controls</h2>
        <dl className="facts small">
          <dt>Mode</dt>
          <dd>{s?.app_mode ?? "-"}</dd>
          <dt>Live calls enabled</dt>
          <dd>{s ? String(s.live_calls_enabled) : "-"}</dd>
          <dt>API key configured</dt>
          <dd>{s ? (s.api_key_configured ? "yes (value never shown)" : "no") : "-"}</dd>
          <dt>Ledger</dt>
          <dd>
            {usage.data?.ledger.error ??
              (usage.data
                ? Object.entries(usage.data.ledger)
                    .filter(([, v]) => typeof v !== "object")
                    .map(([k, v]) => `${k.replace(/_/g, " ")}: ${String(v)}`)
                    .join(" · ")
                : "-")}
          </dd>
        </dl>
        {usage.data && usage.data.entries.length === 0 && <Empty>No model calls recorded.</Empty>}
        {usage.data && usage.data.entries.length > 0 && (
          <div className="table-wrap" style={{ marginTop: "0.6rem" }}>
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Provider</th>
                  <th>Model</th>
                  <th>Status</th>
                  <th className="num">Reserved USD</th>
                  <th className="num">Actual USD</th>
                  <th className="num">Tokens in / out</th>
                </tr>
              </thead>
              <tbody>
                {usage.data.entries.map((x) => (
                  <tr key={x.id}>
                    <td className="small nowrap">{dateTime(x.created_at)}</td>
                    <td>{x.provider}</td>
                    <td className="mono small">{x.model}</td>
                    <td>
                      <State value={x.status === "settled" ? "ok" : x.status === "uncertain" ? "conflicting" : "neutral"} label={x.status} />
                    </td>
                    <td className="num">{x.reserved_usd}</td>
                    <td className="num">{x.actual_usd ?? "-"}</td>
                    <td className="num">{x.usage ? `${x.usage.input_tokens ?? "-"} / ${x.usage.output_tokens ?? "-"}` : "-"}</td>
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
