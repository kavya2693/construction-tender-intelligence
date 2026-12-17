"""Seeded scenario model for the synthetic elevator tender.

Every number here is a scenario assumption for a fictional project. Nothing in this module
represents market prices, building regulations or engineering certification.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

D = Decimal
CENT = D("0.01")

SUPPLIER_NAME_POOL = [
    "Kestrel Vertical Systems",
    "Duneglass Elevators Trading",
    "Orvane Lift Engineering",
    "Talvio Mobility Solutions",
    "Brightwell Ascent Contracting",
    "Lumeq Vertical Transport",
    "Sarnak Hoisting Services",
    "Velora Lifts Middle East",
    "Corvane Elevator Works",
    "Pellucid Lift Systems",
]
# Used only by the held-out evaluation set, so no held-out bidder shares a name with the benchmark.
HELDOUT_NAME_POOL = [
    "Altamira Conveyance Group",
    "Benthos Vertical Mobility",
    "Cinder Peak Elevators",
    "Driftline Lift Contracting",
    "Estuary Hoist Technologies",
    "Fennwick Elevation Services",
    "Gilded Shaft Engineering",
    "Harrowgate Lift Partners",
    "Ironbark Vertical Works",
    "Juniper Ascent Systems",
]

ROLES = ["excl_installation", "under_capacity", "capex_heavy", "late_programme", "warranty_conflict"]


def q(x: Decimal, step: str = "0.01") -> Decimal:
    return x.quantize(D(step), rounding=ROUND_HALF_UP)


def round_to(x: Decimal, step: int) -> Decimal:
    return (x / step).quantize(D("1"), rounding=ROUND_HALF_UP) * step


@dataclass(frozen=True)
class LiftGroup:
    code: str
    name: str
    qty: int
    min_load_kg: int
    min_speed_ms: Decimal
    stops: int
    firefighting: bool
    base_unit_price: Decimal
    base_install_per_lift: Decimal


LIFT_GROUPS = [
    LiftGroup("P", "Passenger lift", 8, 1350, D("4.0"), 37, False, D("250000"), D("48000")),
    LiftGroup("S", "Service / firefighting lift", 2, 1600, D("4.0"), 38, True, D("300000"), D("52000")),
    LiftGroup("K", "Podium shuttle lift", 2, 1000, D("1.75"), 6, False, D("150000"), D("36000")),
]


@dataclass
class TenderParams:
    tender_ref: str
    project: str
    buyer: str
    issue_date: dt.date
    submission_deadline: dt.date
    loa_date: dt.date
    budget_cap: Decimal = D("4500000.00")
    delivery_target_weeks: int = 20  # preferred
    installation_deadline_weeks: int = 36  # mandatory
    handover_deadline_weeks: int = 40  # mandatory
    min_warranty_months: int = 24  # mandatory, from handover
    maintenance_years: int = 5
    min_validity_days: int = 90
    vat_rate: Decimal = D("0.05")
    weights: dict[str, int] = field(
        default_factory=lambda: {
            "acquisition_cost": 35,
            "ownership_cost_5y": 25,
            "technical": 15,
            "programme": 10,
            "contract_risk": 10,
            "supplier_history": 5,
        }
    )


@dataclass
class Bidder:
    slot: str
    code: str
    name: str
    role: str
    quote_style: int
    workbook_style: int
    doc_formats: dict[str, str]
    quote_no: str
    quote_date: dt.date
    unit_price: dict[str, Decimal]
    install_price: dict[str, Decimal] | None
    rated_load_kg: dict[str, int]
    speed_ms: dict[str, Decimal]
    freight: Decimal
    testing: Decimal
    training_spares: Decimal
    discount: Decimal
    delivery_weeks: int
    install_weeks: int
    handover_weeks: int
    warranty_months_quote: int
    warranty_start_quote: str
    warranty_months_doc: int
    warranty_start_doc: str
    maint_annual: Decimal
    maint_escalation: Decimal
    maint_free_years: int
    maint_years_priced: int
    advance_pct: int
    advance_bond: bool
    retention_pct: int
    ld_rate_pct_per_week: Decimal
    ld_cap_pct: int
    liability_cap_pct: int
    validity_days: int
    firefighting_statement: bool
    vat_inclusive_quote: bool = False
    vat_inclusive_workbook: bool = False
    arithmetic_error_group: str | None = None
    duplicate_freight: bool = False
    scanned_technical: bool = False
    injection_text: str | None = None
    annexure_reference: bool = False
    history: dict[str, str] = field(default_factory=dict)

    # Derived amounts -------------------------------------------------------------------
    def supply_total(self) -> Decimal:
        return sum((self.unit_price[g.code] * g.qty for g in LIFT_GROUPS), D("0"))

    def install_total(self) -> Decimal | None:
        if self.install_price is None:
            return None
        return sum((self.install_price[g.code] * g.qty for g in LIFT_GROUPS), D("0"))

    def acquisition_ex_vat(self) -> Decimal | None:
        inst = self.install_total()
        if inst is None:
            return None
        return q(self.supply_total() + inst + self.freight + self.testing + self.training_spares - self.discount)

    def submitted_total_ex_vat(self) -> Decimal:
        inst = self.install_total() or D("0")
        return q(self.supply_total() + inst + self.freight + self.testing + self.training_spares - self.discount)

    def maintenance_schedule(self) -> list[Decimal | None]:
        out: list[Decimal | None] = []
        for year in range(1, 6):
            if year > self.maint_years_priced:
                out.append(None)
            elif year <= self.maint_free_years:
                out.append(D("0.00"))
            else:
                out.append(q(self.maint_annual * (1 + self.maint_escalation) ** (year - 1)))
        return out

    def maintenance_total(self) -> Decimal | None:
        sched = self.maintenance_schedule()
        if any(v is None for v in sched):
            return None
        return q(sum((v for v in sched if v is not None), D("0")))

    def install_complete_week(self) -> int:
        return self.delivery_weeks + self.install_weeks

    def handover_week(self) -> int:
        return self.install_complete_week() + self.handover_weeks


def _jitter(rng: random.Random, pct: float) -> Decimal:
    return D(str(round(1 + rng.uniform(-pct, pct), 4)))


def build_bidders(rng: random.Random, tender: TenderParams, pool: list[str] | None = None) -> list[Bidder]:
    names = rng.sample(pool or SUPPLIER_NAME_POOL, 5)
    roles = ROLES[:]
    rng.shuffle(roles)
    styles = [0, 1, 2, rng.randrange(3), rng.randrange(3)]
    rng.shuffle(styles)
    wstyles = [0, 1, 2, rng.randrange(3), rng.randrange(3)]
    rng.shuffle(wstyles)
    bidders = []
    for i, (name, role) in enumerate(zip(names, roles, strict=True)):
        code = "BID-" + "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
        bidders.append(_bidder_for_role(rng, tender, chr(65 + i), code, name, role, styles[i], wstyles[i]))
    return bidders


def _bidder_for_role(
    rng: random.Random,
    tender: TenderParams,
    slot: str,
    code: str,
    name: str,
    role: str,
    style: int,
    wstyle: int,
) -> Bidder:
    supply_mult = {
        "excl_installation": D("0.97"),
        "under_capacity": D("0.90"),
        "capex_heavy": D("1.17"),
        "late_programme": D("0.99"),
        "warranty_conflict": D("1.03"),
    }[role]
    inst_mult = {
        "excl_installation": D("1.03"),
        "under_capacity": D("0.96"),
        "capex_heavy": D("1.10"),
        "late_programme": D("1.00"),
        "warranty_conflict": D("1.02"),
    }[role]
    unit = {g.code: round_to(g.base_unit_price * supply_mult * _jitter(rng, 0.012), 500) for g in LIFT_GROUPS}
    inst = {g.code: round_to(g.base_install_per_lift * inst_mult * _jitter(rng, 0.015), 250) for g in LIFT_GROUPS}
    loads = {g.code: g.min_load_kg + rng.choice([0, 0, 50]) for g in LIFT_GROUPS}
    speeds = {g.code: g.min_speed_ms + rng.choice([D("0"), D("0"), D("0.5")]) for g in LIFT_GROUPS}
    formats = {k: rng.choice(["pdf", "docx"]) for k in ("technical", "warranty", "maintenance", "conditions")}
    b = Bidder(
        slot=slot,
        code=code,
        name=name,
        role=role,
        quote_style=style,
        workbook_style=wstyle,
        doc_formats=formats,
        quote_no=f"Q-{rng.randrange(1000, 9999)}-{tender.issue_date.year}",
        quote_date=tender.submission_deadline - dt.timedelta(days=rng.randrange(1, 6)),
        unit_price=unit,
        install_price=inst,
        rated_load_kg=loads,
        speed_ms=speeds,
        freight=round_to(D("85000") * _jitter(rng, 0.06), 500),
        testing=round_to(D("58000") * _jitter(rng, 0.06), 500),
        training_spares=round_to(D("40000") * _jitter(rng, 0.08), 500),
        discount=D("0"),
        delivery_weeks=rng.choice([16, 17, 18]),
        install_weeks=rng.choice([12, 13, 14]),
        handover_weeks=3,
        warranty_months_quote=24,
        warranty_start_quote="handover",
        warranty_months_doc=24,
        warranty_start_doc="handover",
        maint_annual=round_to(D("105000") * _jitter(rng, 0.08), 500),
        maint_escalation=D("0.03"),
        maint_free_years=rng.choice([1, 2]),
        maint_years_priced=5,
        advance_pct=rng.choice([10, 15, 20]),
        advance_bond=True,
        retention_pct=10,
        ld_rate_pct_per_week=D("0.5"),
        ld_cap_pct=rng.choice([10, 10, 7]),
        liability_cap_pct=100,
        validity_days=rng.choice([90, 120, 120]),
        firefighting_statement=True,
    )
    if role == "excl_installation":
        b.install_price = None
        b.delivery_weeks = 19
        b.install_weeks = 14
        b.maint_annual = round_to(D("132000") * _jitter(rng, 0.02), 500)
        b.maint_escalation = D("0.05")
        b.maint_free_years = 0
        b.annexure_reference = True
        b.revised_install = {  # type: ignore[attr-defined]
            g.code: round_to(g.base_install_per_lift * D("1.03") * _jitter(rng, 0.01), 250) for g in LIFT_GROUPS
        }
    elif role == "under_capacity":
        b.rated_load_kg = dict(b.rated_load_kg, P=1275)
        b.maint_annual = round_to(D("95000") * _jitter(rng, 0.03), 500)
        b.maint_free_years = 1
    elif role == "capex_heavy":
        b.maint_annual = round_to(D("60000") * _jitter(rng, 0.03), 500)
        b.maint_free_years = 2
        b.delivery_weeks = 17
        b.install_weeks = 13
        b.speed_ms = {g.code: g.min_speed_ms + D("0.5") if g.code != "K" else g.min_speed_ms for g in LIFT_GROUPS}
    elif role == "late_programme":
        b.delivery_weeks = 26
        b.install_weeks = 14
        b.maint_annual = round_to(D("110000") * _jitter(rng, 0.03), 500)
        b.maint_free_years = 2
    elif role == "warranty_conflict":
        b.warranty_months_doc = 12
        b.warranty_start_doc = "delivery"
        b.discount = round_to(D("45000") * _jitter(rng, 0.05), 500)
        b.advance_pct = 30
        b.advance_bond = False
        b.maint_annual = round_to(D("100000") * _jitter(rng, 0.03), 500)
    return b


def make_tender(seed: int) -> TenderParams:
    rng = random.Random(seed * 7919 + 13)
    issue = dt.date(2027, 1, 11) + dt.timedelta(days=rng.randrange(0, 5))
    return TenderParams(
        tender_ref=f"SYN-ELV-{seed:04d}",
        project="Halcyon Heights Residences (fictional), G+35 residential tower, Dubai",
        buyer="Ardent Gulf Contracting LLC (fictional)",
        issue_date=issue,
        submission_deadline=issue + dt.timedelta(days=28),
        loa_date=dt.date(2027, 3, 1),
    )
