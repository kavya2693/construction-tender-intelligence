import type { EvidenceRef } from "./types";

const full = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const whole = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

export function num(v: string | number | null | undefined): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

/** Exact amount for tables: "3,592,000.00". */
export function aed(v: string | number | null | undefined, fallback = "unknown"): string {
  const n = num(v);
  return n === null ? fallback : full.format(n);
}

/** Compact amount for chart labels: "3.59M". */
export function aedShort(v: number): string {
  if (Math.abs(v) >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (Math.abs(v) >= 1_000) return `${whole.format(v / 1_000)}k`;
  return whole.format(v);
}

export function evidenceLabel(e: EvidenceRef): string {
  switch (e.kind) {
    case "pdf_page":
      return `${e.filename} p.${e.page}`;
    case "xlsx_cell":
      return e.cell ? `${e.filename} ${e.sheet}!${e.cell}` : `${e.filename} sheet ${e.sheet}`;
    case "docx_section":
      return `${e.filename} § ${e.section}`;
    case "message":
      return `message ${e.filename}`;
    case "csv_row":
      return `${e.filename} row ${e.cell}`;
    default:
      return "derived";
  }
}

export function humanise(s: string): string {
  return s.replace(/[_.]/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function dateTime(s: string | null | undefined): string {
  if (!s) return "-";
  return new Date(s).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

export const CRITERIA: Record<string, string> = {
  acquisition_cost: "Acquisition cost",
  ownership_cost_5y: "Five-year ownership cost",
  technical: "Technical",
  programme: "Programme",
  contract_risk: "Contract risk",
  supplier_history: "Supplier history",
};
