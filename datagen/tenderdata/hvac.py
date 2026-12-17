"""Held-out HVAC tender: a different category, document set and layout from the elevator tenders.

Used only to test whether extraction and evaluation generalise through the category configuration.
Nothing in the backend is tuned against this dataset.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import shutil
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .elevators import _addr, _eml
from .model import q
from .render import DocxSpec, PdfSpec, SheetSpec, write_docx, write_pdf, write_xlsx

SYN = "SYNTHETIC - fictional tender for software evaluation"
BUYER = "Commercial Team <commercial@meridianbay.invalid>"
NAMES = [
    "Corvane Climate Systems",
    "Halvard Cooling Engineering",
    "Ostrava Air Technologies",
    "Pemberly Thermal Services",
    "Quillon Mechanical Contracting",
    "Tessaro Plant Services",
]


@dataclass(frozen=True)
class Group:
    code: str
    name: str
    qty: int
    min_kw: Decimal
    min_cop: Decimal | None
    min_airflow: Decimal | None
    refrigerant: bool


GROUPS = [
    Group("CH", "Water-cooled centrifugal chiller", 3, Decimal("1400"), Decimal("6.0"), None, True),
    Group("AH", "Air handling unit", 8, Decimal("150"), None, Decimal("12"), False),
]


@dataclass
class Tender:
    ref: str
    budget: Decimal = Decimal("11500000.00")
    loa: dt.date = dt.date(2027, 5, 3)
    delivery_target: int = 18
    install_deadline: int = 30
    handover_deadline: int = 34
    min_warranty: int = 18
    maint_years: int = 5
    min_validity: int = 120
    vat: Decimal = Decimal("0.05")
    weights: dict[str, int] = field(
        default_factory=lambda: {"acquisition_cost": 30, "ownership_cost_5y": 30, "technical": 20, "programme": 10, "contract_risk": 5, "supplier_history": 5}
    )


@dataclass
class Bid:
    name: str
    role: str
    code: str
    kw: dict[str, Decimal]
    cop: Decimal
    airflow: Decimal
    unit_price: dict[str, Decimal]
    install: Decimal
    logistics: Decimal
    commissioning: Decimal
    training: Decimal
    maintenance: list[Decimal | None]
    delivery_weeks: int
    install_weeks: int
    handover_weeks: int
    warranty_months: int
    validity_days: int
    refrigerant_statement: bool = True
    capacity_in_tr: bool = False
    cop_as_eer: bool = False
    durations_in_days: bool = False

    def acquisition(self) -> Decimal:
        supply = sum(self.unit_price[g.code] * g.qty for g in GROUPS)
        return q(supply + self.install + self.logistics + self.commissioning + self.training)

    def maintenance_total(self) -> Decimal | None:
        if any(m is None for m in self.maintenance):
            return None
        return q(sum(m for m in self.maintenance if m is not None))


def _bids(rng: random.Random) -> list[Bid]:
    names = rng.sample(NAMES, 4)
    roles = ["compliant", "low_efficiency", "missing_maintenance", "late_programme"]
    rng.shuffle(roles)
    out = []
    for name, role in zip(names, roles, strict=True):
        j = Decimal(str(round(rng.uniform(0.97, 1.03), 3)))
        base_m = q(Decimal("210000") * j)
        b = Bid(
            name=name,
            role=role,
            code="TQ-" + hashlib.sha1(name.encode()).hexdigest()[:4].upper(),
            kw={"CH": Decimal("1450"), "AH": Decimal("165")},
            cop=Decimal("6.3"),
            airflow=Decimal("13.5"),
            unit_price={"CH": q(Decimal("1850000") * j), "AH": q(Decimal("265000") * j)},
            install=q(Decimal("1150000") * j),
            logistics=q(Decimal("180000") * j),
            commissioning=q(Decimal("140000") * j),
            training=q(Decimal("60000") * j),
            maintenance=[q(base_m * Decimal("1.04") ** i) for i in range(5)],
            delivery_weeks=16,
            install_weeks=11,
            handover_weeks=3,
            warranty_months=24,
            validity_days=150,
        )
        if role == "low_efficiency":
            b.cop = Decimal("19.4")  # EER in Btu/Wh, about 5.69 COP
            b.cop_as_eer = True
            b.unit_price["CH"] = q(b.unit_price["CH"] * Decimal("0.92"))
        elif role == "missing_maintenance":
            b.maintenance[3] = None
            b.maintenance[4] = None
            b.capacity_in_tr = True
        elif role == "late_programme":
            b.delivery_weeks = 21
            b.install_weeks = 12
            b.durations_in_days = True
        out.append(b)
    return out


def _wk(b: Bid, weeks: int) -> str:
    return f"{weeks * 7} days" if b.durations_in_days else f"{weeks} weeks"


def _tender_docs(t: Tender, out: Path) -> None:
    d = out / "tender"
    itt = PdfSpec(f"Invitation to Tender - Central Plant HVAC Works ({t.ref})", header_note=SYN)
    itt.kv(
        [
            ("Tender reference", t.ref),
            ("Employer", "Meridian Bay Developments (fictional)"),
            ("Works", "Central cooling plant and air handling, Tower 2 (fictional)"),
            ("Currency", "AED"),
        ]
    )
    itt.h("A. Equipment schedule")
    rows = [["Tag", "Equipment", "Qty", "Nominal capacity (min)", "Minimum COP", "Supply airflow (min)", "Low-GWP refrigerant"]]
    for g in GROUPS:
        rows.append(
            [
                g.code,
                g.name,
                str(g.qty),
                f"{g.min_kw} kW",
                str(g.min_cop) if g.min_cop else "-",
                f"{g.min_airflow} m3/s" if g.min_airflow else "-",
                "Required" if g.refrigerant else "-",
            ]
        )
    itt.table(rows)
    itt.h("B. Commercial")
    itt.p(
        f"Cost cap for the works: AED {t.budget:,.2f} excluding VAT, applied to supply, installation, logistics, commissioning and training. Maintenance is evaluated over years 1 to {t.maint_years} after handover."
    )
    itt.p(f"VAT at {int(t.vat * 100)}% is excluded from all comparisons.")
    itt.p(f"Tender validity: offers shall remain valid for {t.min_validity} days.")
    itt.p(f"Defects liability: warranty of at least {t.min_warranty} months from handover.")
    itt.h("C. Time for completion")
    itt.p(f"Dates are measured from the Letter of Award, assumed {t.loa.strftime('%d %B %Y')}.")
    itt.table(
        [
            ["Milestone", "Meaning", "Deadline", "Status"],
            ["Plant delivered to site", "Chillers and AHUs on site", f"{t.delivery_target} weeks", "Preferred"],
            ["Installation complete", "Plant set, piped and wired", f"{t.install_deadline} weeks", "Mandatory"],
            ["Handover (taking over)", "Commissioned and accepted", f"{t.handover_deadline} weeks", "Mandatory"],
        ]
    )
    write_pdf(d / "Invitation_to_Tender.pdf", itt)

    crit = PdfSpec(f"Award Criteria and Evaluation Methodology ({t.ref})", header_note=SYN)
    crit.p("Mandatory requirements are a pass/fail gate. Unknown or conflicting evidence prevents an unconditional recommendation.")
    crit.table([["Criterion", "Weight"]] + [[k.replace("_", " "), str(v)] for k, v in t.weights.items()])
    crit.p("Scores within 0.10 points are tied.")
    write_pdf(d / "Award_Criteria.pdf", crit)

    rows2: list[tuple[int, list[object]]] = [(1, [f"Bill of Quantities - {t.ref}"]), (2, [SYN]), (4, ["Ref", "Description", "Unit", "Qty"])]
    r = 5
    for g in GROUPS:
        rows2.append((r, [g.code, g.name, "nr", g.qty]))
        r += 1
    for item in ["Installation", "Logistics to site", "Testing and commissioning", "Training"]:
        rows2.append((r, ["G", item, "item", 1]))
        r += 1
    write_xlsx(d / "Bill_of_Quantities.xlsx", [SheetSpec("BOQ", rows2, {"B": 50}, [4])])


def _bid_docs(t: Tender, b: Bid, folder: Path) -> None:
    pp = PdfSpec(f"Price Proposal - {b.name} - {t.ref}", header_note=SYN)
    pp.p(f"Proposal reference {b.code}. Prices in AED, excluding VAT.")
    rows = [["Ref", "Description", "Qty", "Rate (AED)", "Amount (AED)"]]
    for g in GROUPS:
        rows.append([g.code, f"{g.name}, group {g.code}", str(g.qty), f"{b.unit_price[g.code]:,.2f}", f"{b.unit_price[g.code] * g.qty:,.2f}"])
    for label, v in [
        ("Installation and rigging", b.install),
        ("Logistics and delivery to site", b.logistics),
        ("Testing and commissioning", b.commissioning),
        ("Operator training", b.training),
    ]:
        rows.append(["G", label, "1", f"{v:,.2f}", f"{v:,.2f}"])
    rows.append(["", "Total excluding VAT", "", "", f"{b.acquisition():,.2f}"])
    pp.table(rows)
    pp.h("Time for completion")
    pp.p(f"Delivery to site: {_wk(b, b.delivery_weeks)} from LoA")
    pp.p(f"Installation: {_wk(b, b.install_weeks)} after delivery")
    pp.p(f"Commissioning and handover: {_wk(b, b.handover_weeks)} after installation")
    pp.p(f"This proposal is valid for {b.validity_days} days.")
    write_pdf(folder / "Price_Proposal.pdf", pp)

    eq = DocxSpec(f"Equipment Data - {b.name}")
    ch_cap = f"{(b.kw['CH'] / Decimal('3.517')).quantize(Decimal('1'))} TR" if b.capacity_in_tr else f"{b.kw['CH']} kW"
    eff = f"EER {b.cop}" if b.cop_as_eer else f"COP {b.cop}"
    eq.section(
        "Performance data",
        [
            ["Tag", "Model", "Nominal capacity", "Efficiency", "Supply airflow"],
            ["CH", "CX-1450", ch_cap, eff, "-"],
            ["AH", "AX-165", f"{b.kw['AH']} kW", "-", f"{b.airflow} m3/s"],
        ],
    )
    if b.refrigerant_statement:
        eq.section("Refrigerant", "The chillers use R-1233zd(E), a low-GWP refrigerant with GWP below 10.")
    eq.section("Fans", "AHU supply fans are EC fan arrays with variable speed control.")
    write_docx(folder / "Equipment_Data.docx", eq)

    ct = DocxSpec(f"Commercial Terms - {b.name}")
    ct.section("Warranty", f"Warranty: {b.warranty_months} months from handover covering parts and labour.")
    fees = [["Year after handover", "Annual fee (AED)"]] + [
        [str(i + 1), f"{m:,.2f}" if m is not None else "To be advised"] for i, m in enumerate(b.maintenance)
    ]
    ct.section("Service agreement fees", "Comprehensive preventive and breakdown maintenance.", fees)
    ct.section("Payment", "Payment: 10% advance against an advance payment guarantee, 80% on delivery pro rata, 10% on handover.")
    write_docx(folder / "Commercial_Terms.docx", ct)


def _answer(t: Tender, bids: list[Bid]) -> dict[str, Any]:
    key: dict[str, Any] = {"tender_ref": t.ref, "category": "hvac", "held_out": True, "bidders": {}}
    for b in bids:
        cop = (b.cop / Decimal("3.412")).quantize(Decimal("0.01")) if b.cop_as_eer else b.cop
        install_week = b.delivery_weeks + b.install_weeks
        handover_week = install_week + b.handover_weeks
        maint = b.maintenance_total()
        r = {
            "R-CAP-CH": "pass" if b.kw["CH"] >= GROUPS[0].min_kw else "fail",
            "R-EFF-CH": "pass" if cop >= GROUPS[0].min_cop else "fail",  # type: ignore[operator]
            "R-CAP-AH": "pass" if b.kw["AH"] >= GROUPS[1].min_kw else "fail",
            "R-REFR": "pass" if b.refrigerant_statement else "unknown",
            "R-WARRANTY": "pass" if b.warranty_months >= t.min_warranty else "fail",
            "R-MAINT-PRICED": "pass" if maint is not None else "unknown",
            "R-VALIDITY": "pass" if b.validity_days >= t.min_validity else "fail",
            "R-INSTALL-DEADLINE": "pass" if install_week <= t.install_deadline else "fail",
            "R-HANDOVER-DEADLINE": "pass" if handover_week <= t.handover_deadline else "fail",
            "R-BUDGET": "pass" if b.acquisition() <= t.budget else "fail",
        }
        elig = "ineligible" if "fail" in r.values() else "conditional" if "unknown" in r.values() else "eligible"
        key["bidders"][b.name] = {
            "principal_issue": b.role,
            "requirements": r,
            "eligibility": elig,
            "acquisition_ex_vat": str(b.acquisition()),
            "maintenance_5y": str(maint) if maint is not None else None,
            "ownership_5y": str(q(b.acquisition() + maint)) if maint is not None else None,
        }
    elig = {n: v for n, v in key["bidders"].items() if v["eligibility"] == "eligible"}
    key["best_eligible_5y"] = min(elig, key=lambda n: Decimal(elig[n]["ownership_5y"])) if elig else None
    return key


def generate_hvac(seed: int, out: Path, answers: Path) -> dict[str, Any]:
    rng = random.Random(seed * 7919 + 13)
    t = Tender(ref=f"SYN-HVC-{seed:04d}")
    bids = _bids(rng)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    _tender_docs(t, out)
    for b in bids:
        _bid_docs(t, b, out / "bids" / b.name)
    when = dt.datetime(2027, 3, 1, 10, 0)
    _eml(
        out / "correspondence" / "msg-001.eml",
        f"MSG-{t.ref}-001",
        BUYER,
        "All tenderers",
        f"{t.ref} - Tender issued",
        when,
        "The tender documents are issued. Questions must be sent in writing.",
    )
    _eml(
        out / "correspondence" / "msg-002.eml",
        f"MSG-{t.ref}-002",
        _addr(bids[0].name),
        BUYER,
        f"{t.ref} - Query on plant room access",
        when + dt.timedelta(days=4),
        "Please confirm the crane access route to the plant room.",
    )
    files = sorted(p for p in out.rglob("*") if p.is_file())
    manifest = {
        "tender_ref": t.ref,
        "seed": seed,
        "category": "hvac",
        "synthetic": True,
        "files": [{"path": str(p.relative_to(out)), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in files],
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    key = _answer(t, bids)
    key["seed"] = seed
    answers.mkdir(parents=True, exist_ok=True)
    (answers / f"{t.ref}.json").write_text(json.dumps(key, indent=2))
    return key
