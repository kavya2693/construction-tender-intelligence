import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CostBars } from "../components/charts";
import { State } from "../components/common";
import { Cite, Cites, ViewerContext } from "../components/Evidence";
import { aed, evidenceLabel } from "../format";
import type { EvidenceRef, SupplierResult } from "../types";
import { RecommendationPanel } from "../views/Overview";

const ref = (over: Partial<EvidenceRef> = {}): EvidenceRef => ({
  document_id: "doc1",
  document_version: 1,
  filename: "Quotation.pdf",
  kind: "pdf_page",
  page: 2,
  sheet: null,
  cell: null,
  section: null,
  message_id: null,
  excerpt: "Installation: by others",
  ...over,
});

function supplier(name: string, over: Partial<SupplierResult["costs"]> = {}): SupplierResult {
  return {
    supplier: name,
    eligibility: "eligible",
    requirements: [],
    schedule: { delivery_week: 17, install_complete_week: 30, handover_week: 33, delivery_date: null, install_complete_date: null, handover_date: null, install_slack_weeks: 6, handover_slack_weeks: 3, notes: [] },
    scores: [],
    weighted_low: "80",
    weighted_high: "80",
    rank: 1,
    blocking: [],
    findings: [],
    costs: {
      supplier: name,
      primary_source: "Quotation.pdf",
      items: [
        { category: "supply", label: "Supply", state: "known", amount: "3000000", low: null, high: null, note: null, evidence: [] },
        { category: "installation", label: "Installation", state: "known", amount: "600000", low: null, high: null, note: null, evidence: [] },
      ],
      acquisition_state: "known",
      acquisition: "3600000",
      acquisition_low: null,
      acquisition_high: null,
      submitted_total: "3600000",
      vat_basis: "exclusive",
      vat_basis_state: "known",
      vat_rate: "0.05",
      vat_amount: "180000",
      maintenance_years: [],
      maintenance_state: "known",
      maintenance_total: "700000",
      warranty_overlap_years: [],
      ownership_state: "known",
      ownership: "4300000",
      ownership_low: null,
      ownership_high: null,
      assumptions: [],
      findings: [],
      ...over,
    },
  };
}

describe("formatting", () => {
  it("never shows a missing amount as zero", () => {
    expect(aed(null)).toBe("unknown");
    expect(aed("")).toBe("unknown");
    expect(aed("4208500")).toBe("4,208,500.00");
  });

  it("labels evidence by its location in the source", () => {
    expect(evidenceLabel(ref())).toBe("Quotation.pdf p.2");
    expect(evidenceLabel(ref({ kind: "xlsx_cell", filename: "Prices.xlsx", sheet: "Price Schedule", cell: "E12" }))).toBe("Prices.xlsx Price Schedule!E12");
    expect(evidenceLabel(ref({ kind: "xlsx_cell", filename: "Prices.xlsx", sheet: "Price Schedule", cell: null }))).toBe("Prices.xlsx sheet Price Schedule");
  });
});

describe("State", () => {
  it("pairs every status colour with text and an icon", () => {
    const { container } = render(<State value="conflicting" />);
    expect(screen.getByText("Conflicting")).toBeInTheDocument();
    expect(container.querySelector("svg")).not.toBeNull();
  });
});

describe("citations", () => {
  it("opens the cited document at the cited location", async () => {
    const open = vi.fn();
    render(
      <ViewerContext.Provider value={open}>
        <Cite evidence={ref()} />
      </ViewerContext.Provider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Open source: Quotation.pdf p.2" }));
    expect(open).toHaveBeenCalledWith({ documentId: "doc1", evidence: expect.objectContaining({ page: 2 }) });
  });

  it("collapses duplicate sources and says when there is none", () => {
    const { rerender } = render(<Cites evidence={[ref(), ref(), ref({ page: 3 })]} />);
    expect(screen.getAllByRole("button")).toHaveLength(2);
    rerender(<Cites evidence={[]} />);
    expect(screen.getByText("no source")).toBeInTheDocument();
  });

  it("marks derived values instead of linking them", () => {
    render(<Cite evidence={ref({ kind: "derived", document_id: "" })} />);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText("derived")).toBeInTheDocument();
  });
});

describe("RecommendationPanel", () => {
  it("states that a human decides and names the no-eligible case", () => {
    render(<RecommendationPanel status="no_eligible_bid" narrative="Every bid fails a mandatory requirement." supplier={null} />);
    expect(screen.getByRole("heading", { name: "No eligible bid" })).toBeInTheDocument();
    expect(screen.getByText(/a human reviewer decides/)).toBeInTheDocument();
  });

  it("labels a provisional recommendation", () => {
    render(<RecommendationPanel status="recommend_for_review_provisional" narrative="n" supplier="Lumeq" provisional={["Kestrel"]} />);
    expect(screen.getByRole("heading", { name: "Provisional recommendation for review" })).toBeInTheDocument();
    expect(screen.getByText(/Kestrel/)).toBeInTheDocument();
  });
});

describe("CostBars", () => {
  it("shows unknown acquisition as unknown, not as a short bar total", () => {
    const missing = supplier("Kestrel", {
      acquisition_state: "unknown",
      acquisition: null,
      ownership_state: "unknown",
      ownership: null,
      items: [{ category: "installation", label: "Installation", state: "unknown", amount: null, low: null, high: null, note: "excluded", evidence: [] }],
    });
    render(<CostBars suppliers={[supplier("Lumeq"), missing]} budgetCap={4500000} />);
    expect(screen.getByText("Acq 3.60M")).toBeInTheDocument();
    expect(screen.getByText("Acq unknown")).toBeInTheDocument();
    expect(screen.getByText("Budget cap 4.50M (acquisition)")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /every value/ })).toBeInTheDocument();
  });
});
