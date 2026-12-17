"""Acquisition and five-year ownership cost with Decimal arithmetic.

Rules:
- Unknown amounts stay unknown; they are never treated as zero.
- A modelled range for a missing amount is labelled as an assumption and never used for eligibility.
- Lines are reconciled (quantity x rate vs amount, lines vs submitted total) per source document.
- Undiscounted cash amounts; VAT is computed separately at the tender's stated rate.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..domain import EvidenceRef, Fact, Finding, money
from ..extraction.pipeline import Snapshot

CATEGORIES = ["supply", "installation", "freight", "testing", "training_spares", "other", "discount"]
LABELS = {
    "supply": "Equipment supply",
    "installation": "Installation",
    "freight": "Freight and delivery",
    "testing": "Testing, commissioning, inspection",
    "training_spares": "Training and spares",
    "other": "Other items",
    "discount": "Discounts",
}


class CostItem(BaseModel):
    category: str
    label: str
    state: Literal["known", "unknown", "assumption", "conflicting"]
    amount: Decimal | None = None
    low: Decimal | None = None
    high: Decimal | None = None
    note: str | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)


class CostBreakdown(BaseModel):
    supplier: str
    primary_source: str | None = None
    items: list[CostItem] = Field(default_factory=list)
    acquisition_state: Literal["known", "unknown", "range"] = "unknown"
    acquisition: Decimal | None = None
    acquisition_low: Decimal | None = None
    acquisition_high: Decimal | None = None
    submitted_total: Decimal | None = None
    vat_basis: str | None = None
    vat_basis_state: str = "unknown"
    vat_rate: Decimal | None = None
    vat_amount: Decimal | None = None
    maintenance_years: list[dict[str, Any]] = Field(default_factory=list)
    maintenance_state: Literal["known", "unknown", "conflicting"] = "unknown"
    maintenance_total: Decimal | None = None
    warranty_overlap_years: list[int] = Field(default_factory=list)
    ownership_state: Literal["known", "unknown", "range"] = "unknown"
    ownership: Decimal | None = None
    ownership_low: Decimal | None = None
    ownership_high: Decimal | None = None
    assumptions: list[str] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)


def _d(v: Any) -> Decimal | None:
    if v is None:
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def _by_source(facts: list[Fact]) -> dict[str, list[Fact]]:
    out: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        if f.key.startswith("line.") or f.key == "price.submitted_total":
            out[f.evidence.document_id].append(f)
    return out


def _source_totals(supplier: str, facts: list[Fact], findings: list[Finding], group_qty: dict[str, int]) -> dict[str, Any]:
    cats: dict[str, Decimal] = defaultdict(Decimal)
    refs: dict[str, list[EvidenceRef]] = defaultdict(list)
    excluded: set[str] = set()
    seen_cat_lines: dict[str, list[Fact]] = defaultdict(list)
    line_amount: dict[int, Decimal] = {}
    submitted = None
    for f in facts:
        if f.key == "price.submitted_total":
            submitted = _d(f.value)
            refs["total"].append(f.evidence)
            continue
        cat = f.key.split(".", 1)[1]
        item = f.value
        if item.get("excluded"):
            excluded.add(cat)
            refs[cat].append(f.evidence)
            continue
        amount = _d(item.get("amount"))
        qty = item.get("qty")
        rate = _d(item.get("rate"))
        if amount is None and qty is not None and rate is not None:
            amount = money(rate * qty)
            refs[cat].append(f.evidence.model_copy(update={"excerpt": f"{f.evidence.excerpt} (formula not evaluated; recomputed {qty} x {rate})"}))
        else:
            refs[cat].append(f.evidence)
        if amount is None:
            continue
        if qty is not None and rate is not None and _d(item.get("amount")) is not None and money(rate * qty) != money(amount):
            findings.append(
                Finding(
                    supplier=supplier,
                    type="arithmetic_mismatch",
                    message=f"{item.get('description', cat)}: {qty} x {rate:,.2f} = {money(rate * qty):,.2f} but the line shows {money(amount):,.2f}. The unit rate prevails; the corrected amount is used.",
                    evidence=[f.evidence],
                )
            )
            amount = money(rate * qty)
        g = item.get("group")
        if g and qty is not None and g in group_qty and qty != group_qty[g]:
            findings.append(
                Finding(supplier=supplier, type="quantity_mismatch", message=f"Group {g}: {qty} offered, {group_qty[g]} required.", evidence=[f.evidence])
            )
        if cat not in ("supply", "discount"):
            same = [x for x in seen_cat_lines[cat] if line_amount.get(id(x)) == amount]
            seen_cat_lines[cat].append(f)
            line_amount[id(f)] = amount
            if same:
                # An identical repeated charge is counted once; the repetition is reported, never added.
                continue
        cats[cat] += amount
    for cat, lines in seen_cat_lines.items():
        if len(lines) > 1:
            amounts = {line_amount.get(id(x)) for x in lines}
            handling = "Identical amounts are counted once" if len(amounts) < len(lines) else "Different amounts are both included as submitted"
            findings.append(
                Finding(
                    supplier=supplier,
                    type="possible_duplicate_charge",
                    message=f"{len(lines)} separate {LABELS.get(cat, cat).lower()} lines in one document ({', '.join(str(x.value.get('description')) for x in lines)}). {handling}; confirm with the bidder.",
                    evidence=[x.evidence for x in lines],
                )
            )
    computed = money(sum(cats.values(), Decimal(0)))
    if submitted is not None and computed != money(submitted) and cats:
        findings.append(
            Finding(
                supplier=supplier,
                type="total_mismatch",
                message=f"Line items sum to {computed:,.2f}; submitted total is {money(submitted):,.2f} (difference {money(submitted - computed):,.2f}).",
                evidence=refs["total"][:1] + [r for c in cats for r in refs[c][:1]],
            )
        )
    return {"cats": dict(cats), "refs": dict(refs), "excluded": excluded, "submitted": submitted}


def compute_costs(
    snap: Snapshot,
    supplier: str,
    profile_years: int | None,
    vat_rate: Decimal | None,
    warranty_months: int | None,
    assumptions: dict[str, Any],
    install_range: tuple[Decimal, Decimal] | None,
) -> CostBreakdown:
    facts = snap.supplier_facts(supplier)
    findings: list[Finding] = []
    group_qty = {g.code: g.qty for g in snap.profile.groups if g.qty}
    sources = _by_source(facts)
    totals = {doc_id: _source_totals(supplier, fs, findings, group_qty) for doc_id, fs in sources.items()}
    # Primary source: the quotation if present (the formal offer), else the workbook.
    order = sorted(totals, key=lambda d: (snap.docs[d].doc_type != "quotation", snap.docs[d].extracted.filename))
    cb = CostBreakdown(supplier=supplier, vat_rate=vat_rate)
    if not order:
        cb.findings = findings
        return cb
    primary = totals[order[0]]
    cb.primary_source = snap.docs[order[0]].extracted.filename
    cb.submitted_total = money(primary["submitted"]) if primary["submitted"] is not None else None
    for other_id in order[1:]:
        other = totals[other_id]
        for cat in CATEGORIES:
            a, b = primary["cats"].get(cat), other["cats"].get(cat)
            if a is not None and b is not None and money(a) != money(b):
                findings.append(
                    Finding(
                        supplier=supplier,
                        type="price_conflict",
                        message=f"{LABELS[cat]}: {money(a):,.2f} in {cb.primary_source} vs {money(b):,.2f} in {snap.docs[other_id].extracted.filename}.",
                        evidence=primary["refs"].get(cat, [])[:1] + other["refs"].get(cat, [])[:1],
                    )
                )
    vat = snap.resolve(supplier, "price.vat_basis")
    cb.vat_basis_state = vat.state
    cb.vat_basis = str(vat.value) if vat.state == "known" else None
    if vat.state == "conflicting":
        findings.append(
            Finding(
                supplier=supplier,
                type="vat_basis_conflict",
                message="Documents disagree on whether prices include VAT: " + "; ".join(f"{v.value} ({v.evidence.label()})" for v in vat.values),
                evidence=[v.evidence for v in vat.values],
            )
        )
    divisor = Decimal(1) + vat_rate if (cb.vat_basis == "inclusive" and vat_rate is not None) else None
    if divisor is not None:
        cb.assumptions.append(f"Prices stated inclusive of VAT; converted to ex-VAT by dividing by {divisor}.")

    known_sum = Decimal(0)
    unknown_parts: list[str] = []
    low_extra = high_extra = Decimal(0)
    for cat in CATEGORIES:
        refs = primary["refs"].get(cat, [])
        amount = primary["cats"].get(cat)
        if cat == "installation" and amount is None:
            override = assumptions.get(f"installation:{supplier}")
            note = "Excluded from the offer (by others)" if "installation" in primary["excluded"] else "Not priced in the offer"
            if override is not None:
                amt = money(Decimal(str(override)))
                cb.items.append(
                    CostItem(
                        category=cat, label=LABELS[cat], state="assumption", amount=amt, note=f"{note}; buyer assumption of {amt:,.2f} applied", evidence=refs
                    )
                )
                cb.assumptions.append(f"Installation for {supplier} assumed at {amt:,.2f} (buyer input, not evidenced).")
                low_extra += amt
                high_extra += amt
            elif install_range is not None:
                lo, hi = install_range
                cb.items.append(
                    CostItem(
                        category=cat,
                        label=LABELS[cat],
                        state="unknown",
                        low=lo,
                        high=hi,
                        note=f"{note}; modelled range from other bids' installation prices",
                        evidence=refs,
                    )
                )
                cb.assumptions.append(
                    f"Installation range {lo:,.2f} - {hi:,.2f} modelled from other bids; used for indicative scoring only, never for eligibility."
                )
                low_extra += lo
                high_extra += hi
                unknown_parts.append(cat)
            else:
                cb.items.append(CostItem(category=cat, label=LABELS[cat], state="unknown", note=note, evidence=refs))
                unknown_parts.append(cat)
            continue
        if amount is None:
            continue
        if divisor is not None:
            amount = amount / divisor
        amount = money(amount)
        cb.items.append(CostItem(category=cat, label=LABELS[cat], state="known", amount=amount, evidence=refs))
        known_sum += amount
    if not unknown_parts:
        cb.acquisition = money(known_sum + low_extra)
        cb.acquisition_state = "known"
        if low_extra:
            cb.acquisition_state = "range"
            cb.acquisition_low = cb.acquisition_high = cb.acquisition
            cb.acquisition = None
    elif install_range is not None and unknown_parts == ["installation"]:
        cb.acquisition_state = "range"
        cb.acquisition_low = money(known_sum + low_extra)
        cb.acquisition_high = money(known_sum + high_extra)
    if cb.acquisition is not None and vat_rate is not None:
        cb.vat_amount = money(cb.acquisition * vat_rate)

    years = profile_years or 5
    warranty_years = (warranty_months or 0) // 12
    total = Decimal(0)
    state: Literal["known", "unknown", "conflicting"] = "known"
    for y in range(1, years + 1):
        r = snap.resolve(supplier, f"maintenance.year{y}")
        entry: dict[str, Any] = {"year": y, "state": r.state, "amount": None, "evidence": [v.evidence.model_dump() for v in r.values][:2]}
        if r.state == "known":
            amt = money(Decimal(str(r.value)))
            if divisor is not None:
                amt = money(amt / divisor)
            entry["amount"] = str(amt)
            entry["note"] = "included in warranty" if amt == 0 else None
            total += amt
            if amt > 0 and y <= warranty_years:
                cb.warranty_overlap_years.append(y)
        elif r.state == "conflicting":
            state = "conflicting"
        else:
            state = "unknown" if state != "conflicting" else state
        cb.maintenance_years.append(entry)
    cb.maintenance_state = state
    cb.maintenance_total = money(total) if state == "known" else None
    if cb.warranty_overlap_years:
        cb.assumptions.append(
            f"Maintenance is charged in warranty year(s) {', '.join(map(str, cb.warranty_overlap_years))}. The fee is counted once; the warranty covers defects and adds no cost."
        )
    if cb.maintenance_total is not None and cb.acquisition_state == "known" and cb.acquisition is not None:
        cb.ownership = money(cb.acquisition + cb.maintenance_total)
        cb.ownership_state = "known"
    elif cb.maintenance_total is not None and cb.acquisition_state == "range":
        cb.ownership_state = "range"
        cb.ownership_low = money(cb.acquisition_low + cb.maintenance_total)  # type: ignore[operator]
        cb.ownership_high = money(cb.acquisition_high + cb.maintenance_total)  # type: ignore[operator]
    cb.findings = findings
    return cb


def installation_range(snap: Snapshot) -> tuple[Decimal, Decimal] | None:
    vals = []
    for s in snap.suppliers:
        for f in snap.supplier_facts(s):
            if (
                f.key == "line.installation"
                and not f.value.get("excluded")
                and f.value.get("amount")
                and snap.docs[f.evidence.document_id].doc_type == "quotation"
            ):
                vals.append(Decimal(str(f.value["amount"])))
    if len(vals) < 2:
        return None
    return money(min(vals)), money(max(vals))
