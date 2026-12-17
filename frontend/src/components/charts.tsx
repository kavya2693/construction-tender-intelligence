import { useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
import { aed, aedShort, num } from "../format";
import type { SupplierResult } from "../types";

/* Categorical slots in fixed order; colour follows the cost category, never its rank. */
export const COST_SERIES: { key: string; label: string; color: string }[] = [
  { key: "supply", label: "Equipment supply", color: "var(--series-1)" },
  { key: "installation", label: "Installation", color: "var(--series-2)" },
  { key: "freight", label: "Freight and delivery", color: "var(--series-3)" },
  { key: "testing", label: "Testing and commissioning", color: "var(--series-4)" },
  { key: "other", label: "Training, spares, other", color: "var(--series-5)" },
  { key: "maintenance", label: "Maintenance, 5 years", color: "var(--series-6)" },
];
const KNOWN = new Set(["supply", "installation", "freight", "testing"]);

interface Seg {
  key: string;
  label: string;
  value: number;
  low?: number;
  state: string;
  note?: string | null;
}

function segmentsFor(s: SupplierResult): { segs: Seg[]; discount: number; missing: string[] } {
  const by = new Map<string, Seg>();
  let discount = 0;
  const missing: string[] = [];
  for (const i of s.costs.items) {
    const amount = num(i.amount);
    if (i.category === "discount") {
      discount += amount ?? 0;
      continue;
    }
    const key = KNOWN.has(i.category) ? i.category : "other";
    const label = COST_SERIES.find((c) => c.key === key)!.label;
    if (amount !== null && amount > 0) {
      const cur = by.get(key);
      by.set(key, { key, label, value: (cur?.value ?? 0) + amount, state: i.state === "assumption" ? "assumption" : cur?.state ?? "known", note: i.note });
    } else if (num(i.high) !== null) {
      by.set(key, { key, label, value: num(i.high)!, low: num(i.low) ?? undefined, state: "range", note: i.note });
    } else if (i.state === "unknown" || i.state === "conflicting") {
      missing.push(`${i.label} ${i.state}`);
    }
  }
  const m = num(s.costs.maintenance_total);
  if (m !== null) by.set("maintenance", { key: "maintenance", label: "Maintenance, 5 years", value: m, state: s.costs.maintenance_state });
  else missing.push(`maintenance ${s.costs.maintenance_state}`);
  const segs = COST_SERIES.map((c) => by.get(c.key)).filter((x): x is Seg => !!x);
  return { segs, discount, missing };
}

function niceStep(v: number): number {
  const p = 10 ** Math.floor(Math.log10(v));
  const m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
}

interface Tip {
  x: number;
  y: number;
  text: string;
}

function useTooltip() {
  const [tip, setTip] = useState<Tip | null>(null);
  const show = (e: ReactMouseEvent, text: string) => setTip({ x: e.clientX + 12, y: e.clientY + 12, text });
  const hide = () => setTip(null);
  const node = tip ? (
    <div className="tooltip" style={{ left: tip.x, top: tip.y }} role="presentation">
      {tip.text}
    </div>
  ) : null;
  return { show, hide, node };
}

export function CostBars({ suppliers, budgetCap }: { suppliers: SupplierResult[]; budgetCap: number | null }) {
  const tip = useTooltip();
  const rows = suppliers.map((s) => ({ s, ...segmentsFor(s) }));
  const totals = rows.map((r) => r.segs.reduce((a, b) => a + b.value, 0));
  const raw = Math.max(budgetCap ?? 0, ...totals, 1);
  const step = niceStep(raw / 5);
  const max = Math.ceil((raw * 1.02) / step) * step;
  const W = 920;
  const left = 200;
  const right = 150;
  const plot = W - left - right;
  const rowH = 34;
  const top = 26;
  const H = top + rows.length * rowH + 30;
  const x = (v: number) => left + (v / max) * plot;
  const ticks = Array.from({ length: Math.round(max / step) + 1 }, (_, i) => i * step);

  return (
    <div className="chart">
      <div className="legend" aria-hidden="true">
        {COST_SERIES.map((c) => (
          <span key={c.key}>
            <i style={{ background: c.color }} />
            {c.label}
          </span>
        ))}
        <span>
          <i style={{ background: "repeating-linear-gradient(45deg, #9a978d 0 2px, transparent 2px 5px)", border: "1px dashed #77756e" }} />
          Modelled range, not a bid price
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Acquisition and five-year ownership cost per bidder, AED excluding VAT. The table below lists every value.">
        <defs>
          <pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="6" height="6" fill="#f1f0ec" />
            <line x1="0" y1="0" x2="0" y2="6" stroke="#9a978d" strokeWidth="2" />
          </pattern>
        </defs>
        <g className="grid axis">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={x(t)} x2={x(t)} y1={top - 6} y2={H - 26} />
              <text x={x(t)} y={H - 10} textAnchor="middle">
                {aedShort(t)}
              </text>
            </g>
          ))}
        </g>
        {rows.map((r, i) => {
          const y = top + i * rowH;
          let cursor = 0;
          const acq = num(r.s.costs.acquisition) ?? num(r.s.costs.acquisition_high);
          return (
            <g key={r.s.supplier}>
              <text x={left - 10} y={y + 13} textAnchor="end" fontSize="12.5" fontWeight={600}>
                {r.s.supplier.length > 26 ? r.s.supplier.slice(0, 25) + "…" : r.s.supplier}
              </text>
              <text x={left - 10} y={y + 26} textAnchor="end" fontSize="10.5" style={{ fill: "var(--text-secondary)" }}>
                {r.s.eligibility}
              </text>
              {r.segs.map((sg) => {
                const x0 = x(cursor);
                cursor += sg.value;
                const w = Math.max(x(cursor) - x0 - 2, 1);
                const color = COST_SERIES.find((c) => c.key === sg.key)!.color;
                const ranged = sg.state === "range";
                const text = ranged
                  ? `${sg.label}: modelled range AED ${aed(sg.low ?? null)} to ${aed(sg.value)} (bid does not state it)`
                  : `${sg.label}: AED ${aed(sg.value)}${sg.state === "assumption" ? " (buyer assumption)" : ""}`;
                return (
                  <rect
                    key={sg.key}
                    x={x0}
                    y={y + 4}
                    width={w}
                    height={20}
                    rx={2}
                    fill={ranged ? "url(#hatch)" : color}
                    stroke={ranged || sg.state === "assumption" ? "#5c5b56" : "none"}
                    strokeDasharray={ranged || sg.state === "assumption" ? "3 2" : undefined}
                    onMouseMove={(e) => tip.show(e, text)}
                    onMouseLeave={tip.hide}
                  >
                    <title>{text}</title>
                  </rect>
                );
              })}
              {acq !== null && (
                <line x1={x(acq)} x2={x(acq)} y1={y} y2={y + 28} stroke="var(--text-primary)" strokeWidth={2}>
                  <title>{`Acquisition total AED ${aed(acq)}${r.discount ? ` after discount AED ${aed(-r.discount)}` : ""}`}</title>
                </line>
              )}
              <text x={W - right + 8} y={y + 13} fontSize="11.5" className="num">
                {r.s.costs.acquisition_state === "known" ? `Acq ${aedShort(num(r.s.costs.acquisition)!)}` : r.s.costs.acquisition_state === "range" ? `Acq ${aedShort(num(r.s.costs.acquisition_low)!)}–${aedShort(num(r.s.costs.acquisition_high)!)}` : "Acq unknown"}
              </text>
              <text x={W - right + 8} y={y + 27} fontSize="11.5" style={{ fill: "var(--text-secondary)" }}>
                {r.s.costs.ownership_state === "known" ? `5y ${aedShort(num(r.s.costs.ownership)!)}` : r.s.costs.ownership_state === "range" ? `5y ${aedShort(num(r.s.costs.ownership_low)!)}–${aedShort(num(r.s.costs.ownership_high)!)}` : `5y unknown${r.missing.length ? "" : ""}`}
              </text>
            </g>
          );
        })}
        {budgetCap !== null && (
          <g>
            <line x1={x(budgetCap)} x2={x(budgetCap)} y1={top - 10} y2={H - 26} stroke="var(--status-fail)" strokeWidth={1.5} strokeDasharray="5 3" />
            <text x={x(budgetCap)} y={top - 14} textAnchor="middle" fontSize="11" style={{ fill: "var(--status-fail-ink)" }}>
              Budget cap {aedShort(budgetCap)} (acquisition)
            </text>
          </g>
        )}
      </svg>
      <p className="small muted">Black tick: acquisition total compared against the budget cap. Bars continue with five-year maintenance to show ownership cost. Amounts exclude VAT.</p>
      {tip.node}
    </div>
  );
}

export function ScoreRange({ low, high, label }: { low: number | null; high: number | null; label: string }) {
  if (low === null) return <span className="muted small">not scored</span>;
  const h = high ?? low;
  const W = 160;
  const x = (v: number) => (v / 100) * W;
  return (
    <span className="row" style={{ gap: "0.5rem", flexWrap: "nowrap" }}>
      <svg width={W} height={14} viewBox={`0 0 ${W} 14`} role="img" aria-label={`${label}: ${low === h ? low.toFixed(2) : `${low.toFixed(2)} to ${h.toFixed(2)}`} out of 100`}>
        <defs>
          <pattern id="hatch-s" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="5" height="5" fill="#dbe7f7" />
            <line x1="0" y1="0" x2="0" y2="5" stroke="#257de0" strokeWidth="1.6" />
          </pattern>
        </defs>
        <rect x={0} y={3} width={W} height={8} rx={4} fill="var(--surface-2)" />
        <rect x={0} y={3} width={Math.max(x(low), 2)} height={8} rx={4} fill="var(--series-1)" />
        {h > low && <rect x={x(low)} y={3} width={x(h) - x(low)} height={8} fill="url(#hatch-s)" />}
      </svg>
      <span className="num small">{low === h ? low.toFixed(2) : `${low.toFixed(2)}–${h.toFixed(2)}`}</span>
    </span>
  );
}
