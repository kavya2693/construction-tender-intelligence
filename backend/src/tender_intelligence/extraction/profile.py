"""Tender profile: the buyer's requirements, read from the RFP, specification, evaluation policy
and buyer addenda. Every value keeps its evidence; anything not found stays unknown."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from ..domain import EvidenceRef
from ..ingest.readers import ExtractedDoc
from . import parsers
from .config import CategoryConfig

DEFAULT_WEIGHTS = {
    "acquisition_cost": 35,
    "ownership_cost_5y": 25,
    "technical": 15,
    "programme": 10,
    "contract_risk": 10,
    "supplier_history": 5,
}
WEIGHT_ALIASES = {
    "acquisition cost": "acquisition_cost",
    "ownership cost 5y": "ownership_cost_5y",
    "five-year ownership cost": "ownership_cost_5y",
    "technical": "technical",
    "technical merit": "technical",
    "programme": "programme",
    "contract risk": "contract_risk",
    "supplier history": "supplier_history",
}


class GroupRequirement(BaseModel):
    code: str
    name: str = ""
    qty: int | None = None
    thresholds: dict[str, Decimal] = Field(default_factory=dict)
    flags: dict[str, bool] = Field(default_factory=dict)


class TenderProfile(BaseModel):
    ref: str | None = None
    category: str = "elevators"
    currency: str = "AED"
    budget_cap: Decimal | None = None
    budget_basis: str = "acquisition cost excluding VAT"
    vat_rate: Decimal | None = None
    loa_date: dt.date | None = None
    delivery_target_weeks: int | None = None
    delivery_status: str = "preferred"
    installation_deadline_weeks: int | None = None
    installation_status: str = "mandatory"
    handover_deadline_weeks: int | None = None
    handover_status: str = "mandatory"
    min_warranty_months: int | None = None
    warranty_start: str = "handover"
    maintenance_years: int | None = None
    min_validity_days: int | None = None
    weights: dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    weights_source: str = "default"
    tie_threshold: Decimal = Decimal("0.10")
    groups: list[GroupRequirement] = Field(default_factory=list)
    evidence: dict[str, EvidenceRef] = Field(default_factory=dict)
    overrides: dict[str, Any] = Field(default_factory=dict)

    def unknown_fields(self) -> list[str]:
        names = [
            "budget_cap",
            "loa_date",
            "delivery_target_weeks",
            "installation_deadline_weeks",
            "handover_deadline_weeks",
            "min_warranty_months",
            "maintenance_years",
            "min_validity_days",
            "vat_rate",
        ]
        return [n for n in names if getattr(self, n) is None] + ([] if self.groups else ["groups"])

    def group(self, code: str) -> GroupRequirement | None:
        return next((g for g in self.groups if g.code == code), None)


MILESTONES = [("delivery", r"deliver"), ("installation", r"install"), ("handover", r"handover|hand-over|taking over")]


def _date(text: str) -> dt.date | None:
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", text)
    if not m:
        return None
    try:
        return dt.datetime.strptime(" ".join(m.groups()), "%d %B %Y").date()
    except ValueError:
        return None


def build_profile(docs: list[tuple[str, ExtractedDoc]], cfg: CategoryConfig) -> TenderProfile:
    """docs: (doc_type, extracted) for buyer documents, including buyer messages (addenda)."""
    p = TenderProfile(category=cfg.category)
    for dtype, doc in docs:
        if dtype in ("rfp", "specification", "evaluation_policy"):
            _scan_lines(p, doc)
            _scan_tables(p, doc, cfg)
    for dtype, doc in sorted(docs, key=lambda d: (d[1].message or {}).get("date", "")):
        if dtype == "message" and doc.message and "addendum" in doc.message["subject"].lower():
            _apply_addendum(p, doc)
    return p


def _set(p: TenderProfile, field: str, value: Any, ref: EvidenceRef) -> None:
    if getattr(p, field) is None or field in ("weights",):
        setattr(p, field, value)
        p.evidence[field] = ref


def _scan_lines(p: TenderProfile, doc: ExtractedDoc) -> None:
    text_lines = doc.lines
    for i, ln in enumerate(text_lines):
        t = ln.text
        low = t.lower()
        joined = t + " " + (text_lines[i + 1].text if i + 1 < len(text_lines) else "")
        if p.ref is None:
            m = re.search(r"\b(SYN-[A-Z]{3}-\d{4}(?:-[A-Z0-9]+)?|[A-Z]{2,5}-\d{3,}-[A-Z0-9-]+)\b", t)
            if m and ("tender" in low or "reference" in low or "(" in t):
                p.ref = m.group(1)
                p.evidence["ref"] = ln.ref
        if "budget" in low or "cost cap" in low:
            vals = parsers.money_values(joined)
            if vals and p.budget_cap is None:
                _set(p, "budget_cap", vals[0], ln.ref)
        if "letter of award" in low or re.search(r"\bloa\b", low):
            d = _date(joined)
            if d and p.loa_date is None:
                _set(p, "loa_date", d, ln.ref)
        if "vat" in low and "%" in t:
            m = re.search(r"(\d+(?:\.\d+)?)\s*%", t)
            if m and p.vat_rate is None:
                _set(p, "vat_rate", Decimal(m.group(1)) / 100, ln.ref)
        if "warranty" in low and ("at least" in low or "minimum" in low):
            mo = parsers.months(joined)
            if mo:
                _set(p, "min_warranty_months", mo, ln.ref)
                ev = parsers.start_event(joined)
                if ev:
                    p.warranty_start = ev
        if "maintenance" in low:
            m = re.search(r"years?\s*1\s*(?:to|-|\u2013)\s*(\d+)", joined.lower())
            if m and p.maintenance_years is None:
                _set(p, "maintenance_years", int(m.group(1)), ln.ref)
        if "validity" in low:
            m = re.search(r"(\d+)\s*days", joined.lower())
            if m and p.min_validity_days is None:
                _set(p, "min_validity_days", int(m.group(1)), ln.ref)
        if "tied" in low or "tie" in low.split():
            m = re.search(r"within\s+(\d+(?:\.\d+)?)\s*points", joined.lower())
            if m:
                p.tie_threshold = Decimal(m.group(1))


def _header_map(header: list[str], cfg: CategoryConfig) -> dict[str, int]:
    out: dict[str, int] = {}
    for idx, h in enumerate(header):
        hl = h.lower()
        if hl in ("group", "lift group", "equipment group", "ref", "tag", "code") and "code" not in out:
            out["code"] = idx
        elif hl.startswith(("description", "equipment", "item")) and "name" not in out:
            out["name"] = idx
        elif hl in ("qty", "quantity", "no.", "number") and "qty" not in out:
            out["qty"] = idx
        elif "firefighting" in hl or "refrigerant" in hl:
            out["flag:" + ("firefighting" if "firefighting" in hl else "refrigerant")] = idx
        else:
            for attr, a in cfg.attributes.items():
                if attr not in out and any(hint in hl for hint in a.header_hints):
                    out[attr] = idx
                    break
    return out


def _scan_tables(p: TenderProfile, doc: ExtractedDoc, cfg: CategoryConfig) -> None:
    for table in doc.tables:
        if not table.rows:
            continue
        header = [c.text for c in table.rows[0]]
        hl = " ".join(header).lower()
        if "milestone" in hl or ("requirement" in hl and "status" in hl):
            _milestones(p, table.rows)
            continue
        if "weight" in hl:
            _weights(p, table.rows)
            continue
        hmap = _header_map(header, cfg)
        if "code" in hmap and any(a in hmap for a in cfg.attributes):
            for row in table.rows[1:]:
                code = row[hmap["code"]].text.strip()
                if not code or len(code) > 12:
                    continue
                g = p.group(code) or GroupRequirement(code=code)
                if g not in p.groups:
                    p.groups.append(g)
                if "name" in hmap and not g.name:
                    g.name = row[hmap["name"]].text
                if "qty" in hmap and g.qty is None:
                    q = parsers.integer(row[hmap["qty"]].text)
                    if q:
                        g.qty = int(q[0])  # type: ignore[call-overload]
                for attr, a in cfg.attributes.items():
                    if attr in hmap and attr not in g.thresholds:
                        parsed = parsers.PARSERS[a.parser](row[hmap[attr]].text, header[hmap[attr]])
                        if parsed is not None:
                            g.thresholds[attr] = Decimal(str(parsed[0]))
                            p.evidence[f"group.{code}.{attr}"] = row[hmap[attr]].ref
                for key, idx in hmap.items():
                    if key.startswith("flag:"):
                        g.flags[key[5:]] = row[idx].text.strip().lower() in ("yes", "y", "true", "required")


def _milestones(p: TenderProfile, rows: list[list[Any]]) -> None:
    for row in rows[1:]:
        texts = [c.text for c in row]
        name = texts[0].lower()
        joined = " ".join(texts)
        weeks = re.search(r"(\d+)\s*weeks", joined.lower())
        if not weeks:
            continue
        status = "mandatory" if "mandatory" in joined.lower() else "preferred" if "preferred" in joined.lower() else "mandatory"
        ref = row[min(2, len(row) - 1)].ref
        w = int(weeks.group(1))
        if re.search(r"deliver", name):
            _set(p, "delivery_target_weeks", w, ref)
            p.delivery_status = status
        elif re.search(r"install", name):
            _set(p, "installation_deadline_weeks", w, ref)
            p.installation_status = status
        elif re.search(r"handover|hand-over|taking over", name):
            _set(p, "handover_deadline_weeks", w, ref)
            p.handover_status = status


def _weights(p: TenderProfile, rows: list[list[Any]]) -> None:
    weights: dict[str, int] = {}
    ref = None
    for row in rows[1:]:
        name = " ".join(row[0].text.lower().replace("_", " ").split())
        key = WEIGHT_ALIASES.get(name)
        if key is None:
            continue
        m = re.search(r"\d+", row[1].text)
        if m:
            weights[key] = int(m.group(0))
            ref = ref or row[1].ref
    if weights and ref is not None:
        p.weights = weights
        p.weights_source = "evaluation policy"
        p.evidence["weights"] = ref


def _apply_addendum(p: TenderProfile, doc: ExtractedDoc) -> None:
    for ln in doc.lines:
        low = ln.text.lower()
        m = re.search(r"(\d+)\s*weeks after loa", low)
        if not m:
            continue
        w = int(m.group(1))
        for field, pat in MILESTONES:
            if re.search(pat, low):
                attr = {"delivery": "delivery_target_weeks", "installation": "installation_deadline_weeks", "handover": "handover_deadline_weeks"}[field]
                p.overrides[attr] = {"from": getattr(p, attr), "to": w, "message_id": doc.message["message_id"] if doc.message else None}
                setattr(p, attr, w)
                p.evidence[attr] = ln.ref
                break
