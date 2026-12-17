export type ComplianceState = "pass" | "fail" | "unknown" | "conflicting";

export interface EvidenceRef {
  document_id: string;
  document_version: number;
  filename: string;
  kind: "pdf_page" | "xlsx_cell" | "docx_section" | "message" | "csv_row" | "derived";
  page: number | null;
  sheet: string | null;
  cell: string | null;
  section: string | null;
  message_id: string | null;
  excerpt: string;
}

export interface Finding {
  supplier: string | null;
  type: string;
  severity: "info" | "warning" | "critical";
  message: string;
  evidence: EvidenceRef[];
}

export interface Requirement {
  id: string;
  label: string;
  kind: "mandatory" | "preferred";
  state: ComplianceState;
  detail: string;
  required: string | null;
  offered: string | null;
  evidence: EvidenceRef[];
}

export interface CostItem {
  category: string;
  label: string;
  state: "known" | "unknown" | "assumption" | "conflicting";
  amount: string | null;
  low: string | null;
  high: string | null;
  note: string | null;
  evidence: EvidenceRef[];
}

export interface MaintenanceYear {
  year: number;
  state: string;
  amount: string | null;
  note: string | null;
  evidence: EvidenceRef[];
}

export interface Costs {
  supplier: string;
  primary_source: string | null;
  items: CostItem[];
  acquisition_state: "known" | "unknown" | "range";
  acquisition: string | null;
  acquisition_low: string | null;
  acquisition_high: string | null;
  submitted_total: string | null;
  vat_basis: string | null;
  vat_basis_state: string;
  vat_rate: string | null;
  vat_amount: string | null;
  maintenance_years: MaintenanceYear[];
  maintenance_state: string;
  maintenance_total: string | null;
  warranty_overlap_years: number[];
  ownership_state: "known" | "unknown" | "range";
  ownership: string | null;
  ownership_low: string | null;
  ownership_high: string | null;
  assumptions: string[];
  findings: Finding[];
}

export interface Schedule {
  delivery_week: number | null;
  install_complete_week: number | null;
  handover_week: number | null;
  delivery_date: string | null;
  install_complete_date: string | null;
  handover_date: string | null;
  install_slack_weeks: number | null;
  handover_slack_weeks: number | null;
  notes: string[];
}

export interface Score {
  criterion: string;
  weight: number;
  low: string;
  high: string;
  basis: string;
}

export interface SupplierResult {
  supplier: string;
  eligibility: "eligible" | "conditional" | "ineligible";
  requirements: Requirement[];
  costs: Costs;
  schedule: Schedule;
  scores: Score[];
  weighted_low: string | null;
  weighted_high: string | null;
  rank: number | null;
  blocking: string[];
  findings: Finding[];
}

export interface Recommendation {
  status: "recommend_for_review" | "recommend_for_review_provisional" | "no_eligible_bid" | string;
  supplier: string | null;
  score?: string | null;
  narrative: string;
  conditional?: string[];
  ineligible?: string[];
  could_overtake?: string[];
  tie?: string[] | null;
  requires_human_approval?: boolean;
}

export interface Evaluation {
  tender_ref: string | null;
  category: string;
  parameters: Record<string, unknown> & { weights?: Record<string, number> };
  assumptions: string[];
  suppliers: SupplierResult[];
  ranking: string[];
  ties: string[][];
  recommendation: Recommendation;
  best_five_year_value: string | null;
  sensitivity: { criterion: string; delta: number; leader: string | null; changed: boolean; weights: Record<string, number> }[];
  findings: Finding[];
  unknown_parameters: string[];
}

export interface RunSummary {
  id: string;
  status: string;
  mode: string;
  trigger: string;
  tender_version: number;
  stale: boolean;
  stale_reason: string | null;
  parent_run_id: string | null;
  recommendation_hash: string | null;
  recommendation: Partial<Recommendation>;
  created_by: string;
  created_at: string;
  finished_at: string | null;
  error: string | null;
}

export interface RunStep {
  seq: number;
  node: string;
  kind: string;
  name: string;
  arguments: Record<string, unknown> | null;
  outcome: Record<string, unknown> | null;
  status: string;
  latency_ms: number | null;
  created_at: string;
}

export interface Comparison {
  ranking: [string[], string[]];
  recommended: [string | null, string | null];
  best_five_year_value: [string | null, string | null];
  changed: boolean;
  suppliers: {
    supplier: string;
    eligibility: [string | null, string | null];
    rank: [number | null, number | null];
    acquisition: [string | null, string | null];
    ownership: [string | null, string | null];
    score: [string | null, string | null];
    requirement_changes: { id: string; before: string | null; after: string | null; evidence: EvidenceRef[] }[];
  }[];
}

export interface RunDetail extends RunSummary {
  result: {
    evaluation: Evaluation;
    recommendation: Recommendation;
    recommended_acquisition: string | null;
    best_five_year_value: string | null;
    investigation: Record<string, unknown> | null;
  } | null;
  comparison: Comparison | null;
  pending_interrupt: Record<string, unknown> | null;
  approval: { reviewer: string; role: string; decision: string; comment: string; decided_at: string; tender_version: number; recommendation_hash: string } | null;
  steps: RunStep[];
}

export interface TenderListItem {
  id: string;
  ref: string | null;
  title: string;
  category: string;
  version: number;
  synthetic: boolean;
  created_at: string;
}

export interface TenderOverview {
  id: string;
  ref: string | null;
  title: string;
  category: string;
  version: number;
  synthetic: boolean;
  allow_external_processing: boolean;
  profile: Record<string, unknown>;
  parameter_overrides: Record<string, unknown> | null;
  unknown_parameters: string[];
  suppliers: { id: string; name: string; documents: number }[];
  documents: { active: number; superseded: number; with_warnings: number };
  latest_run: RunSummary | null;
}

export interface DocumentItem {
  id: string;
  filename: string;
  title: string | null;
  doc_type: string;
  supplier: string | null;
  supplier_id: string | null;
  revision: number;
  status: string;
  supersedes_id: string | null;
  sha256: string;
  size: number;
  warnings: string[];
  unreadable_pages: number[];
  uploaded_by: string;
  uploaded_at: string;
  suffix: string;
}

export interface Segment {
  ordinal: number;
  kind: string;
  locator: Record<string, unknown>;
  text: string;
  data: Record<string, unknown> | null;
}

export interface DocumentDetail {
  document: DocumentItem;
  segments: Segment[];
  older_revisions: { id: string; filename: string; revision: number; status: string }[];
  newer_revisions: { id: string; filename: string; revision: number }[];
  facts: { key: string; value: unknown; raw: string | null; unit: string | null; note: string | null; evidence: EvidenceRef }[];
}

export interface SheetCell {
  ref: string;
  value: string | null;
  formula: boolean;
}

export interface Clarification {
  id: string;
  supplier: string | null;
  requirement_id: string | null;
  subject: string;
  question: string;
  evidence: EvidenceRef[];
  status: string;
  drafted_by: string;
  run_id: string | null;
  created_at: string;
}

export interface DemoUser {
  username: string;
  display: string;
  role: string;
  can_approve: boolean;
  can_submit: boolean;
  authority_limit_aed: string | null;
}

export interface SystemInfo {
  settings: Record<string, unknown> & { app_mode: string; api_key_configured: boolean; live_calls_enabled: boolean };
  gateway: Record<string, unknown>;
  ledger: Record<string, unknown>;
  categories: string[];
  retrieval: string;
  ocr: boolean;
  demo_users: DemoUser[];
  auth_note: string;
}
