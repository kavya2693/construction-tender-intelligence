"""Deterministic evaluation: mandatory gates, schedule, weighted scoring, ties, sensitivity and the
recommendation. Model output never feeds this module; it reads only extracted facts, buyer inputs
and labelled assumptions."""

from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import pairwise
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..domain import ComplianceState, EvidenceRef, Finding, stable_hash
from ..extraction.config import CategoryConfig, load_category
from ..extraction.pipeline import Snapshot
from ..extraction.profile import TenderProfile
from .costs import CostBreakdown, compute_costs, installation_range

CRITERIA = ["acquisition_cost", "ownership_cost_5y", "technical", "programme", "contract_risk", "supplier_history"]
TWO = Decimal("0.01")


def r2(x: Decimal) -> Decimal:
    return x.quantize(TWO, rounding=ROUND_HALF_UP)


class RequirementResult(BaseModel):
    id: str
    label: str
    kind: Literal["mandatory", "preferred"]
    state: ComplianceState
    detail: str
    required: str | None = None
    offered: str | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)


class Schedule(BaseModel):
    delivery_week: int | None = None
    install_complete_week: int | None = None
    handover_week: int | None = None
    delivery_date: dt.date | None = None
    install_complete_date: dt.date | None = None
    handover_date: dt.date | None = None
    install_slack_weeks: int | None = None
    handover_slack_weeks: int | None = None
    notes: list[str] = Field(default_factory=list)


class Score(BaseModel):
    criterion: str
    weight: int
    low: Decimal
    high: Decimal
    basis: str

    @property
    def exact(self) -> bool:
        return self.low == self.high


class SupplierResult(BaseModel):
    supplier: str
    eligibility: Literal["eligible", "conditional", "ineligible"]
    requirements: list[RequirementResult]
    costs: CostBreakdown
    schedule: Schedule
    scores: list[Score] = Field(default_factory=list)
    weighted_low: Decimal | None = None
    weighted_high: Decimal | None = None
    rank: int | None = None
    blocking: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)


class Evaluation(BaseModel):
    tender_ref: str | None
    category: str
    parameters: dict[str, Any]
    assumptions: list[str]
    suppliers: list[SupplierResult]
    ranking: list[str]
    ties: list[list[str]]
    recommendation: dict[str, Any]
    best_five_year_value: str | None
    sensitivity: list[dict[str, Any]]
    findings: list[Finding]
    unknown_parameters: list[str]

    def supplier(self, name: str) -> SupplierResult:
        return next(s for s in self.suppliers if s.supplier == name)

    def fingerprint(self) -> str:
        return stable_hash(
            {
                "parameters": self.parameters,
                "ranking": self.ranking,
                "recommendation": {k: v for k, v in self.recommendation.items() if k != "narrative"},
                "suppliers": [
                    {
                        "s": s.supplier,
                        "e": s.eligibility,
                        "w": [str(s.weighted_low), str(s.weighted_high)],
                        "a": str(s.costs.acquisition),
                        "o": str(s.costs.ownership),
                        "r": [(r.id, r.state) for r in s.requirements],
                    }
                    for s in self.suppliers
                ],
            }
        )


class Overrides(BaseModel):
    budget_cap: Decimal | None = None
    installation_deadline_weeks: int | None = None
    handover_deadline_weeks: int | None = None
    delivery_target_weeks: int | None = None
    weights: dict[str, int] | None = None
    vat_rate: Decimal | None = None
    assumptions: dict[str, Any] = Field(default_factory=dict)


def validate_weights(weights: dict[str, int]) -> None:
    unknown = set(weights) - set(CRITERIA)
    if unknown:
        raise ValueError(f"unknown criteria: {sorted(unknown)}")
    if any(w < 0 for w in weights.values()):
        raise ValueError("weights must be non-negative")
    total = sum(weights.values())
    if total != 100:
        raise ValueError(f"weights must sum to 100 (got {total})")


def _effective_profile(p: TenderProfile, o: Overrides) -> TenderProfile:
    q = p.model_copy(deep=True)
    for k in ("budget_cap", "installation_deadline_weeks", "handover_deadline_weeks", "delivery_target_weeks", "vat_rate"):
        v = getattr(o, k)
        if v is not None:
            setattr(q, k, v)
    if o.weights is not None:
        validate_weights(o.weights)
        q.weights = dict(o.weights)
        q.weights_source = "buyer override"
    return q


def _ev(snap: Snapshot, supplier: str, key: str) -> list[EvidenceRef]:
    return [f.evidence for f in snap.supplier_facts(supplier) if f.key == key][:3]


def _int(v: Any) -> int | None:
    try:
        return int(Decimal(str(v)))
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _requirements(snap: Snapshot, s: str, p: TenderProfile, cfg: CategoryConfig, costs: CostBreakdown, sched: Schedule) -> list[RequirementResult]:
    out: list[RequirementResult] = []

    def add(rid: str, label: str, kind: str, state: str, detail: str, ev: list[EvidenceRef], required: str | None = None, offered: str | None = None) -> None:
        out.append(RequirementResult(id=rid, label=label, kind=kind, state=state, detail=detail, evidence=ev, required=required, offered=offered))  # type: ignore[arg-type]

    for g in p.groups:
        for attr, a in cfg.attributes.items():
            if a.requirement not in ("mandatory", "preferred") or attr not in g.thresholds:
                continue
            rid = f"R-{(a.id or attr.split('_')[0]).upper()}-{g.code}"
            threshold = g.thresholds[attr]
            r = snap.resolve(s, f"group.{g.code}.{attr}")
            ev = [v.evidence for v in r.values][:3]
            label = f"Group {g.code} {a.label.lower()} at least {threshold} {a.unit}"
            if r.state == "known":
                ok = Decimal(str(r.value)) >= threshold
                notes = "; ".join(sorted({v.note for v in r.values if v.note}))
                add(
                    rid,
                    label,
                    a.requirement,
                    "pass" if ok else "fail",
                    f"Offered {r.value} {a.unit}" + (f" ({notes})" if notes else ""),
                    ev,
                    f"{threshold} {a.unit}",
                    f"{r.value} {a.unit}",
                )
            elif r.state == "conflicting":
                add(
                    rid,
                    label,
                    a.requirement,
                    "conflicting",
                    "Sources disagree: " + "; ".join(f"{v.value} ({v.evidence.label()})" for v in r.values),
                    ev,
                    f"{threshold} {a.unit}",
                )
            else:
                add(rid, label, a.requirement, "unknown", "No evidence found in the submission", ev, f"{threshold} {a.unit}")

    excl = snap.resolve(s, "scope.installation_excluded")
    inst = next((i for i in costs.items if i.category == "installation"), None)
    inst_ev = _ev(snap, s, "scope.installation_excluded") + _ev(snap, s, "line.installation")
    if inst is not None and inst.state == "known" and not (excl.state == "known" and excl.value is True):
        detail = f"Installation priced at AED {inst.amount:,.2f} in {costs.primary_source}"
        if excl.state == "conflicting":
            detail += "; other documents from this bidder still state an exclusion and should be read as superseded only if the bidder confirms"
        add("R-INSTALL-SCOPE", "Installation included and priced", "mandatory", "pass", detail, inst_ev[:3])
    elif excl.state == "conflicting":
        add(
            "R-INSTALL-SCOPE",
            "Installation included and priced",
            "mandatory",
            "conflicting",
            "Documents disagree on whether installation is included",
            inst_ev[:4],
        )
    else:
        add(
            "R-INSTALL-SCOPE",
            "Installation included and priced",
            "mandatory",
            "unknown",
            "Installation is excluded or not priced; price must be obtained before award",
            inst_ev[:3],
        )

    wm = snap.resolve(s, "warranty.months")
    ws = snap.resolve(s, "warranty.start")
    wev = [v.evidence for v in wm.values + ws.values][:4]
    need = f"{p.min_warranty_months} months from {p.warranty_start}" if p.min_warranty_months else None
    if p.min_warranty_months is None:
        add("R-WARRANTY", "Warranty period", "mandatory", "unknown", "Tender minimum warranty not found", wev)
    elif "conflicting" in (wm.state, ws.state):
        vals = "; ".join(f"{v.value} ({v.evidence.label()})" for v in wm.values + ws.values)
        add("R-WARRANTY", f"Warranty at least {need}", "mandatory", "conflicting", f"Conflicting warranty terms: {vals}", wev, need)
    elif wm.state == "unknown":
        add("R-WARRANTY", f"Warranty at least {need}", "mandatory", "unknown", "Warranty period not stated", wev, need)
    else:
        start = ws.value if ws.state == "known" else None
        ok = int(wm.value) >= p.min_warranty_months and (start is None or start == p.warranty_start)
        state = "pass" if ok and start is not None else ("fail" if not ok else "unknown")
        add(
            "R-WARRANTY",
            f"Warranty at least {need}",
            "mandatory",
            state,
            f"Offered {wm.value} months from {start or 'unstated start'}",
            wev,
            need,
            f"{wm.value} months from {start}",
        )

    years = p.maintenance_years or 5
    m_state = costs.maintenance_state
    missing = [str(y["year"]) for y in costs.maintenance_years if y["state"] != "known"]
    m_ev = [EvidenceRef.model_validate(e) for y in costs.maintenance_years for e in y["evidence"]][:3]
    add(
        "R-MAINT-PRICED",
        f"Maintenance priced for years 1-{years}",
        "mandatory",
        "pass" if m_state == "known" else ("conflicting" if m_state == "conflicting" else "unknown"),
        "All years priced" if m_state == "known" else f"Years not priced: {', '.join(missing)}",
        m_ev,
    )

    v = snap.resolve(s, "bid.validity_days")
    if p.min_validity_days is not None:
        state = (
            "unknown" if v.state == "unknown" else "conflicting" if v.state == "conflicting" else ("pass" if int(v.value) >= p.min_validity_days else "fail")
        )
        add(
            "R-VALIDITY",
            f"Bid validity at least {p.min_validity_days} days",
            "mandatory",
            state,
            f"Offered {v.value} days" if v.state == "known" else "Validity not stated",
            [x.evidence for x in v.values][:2],
        )

    for sid, st in cfg.compliance_statements.items():
        if any(g.flags.get(st.applies_when_group_flag) for g in p.groups):
            r = snap.resolve(s, f"compliance.{sid}")
            add(
                f"R-{sid.upper()[:4]}",
                st.label,
                "mandatory",
                "pass" if r.state == "known" and r.value is True else "unknown",
                "Statement provided" if r.state == "known" else "No compliance statement found",
                [x.evidence for x in r.values][:2],
            )

    prog_ev = _ev(snap, s, "schedule.delivery_weeks") + _ev(snap, s, "schedule.install_weeks") + _ev(snap, s, "schedule.handover_weeks")
    for rid, label, attr, week, kind in [
        ("R-INSTALL-DEADLINE", "Installation complete", "installation_deadline_weeks", sched.install_complete_week, p.installation_status),
        ("R-HANDOVER-DEADLINE", "Handover", "handover_deadline_weeks", sched.handover_week, p.handover_status),
        ("R-DELIVERY-TARGET", "Delivery to site", "delivery_target_weeks", sched.delivery_week, p.delivery_status),
    ]:
        limit = getattr(p, attr)
        if limit is None:
            continue
        lbl = f"{label} within {limit} weeks of LoA"
        if week is None:
            add(rid, lbl, kind, "unknown", "Programme durations not stated", prog_ev, f"week {limit}")
        else:
            add(
                rid,
                lbl,
                kind,
                "pass" if week <= limit else "fail",
                f"Week {week} ({limit - week:+d} weeks slack)",
                prog_ev,
                f"week {limit}",
                f"week {week}",
            )

    if p.budget_cap is not None:
        lbl = f"Acquisition cost within cap AED {p.budget_cap:,.2f} ({p.budget_basis})"
        acq_ev = [r for i in costs.items for r in i.evidence[:1]][:3]
        if costs.acquisition_state == "known" and costs.acquisition is not None:
            ok = costs.acquisition <= p.budget_cap
            state = "pass" if ok else "fail"
            detail = f"AED {costs.acquisition:,.2f} ({'under' if ok else 'over'} by AED {abs(p.budget_cap - costs.acquisition):,.2f})"
            if costs.vat_basis_state == "conflicting" and p.vat_rate is not None:
                alt = r2(costs.acquisition / (1 + p.vat_rate))
                if (alt <= p.budget_cap) != ok:
                    state = "conflicting"
                    detail += f"; result depends on the disputed VAT basis (AED {alt:,.2f} if VAT-inclusive)"
            add("R-BUDGET", lbl, "mandatory", state, detail, acq_ev, f"<= {p.budget_cap:,.2f}", f"{costs.acquisition:,.2f}")
        elif costs.acquisition_state == "range" and costs.acquisition_low is not None and costs.acquisition_high is not None:
            add(
                "R-BUDGET",
                lbl,
                "mandatory",
                "unknown",
                f"Cost not fully priced; modelled range AED {costs.acquisition_low:,.2f} - {costs.acquisition_high:,.2f} (assumption, not evidence)",
                acq_ev,
                f"<= {p.budget_cap:,.2f}",
            )
        else:
            add("R-BUDGET", lbl, "mandatory", "unknown", "Acquisition cost cannot be computed from the evidence", acq_ev, f"<= {p.budget_cap:,.2f}")
    return out


def _schedule(snap: Snapshot, s: str, p: TenderProfile) -> Schedule:
    sc = Schedule()
    d = snap.resolve(s, "schedule.delivery_weeks")
    i = snap.resolve(s, "schedule.install_weeks")
    h = snap.resolve(s, "schedule.handover_weeks")
    for r in (d, i, h):
        sc.notes += sorted({v.note for v in r.values if v.note})
    if d.state == "known":
        sc.delivery_week = _int(d.value)
    if d.state == "known" and i.state == "known":
        sc.install_complete_week = _int(d.value) + _int(i.value)  # type: ignore[operator]
    if sc.install_complete_week is not None and h.state == "known":
        sc.handover_week = sc.install_complete_week + _int(h.value)  # type: ignore[operator]
    if p.loa_date:
        for wk, attr in ((sc.delivery_week, "delivery_date"), (sc.install_complete_week, "install_complete_date"), (sc.handover_week, "handover_date")):
            if wk is not None:
                setattr(sc, attr, p.loa_date + dt.timedelta(weeks=wk))
    if sc.install_complete_week is not None and p.installation_deadline_weeks is not None:
        sc.install_slack_weeks = p.installation_deadline_weeks - sc.install_complete_week
    if sc.handover_week is not None and p.handover_deadline_weeks is not None:
        sc.handover_slack_weeks = p.handover_deadline_weeks - sc.handover_week
    return sc


def _eligibility(reqs: list[RequirementResult]) -> tuple[Literal["eligible", "conditional", "ineligible"], list[str]]:
    mand = [r for r in reqs if r.kind == "mandatory"]
    fails = [f"{r.id}: {r.label} - {r.detail}" for r in mand if r.state == "fail"]
    open_ = [f"{r.id}: {r.label} - {r.state} ({r.detail})" for r in mand if r.state in ("unknown", "conflicting")]
    if fails:
        return "ineligible", fails + open_
    if open_:
        return "conditional", open_
    return "eligible", []


def _relative(values: dict[str, tuple[Decimal | None, Decimal | None]]) -> dict[str, tuple[Decimal, Decimal, str]]:
    """Lowest-is-best relative score: min / value x 100. Ranges give a score range."""
    known_lows = [lo for lo, hi in values.values() if lo is not None]
    out: dict[str, tuple[Decimal, Decimal, str]] = {}
    if not known_lows:
        return {k: (Decimal(0), Decimal(100), "no comparable cost") for k in values}
    best = min(known_lows)
    for k, (lo, hi) in values.items():
        if lo is None or hi is None:
            out[k] = (Decimal(0), Decimal(100), "cost unknown: full range shown")
        else:
            out[k] = (r2(best / hi * 100), r2(best / lo * 100), f"{best:,.2f} / {lo:,.2f} x 100" if lo == hi else f"cost range {lo:,.2f}-{hi:,.2f}")
    return out


def _scores(snap: Snapshot, cfg: CategoryConfig, p: TenderProfile, results: list[SupplierResult]) -> None:
    pool = [r for r in results if r.eligibility != "ineligible"]
    if not pool:
        return
    acq = {
        r.supplier: (r.costs.acquisition, r.costs.acquisition) if r.costs.acquisition_state == "known" else (r.costs.acquisition_low, r.costs.acquisition_high)
        for r in pool
    }
    own = {
        r.supplier: (r.costs.ownership, r.costs.ownership) if r.costs.ownership_state == "known" else (r.costs.ownership_low, r.costs.ownership_high)
        for r in pool
    }
    acq_s, own_s = _relative(acq), _relative(own)
    hist = _history_scores(snap, [r.supplier for r in pool])
    for r in pool:
        s = r.supplier
        tech_lo, tech_hi, tech_basis = _technical(snap, cfg, p, s)
        prog = _programme_score(p, r.schedule)
        risk_lo, risk_hi, risk_basis = _risk(snap, s, r)
        parts = {
            "acquisition_cost": (*acq_s[s][:2], acq_s[s][2]),
            "ownership_cost_5y": (*own_s[s][:2], own_s[s][2]),
            "technical": (tech_lo, tech_hi, tech_basis),
            "programme": prog,
            "contract_risk": (risk_lo, risk_hi, risk_basis),
            "supplier_history": hist.get(s, (Decimal(0), Decimal(100), "no history data: full range shown")),
        }
        r.scores = [Score(criterion=c, weight=p.weights.get(c, 0), low=parts[c][0], high=parts[c][1], basis=parts[c][2]) for c in CRITERIA if c in p.weights]
        r.weighted_low = r2(sum((sc.low * sc.weight / 100 for sc in r.scores), Decimal(0)))
        r.weighted_high = r2(sum((sc.high * sc.weight / 100 for sc in r.scores), Decimal(0)))


def _technical(snap: Snapshot, cfg: CategoryConfig, p: TenderProfile, s: str) -> tuple[Decimal, Decimal, str]:
    pref = [(g, a) for g in p.groups for a, ac in cfg.attributes.items() if ac.requirement == "preferred" and a in g.thresholds]
    margin = 0
    unknown = 0
    for g, a in pref:
        r = snap.resolve(s, f"group.{g.code}.{a}")
        if r.state != "known":
            unknown += 1
        elif Decimal(str(r.value)) > g.thresholds[a]:
            margin += 1
    bonus = any(f.key.startswith("technical.bonus.") for f in snap.supplier_facts(s))
    share = Decimal(margin) / len(pref) if pref else Decimal(0)
    base = Decimal(60) + 20 * share + (20 if bonus else 0)
    hi = base + (Decimal(20) * unknown / len(pref) if pref else 0)
    basis = f"60 base + {r2(20 * share)} for margin above preferred minima ({margin}/{len(pref)} groups) + {'20' if bonus else '0'} drive/efficiency feature"
    return r2(min(base, Decimal(100))), r2(min(hi, Decimal(100))), basis


def _programme_score(p: TenderProfile, sc: Schedule) -> tuple[Decimal, Decimal, str]:
    if sc.delivery_week is None or p.delivery_target_weeks is None:
        return Decimal(0), Decimal(100), "delivery unknown: full range shown"
    late = max(0, sc.delivery_week - p.delivery_target_weeks)
    v = Decimal(max(0, 100 - 10 * late))
    return v, v, f"delivery week {sc.delivery_week} vs target {p.delivery_target_weeks}: 100 - 10 x {late}"


def _risk(snap: Snapshot, s: str, r: SupplierResult) -> tuple[Decimal, Decimal, str]:
    score = Decimal(100)
    notes = []
    unknown = 0
    adv = snap.resolve(s, "contract.advance_pct")
    bond = snap.resolve(s, "contract.advance_bond")
    ld = snap.resolve(s, "contract.ld_cap_pct")
    liab = snap.resolve(s, "contract.liability_cap_pct")
    if adv.state == "known" and Decimal(str(adv.value)) > 0 and bond.state == "known" and bond.value is False:
        score -= 25
        notes.append("unsecured advance -25")
    if adv.state == "known" and Decimal(str(adv.value)) > 20:
        score -= 15
        notes.append(f"advance {adv.value}% -15")
    if ld.state == "known" and Decimal(str(ld.value)) < 10:
        score -= 15
        notes.append(f"LD cap {ld.value}% -15")
    if liab.state == "known" and Decimal(str(liab.value)) < 100:
        score -= 10
        notes.append(f"liability cap {liab.value}% -10")
    if any(q.id == "R-INSTALL-SCOPE" and q.state != "pass" for q in r.requirements):
        score -= 10
        notes.append("scope exclusion -10")
    unknown = sum(1 for x in (adv, bond, ld, liab) if x.state != "known")
    lo = max(Decimal(0), score - 10 * unknown)
    if unknown:
        notes.append(f"{unknown} contract term(s) not found")
    return lo, score, "100 " + (", ".join(notes) if notes else "no deductions")


def _history_scores(snap: Snapshot, names: list[str]) -> dict[str, tuple[Decimal, Decimal, str]]:
    on, cb = {}, {}
    for n in names:
        a = snap.resolve(n, "history.on_time_handover_rate")
        b = snap.resolve(n, "history.first_year_callbacks_per_lift")
        if a.state == "known" and b.state == "known":
            on[n] = Decimal(str(a.value))
            cb[n] = Decimal(str(b.value))
    out: dict[str, tuple[Decimal, Decimal, str]] = {}
    if not on:
        return out
    lo_on, hi_on = min(on.values()), max(on.values())
    lo_cb, hi_cb = min(cb.values()), max(cb.values())
    for n in on:
        s1 = Decimal(50) if hi_on == lo_on else 50 * (on[n] - lo_on) / (hi_on - lo_on)
        s2 = Decimal(50) if hi_cb == lo_cb else 50 * (hi_cb - cb[n]) / (hi_cb - lo_cb)
        v = r2(s1 + s2)
        out[n] = (v, v, f"on-time {on[n]} and callbacks/lift {cb[n]}, min-max normalised")
    return out


def _rank(results: list[SupplierResult], tie: Decimal) -> tuple[list[str], list[list[str]]]:
    elig = [r for r in results if r.eligibility == "eligible" and r.weighted_low is not None]

    def key(r: SupplierResult) -> tuple[Decimal, Decimal, int]:
        own = r.costs.ownership if r.costs.ownership is not None else Decimal("1e15")
        return (-(r.weighted_low or Decimal(0)), own, r.schedule.handover_week or 9999)

    elig.sort(key=key)
    ties: list[list[str]] = []
    for a, b in pairwise(elig):
        if abs((a.weighted_low or Decimal(0)) - (b.weighted_low or Decimal(0))) <= Decimal(str(tie)):
            if ties and ties[-1][-1] == a.supplier:
                ties[-1].append(b.supplier)
            else:
                ties.append([a.supplier, b.supplier])
    for i, r in enumerate(elig, start=1):
        r.rank = i
    return [r.supplier for r in elig], ties


def evaluate(snap: Snapshot, overrides: Overrides | None = None, with_sensitivity: bool = True) -> Evaluation:
    o = overrides or Overrides()
    cfg = load_category(snap.category)
    p = _effective_profile(snap.profile, o)
    rng = installation_range(snap)
    results: list[SupplierResult] = []
    all_findings: list[Finding] = list(snap.findings)
    for s in snap.suppliers:
        sched = _schedule(snap, s, p)
        costs = compute_costs(snap, s, p.maintenance_years, p.vat_rate, p.min_warranty_months, o.assumptions, rng)
        reqs = _requirements(snap, s, p, cfg, costs, sched)
        eligibility, blocking = _eligibility(reqs)
        results.append(
            SupplierResult(
                supplier=s,
                eligibility=eligibility,
                requirements=reqs,
                costs=costs,
                schedule=sched,
                blocking=blocking,
                findings=[f for f in snap.findings if f.supplier == s] + costs.findings,
            )
        )
        all_findings += costs.findings
    _scores(snap, cfg, p, results)
    ranking, ties = _rank(results, p.tie_threshold)
    elig = [r for r in results if r.eligibility == "eligible"]
    priced = [(r.costs.ownership, r.supplier) for r in elig if r.costs.ownership is not None]
    best_value = min(priced)[1] if priced else None
    rec = _recommendation(p, results, ranking, ties)
    ev = Evaluation(
        tender_ref=p.ref,
        category=snap.category,
        parameters={
            "budget_cap": str(p.budget_cap) if p.budget_cap is not None else None,
            "budget_basis": p.budget_basis,
            "vat_rate": str(p.vat_rate) if p.vat_rate is not None else None,
            "loa_date": p.loa_date.isoformat() if p.loa_date else None,
            "delivery_target_weeks": p.delivery_target_weeks,
            "delivery_status": p.delivery_status,
            "installation_deadline_weeks": p.installation_deadline_weeks,
            "installation_status": p.installation_status,
            "handover_deadline_weeks": p.handover_deadline_weeks,
            "handover_status": p.handover_status,
            "min_warranty_months": p.min_warranty_months,
            "maintenance_years": p.maintenance_years,
            "min_validity_days": p.min_validity_days,
            "weights": p.weights,
            "weights_source": p.weights_source,
            "tie_threshold": str(p.tie_threshold),
            "overrides": o.model_dump(mode="json", exclude_none=True),
            "addenda": p.overrides,
        },
        assumptions=[
            "Costs are undiscounted cash amounts in AED excluding VAT; VAT is shown separately at the tender's stated rate.",
            "The procurement cap is applied to comparable acquisition cost (supply, installation, freight, testing, training and spares, less unconditional discounts).",
            "Five-year ownership cost = acquisition cost + maintenance fees for years 1-5 after handover.",
            "Programme weeks run from the assumed Letter of Award date; delivery, installation complete and handover are separate milestones.",
            *sorted({a for r in results for a in r.costs.assumptions}),
        ],
        suppliers=results,
        ranking=ranking,
        ties=ties,
        recommendation=rec,
        best_five_year_value=best_value,
        sensitivity=[],
        findings=all_findings,
        unknown_parameters=p.unknown_fields(),
    )
    if with_sensitivity and ranking:
        ev.sensitivity = _sensitivity(snap, o, p, ranking[0])
    return ev


def _recommendation(p: TenderProfile, results: list[SupplierResult], ranking: list[str], ties: list[list[str]]) -> dict[str, Any]:
    cond = [r for r in results if r.eligibility == "conditional"]
    inel = [r for r in results if r.eligibility == "ineligible"]
    if not ranking:
        reasons = {r.supplier: r.blocking for r in results}
        return {
            "status": "no_eligible_bid",
            "supplier": None,
            "narrative": "No bid meets every mandatory requirement. No unconditional recommendation can be made.",
            "reasons": reasons,
            "conditional": [r.supplier for r in cond],
        }
    top = next(r for r in results if r.supplier == ranking[0])
    could_overtake = [r.supplier for r in cond if r.weighted_high is not None and top.weighted_low is not None and r.weighted_high > top.weighted_low]
    tied = next((t for t in ties if top.supplier in t), None)
    status = "recommend_for_review"
    narrative = f"{top.supplier} is the highest-scoring bid that meets every mandatory requirement (score {top.weighted_low})."
    if tied:
        narrative += f" Scores are tied with {', '.join(x for x in tied if x != top.supplier)} within {p.tie_threshold} points; the tie-break (lower five-year cost, then earlier handover) decides."
    if could_overtake:
        status = "recommend_for_review_provisional"
        narrative += f" Provisional: {', '.join(could_overtake)} could score higher once unresolved mandatory items are clarified."
    return {
        "status": status,
        "supplier": top.supplier,
        "score": str(top.weighted_low),
        "narrative": narrative,
        "conditional": [r.supplier for r in cond],
        "ineligible": [r.supplier for r in inel],
        "could_overtake": could_overtake,
        "tie": tied,
        "requires_human_approval": True,
    }


def _sensitivity(snap: Snapshot, o: Overrides, p: TenderProfile, leader: str) -> list[dict[str, Any]]:
    out = []
    for c in CRITERIA:
        if c not in p.weights:
            continue
        for delta in (-10, 10):
            w = dict(p.weights)
            new_c = max(0, min(100, w[c] + delta))
            rest = 100 - new_c
            others = {k: v for k, v in w.items() if k != c}
            tot = sum(others.values())
            if tot == 0:
                continue
            scaled = {k: int((Decimal(v) * rest / tot).to_integral_value(ROUND_HALF_UP)) for k, v in others.items()}
            diff = rest - sum(scaled.values())
            if diff:
                k0 = max(scaled, key=lambda k: scaled[k])
                scaled[k0] += diff
            scaled[c] = new_c
            ev = evaluate(snap, o.model_copy(update={"weights": scaled}), with_sensitivity=False)
            new_leader = ev.ranking[0] if ev.ranking else None
            out.append({"criterion": c, "delta": delta, "weights": scaled, "leader": new_leader, "changed": new_leader != leader})
    return out


def compare(before: Evaluation, after: Evaluation) -> dict[str, Any]:
    changes = []
    for s in after.suppliers:
        try:
            b = before.supplier(s.supplier)
        except StopIteration:
            continue
        req_changes = [
            {
                "id": r.id,
                "before": next((x.state for x in b.requirements if x.id == r.id), None),
                "after": r.state,
                "evidence": [e.model_dump() for e in r.evidence[:2]],
            }
            for r in s.requirements
            if next((x.state for x in b.requirements if x.id == r.id), None) != r.state
        ]
        changes.append(
            {
                "supplier": s.supplier,
                "eligibility": [b.eligibility, s.eligibility],
                "rank": [b.rank, s.rank],
                "acquisition": [
                    str(b.costs.acquisition) if b.costs.acquisition is not None else None,
                    str(s.costs.acquisition) if s.costs.acquisition is not None else None,
                ],
                "ownership": [
                    str(b.costs.ownership) if b.costs.ownership is not None else None,
                    str(s.costs.ownership) if s.costs.ownership is not None else None,
                ],
                "score": [str(b.weighted_low) if b.weighted_low is not None else None, str(s.weighted_low) if s.weighted_low is not None else None],
                "requirement_changes": req_changes,
            }
        )
    return {
        "ranking": [before.ranking, after.ranking],
        "recommended": [before.recommendation.get("supplier"), after.recommendation.get("supplier")],
        "status": [before.recommendation.get("status"), after.recommendation.get("status")],
        "best_five_year_value": [before.best_five_year_value, after.best_five_year_value],
        "changed": before.ranking != after.ranking or before.recommendation.get("supplier") != after.recommendation.get("supplier"),
        "suppliers": changes,
    }
