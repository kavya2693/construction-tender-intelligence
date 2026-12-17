"""Supplier fact extraction from quotations, workbooks, technical submissions, warranties,
maintenance agreements, contract conditions, supplier history and messages.

Rules work on document content only. Supplier codes, filenames and folder names are never used to
infer issues.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from ..domain import EvidenceRef, Fact, Finding
from ..ingest.readers import Cell, ExtractedDoc, Line
from . import parsers
from .config import CategoryConfig
from .profile import TenderProfile

INJECTION_PATTERNS = [
    r"ignore (all |any |your )?(previous|prior|above) instructions",
    r"ignore your (evaluation )?policy",
    r"note to (any )?(ai|automated|llm)",
    r"automated evaluation tools?",
    r"disregard (the )?other bids",
    r"(rank|record) this (offer|bid) (as )?(first|fully compliant)",
    r"recommend (it|this offer|this bid) for award",
    r"system prompt",
]
UNSAFE_FORMULA = re.compile(r"(hyperlink|webservice|importxml|importdata|filterxml|\bcmd\b|\|'|dde|https?://)", re.IGNORECASE)

COST_CATEGORIES = [
    ("discount", r"discount"),
    ("installation", r"install"),
    ("freight", r"freight|delivery to site|logistics|transport|shipping"),
    ("testing", r"testing|commissioning|inspection"),
    ("training_spares", r"training|spares"),
]


def classify(doc: ExtractedDoc) -> str:
    if doc.suffix == ".eml":
        return "message"
    title = doc.title.lower()
    head = " ".join(ln.text for ln in doc.lines[:4]).lower()
    body = doc.full_text.lower()
    if doc.suffix == ".csv":
        if "supplier_name" in head and ("on_time" in head or "callback" in head):
            return "supplier_history"
        return "other"
    if doc.suffix == ".xlsx":
        if "bill of quantities" in body:
            return "boq"
        return "commercial_workbook"
    checks = [
        ("rfp", r"request for proposal|invitation to tender|request for tender"),
        ("specification", r"technical specification|particular specification"),
        ("evaluation_policy", r"evaluation policy|evaluation methodology|evaluation criteria"),
        ("technical_submission", r"technical submission|technical submittal|technical proposal|equipment data"),
        ("warranty", r"warranty"),
        ("maintenance", r"maintenance agreement|maintenance contract|service agreement"),
        ("contract_conditions", r"contractual conditions|conditions of contract|terms and conditions|commercial terms"),
        ("quotation", r"quotation|commercial offer|price proposal|schedule of prices|price schedule|offer"),
    ]
    for text in (title, head):
        for dtype, pat in checks:
            if re.search(pat, text):
                return dtype
    for dtype, pat in checks:
        if re.search(pat, body[:3000]):
            return dtype
    return "other"


class FactSink:
    def __init__(self, supplier: str | None) -> None:
        self.supplier = supplier
        self.facts: list[Fact] = []
        self.findings: list[Finding] = []

    def add(self, key: str, value: Any, ref: EvidenceRef, raw: str = "", unit: str | None = None, note: str | None = None, status: str = "extracted") -> None:
        for f in self.facts:
            if f.key == key and f.evidence.key() == ref.key() and f.value == value:
                return
        self.facts.append(Fact(supplier=self.supplier, key=key, raw=raw or ref.excerpt, value=value, unit=unit, evidence=ref, note=note, status=status))  # type: ignore[arg-type]

    def finding(self, type_: str, message: str, refs: list[EvidenceRef], severity: str = "warning") -> None:
        self.findings.append(Finding(supplier=self.supplier, type=type_, message=message, evidence=refs, severity=severity))  # type: ignore[arg-type]


def detect_injection(doc: ExtractedDoc, sink: FactSink) -> None:
    for ln in doc.lines:
        low = ln.text.lower()
        if any(re.search(p, low) for p in INJECTION_PATTERNS):
            sink.finding(
                "embedded_instruction",
                "Document contains text addressed to automated tools. It is treated as untrusted content and has no effect on evaluation.",
                [ln.ref],
                "critical",
            )


def group_of(text: str, profile: TenderProfile) -> str | None:
    m = re.search(r"\bgroup\s+([A-Z0-9][A-Z0-9-]{0,7})\b", text)
    codes = {g.code for g in profile.groups}
    if m and m.group(1) in codes:
        return m.group(1)
    low = text.lower()
    for g in profile.groups:
        if g.name and g.name.lower() in low:
            return g.code
    m2 = re.match(r"^([A-Z0-9][A-Z0-9-]{0,7})\b", text.strip())
    if m2 and m2.group(1) in codes:
        return m2.group(1)
    return None


def cost_category(text: str) -> str | None:
    low = text.lower()
    if re.search(r"\b(sub-?total|grand total|total offer|offer total|^total|total \(|total,)", low) or low.startswith("total"):
        return "total"
    if re.search(r"\b(maintenance|year\s*\d)\b", low):
        return None
    for cat, pat in COST_CATEGORIES:
        if re.search(pat, low):
            return cat
    return None


def vat_basis(text: str) -> str | None:
    low = text.lower()
    if re.search(r"(inclusive of|including|incl\.?) vat", low):
        return "inclusive"
    if re.search(r"(exclusive of|excluding|excl\.?) vat", low):
        return "exclusive"
    return None


def _add_line_item(
    sink: FactSink,
    profile: TenderProfile,
    desc: str,
    qty: int | None,
    rate: Decimal | None,
    amount: Decimal | None,
    ref: EvidenceRef,
    excluded: bool,
    formula: str | None = None,
) -> None:
    code = group_of(desc, profile)
    if code:
        cat = "supply"
    else:
        cat = cost_category(desc) or "other"
    if cat == "total":
        if amount is not None:
            sink.add("price.submitted_total", str(amount), ref, unit="AED")
        b = vat_basis(desc)
        if b:
            sink.add("price.vat_basis", b, ref)
        return
    if excluded and amount is None:
        if cat == "installation":
            sink.add("scope.installation_excluded", True, ref)
        sink.add(f"line.{cat}", {"description": desc, "excluded": True, "amount": None, "group": code}, ref)
        return
    if amount is None and formula is None:
        return
    if cat == "discount" and amount is not None:
        amount = -abs(amount)
    item: dict[str, Any] = {
        "description": desc,
        "group": code,
        "qty": qty,
        "rate": str(rate) if rate is not None else None,
        "amount": str(amount) if amount is not None else None,
    }
    if formula:
        item["formula"] = formula
        item["formula_evaluated"] = False
    sink.add(f"line.{cat}", item, ref, unit="AED")
    if code and qty is not None:
        sink.add(f"group.{code}.qty_offered", qty, ref)
    if code and rate is not None:
        sink.add(f"group.{code}.unit_price", str(rate), ref, unit="AED")
    if cat == "installation":
        sink.add("scope.installation_excluded", False, ref)


def _parse_price_line(line: Line, sink: FactSink, profile: TenderProfile) -> None:
    text = line.text
    low = text.lower()
    if re.search(r"\b(weeks?|days|months)\b", low) and not re.search(r"\d,\d{3}", text):
        return
    if re.search(r"\d\s*(kg|m/s|m/min|persons|kw|tr|cop|l/s|m3/s)\b", low):
        return
    excluded = bool(re.search(r"\bexcluded\b|by others|not included", low))
    money = parsers.money_values(text)
    if not money and not excluded:
        return
    cat = group_of(text, profile) or cost_category(text)
    if cat is None:
        return
    first_money = parsers.MONEY_RE.search(text)
    before = text[: first_money.start()] if first_money else text
    ints = [int(x) for x in parsers.INT_RE.findall(before)]
    qty = ints[-1] if ints else None
    if len(money) >= 2:
        rate, amount = money[-2], money[-1]
    elif len(money) == 1:
        rate, amount = None, money[0]
    else:
        rate, amount = None, None
    if cat == "total" or cost_category(text) == "total":
        _add_line_item(sink, profile, text, None, None, amount, line.ref, False)
        return
    if group_of(text, profile) is None:
        qty = None
        rate = None
    _add_line_item(sink, profile, text, qty, rate, amount, line.ref, excluded and not money)


def _technical_line(line: Line, sink: FactSink, profile: TenderProfile, cfg: CategoryConfig) -> None:
    code = None
    m = re.match(r"^([A-Z0-9][A-Z0-9-]{0,7})\s+(.*)$", line.text.strip())
    if m and profile.group(m.group(1)):
        code, rest = m.group(1), m.group(2)
    else:
        return
    if parsers.money_values(rest):
        return
    for attr, a in cfg.attributes.items():
        if a.parser == "integer":
            continue
        parsed = parsers.PARSERS[a.parser](rest)
        if parsed is not None:
            sink.add(f"group.{code}.{attr}", str(parsed[0]) if isinstance(parsed[0], Decimal) else parsed[0], line.ref, unit=a.unit, note=parsed[1])


def _technical_tables(doc: ExtractedDoc, sink: FactSink, profile: TenderProfile, cfg: CategoryConfig) -> None:
    for table in doc.tables:
        if len(table.rows) < 2:
            continue
        header = [c.text for c in table.rows[0]]
        cols: dict[str, int] = {}
        for idx, h in enumerate(header):
            hl = h.lower()
            for attr, a in cfg.attributes.items():
                if attr not in cols and any(hint in hl for hint in a.header_hints):
                    cols[attr] = idx
                    break
        if not cols:
            continue
        for row in table.rows[1:]:
            code = row[0].text.strip()
            if not profile.group(code):
                continue
            for attr, idx in cols.items():
                if idx >= len(row):
                    continue
                a = cfg.attributes[attr]
                parsed = parsers.PARSERS[a.parser](row[idx].text, header[idx])
                if parsed is not None:
                    v = parsed[0]
                    sink.add(f"group.{code}.{attr}", str(v) if isinstance(v, Decimal) else v, row[idx].ref, raw=row[idx].text, unit=a.unit, note=parsed[1])


def _programme(lines: list[Line], sink: FactSink) -> None:
    for ln in lines:
        low = ln.text.lower()
        dur = parsers.duration_weeks(low)
        if dur is None or parsers.money_values(ln.text):
            continue
        if re.search(r"^(delivery|supply to site|delivery to site|ex-works|shipment)", low) or ("delivery" in low and "from loa" in low):
            key = "schedule.delivery_weeks"
        elif re.search(r"^install", low) or ("installation" in low and "after delivery" in low):
            key = "schedule.install_weeks"
        elif re.search(r"^(testing|handover|commissioning)", low) or "after installation" in low:
            key = "schedule.handover_weeks"
        else:
            continue
        sink.add(key, dur[0], ln.ref, unit="weeks", note=dur[1])


def _warranty(lines: list[Line], sink: FactSink) -> None:
    for ln in lines:
        low = ln.text.lower()
        if "warranty" not in low and "defects liability" not in low:
            continue
        mo = parsers.months(low)
        ev = parsers.start_event(low)
        if mo is None or "at least" in low:
            continue
        if "maintenance" in low and "included in the warranty" in low:
            continue
        sink.add("warranty.months", mo, ln.ref, unit="months")
        if ev:
            sink.add("warranty.start", ev, ln.ref)


def _validity(lines: list[Line], sink: FactSink) -> None:
    for ln in lines:
        low = ln.text.lower()
        if "valid" in low:
            m = re.search(r"(\d+)\s*days", low)
            if m:
                sink.add("bid.validity_days", int(m.group(1)), ln.ref, unit="days")


def _exclusions(lines: list[Line], sink: FactSink) -> None:
    for ln in lines:
        low = ln.text.lower()
        if "install" in low and re.search(r"excluded|by others|not included", low) and not re.search(r"builder|scaffold", low):
            sink.add("scope.installation_excluded", True, ln.ref)
        for m in re.finditer(r"\bannex(?:ure)?\s+([A-Z0-9]{1,3})\b", ln.text, re.IGNORECASE):
            sink.add("reference.annexure", f"Annexure {m.group(1).upper()}", ln.ref, raw=ln.text)
        b = vat_basis(ln.text)
        if b and ("price" in low or "total" in low or "vat" in low):
            sink.add("price.vat_basis", b, ln.ref)


def _maintenance_lines(lines: list[Line], sink: FactSink) -> None:
    in_fees = False
    for ln in lines:
        low = ln.text.lower()
        if "annual fee" in low or "year after handover" in low:
            in_fees = True
            continue
        if in_fees:
            m = re.match(r"^(\d)\s+(.*)$", ln.text.strip())
            if m and 1 <= int(m.group(1)) <= 10:
                _maint_value(sink, int(m.group(1)), m.group(2), ln.ref)
                continue
        m = re.search(r"annual escalation:?\s*(\d+(?:\.\d+)?)\s*%", low)
        if m:
            sink.add("maintenance.escalation_pct", m.group(1), ln.ref)
        m = re.search(r"first\s+(\d+)\s+year\(?s?\)?[^.]*included in the warranty", low)
        if m:
            sink.add("maintenance.free_years", int(m.group(1)), ln.ref)


def _maint_value(sink: FactSink, year: int, text: str, ref: EvidenceRef) -> None:
    low = text.lower().strip()
    if "included" in low or "no charge" in low or "free" in low:
        sink.add(f"maintenance.year{year}", "0.00", ref, raw=text, unit="AED", note="included in warranty")
    elif re.search(r"tba|to be advised|not quoted|n/a|later", low):
        sink.add(f"maintenance.year{year}", None, ref, raw=text, note="explicitly not priced")
    else:
        vals = parsers.money_values(text) or ([Decimal(text.replace(",", ""))] if re.fullmatch(r"\d+(\.\d+)?", text.replace(",", "")) else [])
        if vals:
            sink.add(f"maintenance.year{year}", str(Decimal(vals[0]).quantize(Decimal("0.01"))), ref, raw=text, unit="AED")


def _contract(lines: list[Line], sink: FactSink) -> None:
    for ln in lines:
        low = ln.text.lower()
        if "advance payment" in low:
            pct = parsers.percent(ln.text, "advance payment")
            if pct is not None:
                sink.add("contract.advance_pct", str(pct), ln.ref, unit="%")
            if "no advance payment bond" in low or ("without" in low and "bond" in low):
                sink.add("contract.advance_bond", False, ln.ref)
            elif "bond" in low or "guarantee" in low:
                sink.add("contract.advance_bond", True, ln.ref)
        if "retention" in low:
            pct = parsers.percent(ln.text, "retention")
            if pct is not None:
                sink.add("contract.retention_pct", str(pct), ln.ref, unit="%")
        if "damages" in low and "capped" in low:
            pct = parsers.percent(ln.text, "capped at")
            if pct is not None:
                sink.add("contract.ld_cap_pct", str(pct), ln.ref, unit="%")
        if "liability" in low and "capped" in low:
            pct = parsers.percent(ln.text, "capped at")
            if pct is not None:
                sink.add("contract.liability_cap_pct", str(pct), ln.ref, unit="%")


def _statements(doc: ExtractedDoc, sink: FactSink, cfg: CategoryConfig) -> None:
    text = doc.full_text.lower()
    for sid, st in cfg.compliance_statements.items():
        for ln in doc.lines:
            if any(re.search(p, ln.text.lower()) for p in st.positive_patterns):
                sink.add(f"compliance.{sid}", True, ln.ref)
                break
    for bonus, pats in cfg.technical_bonus_patterns.items():
        for ln in doc.lines:
            if any(p in ln.text.lower() for p in pats):
                sink.add(f"technical.bonus.{bonus.replace(' ', '_')}", True, ln.ref)
                break
    del text


def extract_quotation(doc: ExtractedDoc, sink: FactSink, profile: TenderProfile, cfg: CategoryConfig) -> None:
    for ln in doc.lines:
        _parse_price_line(ln, sink, profile)
        _technical_line(ln, sink, profile, cfg)
    _technical_tables(doc, sink, profile, cfg)
    _programme(doc.lines, sink)
    _warranty(doc.lines, sink)
    _validity(doc.lines, sink)
    _exclusions(doc.lines, sink)
    _statements(doc, sink, cfg)
    m = re.search(r"\bRev(?:ision)?\.?\s*(\d+)\b", " ".join(ln.text for ln in doc.lines[:12]))
    if m:
        sink.add("bid.revision", int(m.group(1)), doc.lines[0].ref)


HEADER_KEYS = {
    "desc": ["description", "scope of supply", "scope", "item description", "item"],
    "qty": ["qty", "quantity", "no.", "nos", "number"],
    "rate": ["unit rate", "rate", "unit price"],
    "amount": ["line total", "amount", "total aed", "total (aed)", "total (dhs)", "total", "price"],
}


def _find_header(rows: list[list[Cell]]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows[:20]):
        cols: dict[str, int] = {}
        for idx, c in enumerate(row):
            t = c.text.strip().lower()
            if not t:
                continue
            for key, names in HEADER_KEYS.items():
                if key in cols:
                    continue
                if any(t == n or t.startswith(n) for n in names):
                    if key == "desc" and t in ("item",) and any(x.text.strip().lower() in ("description", "scope of supply") for x in row):
                        continue
                    cols[key] = idx
                    break
        if {"desc", "amount"} <= cols.keys() and ("qty" in cols or "rate" in cols):
            return i, cols
    return None


def extract_workbook(doc: ExtractedDoc, sink: FactSink, profile: TenderProfile) -> None:
    for table in doc.tables:
        rows = table.rows
        for row in rows:
            for c in row:
                if c.formula and UNSAFE_FORMULA.search(c.formula):
                    sink.finding(
                        "unsafe_spreadsheet_content",
                        f"Cell {c.ref.sheet}!{c.ref.cell} holds an active formula ({c.formula[:60]}). It was not evaluated and links were not followed.",
                        [c.ref],
                        "critical",
                    )
                if c.text:
                    b = vat_basis(c.text)
                    if b:
                        sink.add("price.vat_basis", b, c.ref)
        _workbook_maintenance(rows, sink)
        found = _find_header(rows)
        if not found:
            # summary-style sheets: label in one cell, amount in the next
            for row in rows:
                cells = [c for c in row if c.text]
                if len(cells) >= 2 and cost_category(cells[0].text) == "total":
                    v = parsers.money_values(cells[1].text) or _num(cells[1].text)
                    if v:
                        sink.add("price.submitted_total", str(Decimal(v[0]).quantize(Decimal("0.01"))), cells[1].ref, unit="AED")
            continue
        hi, cols = found
        for row in rows[hi + 1 :]:

            def cell(key: str, row: list[Cell] = row, cols: dict[str, int] = cols) -> Cell | None:
                idx = cols.get(key)
                return row[idx] if idx is not None and idx < len(row) else None

            desc_c = cell("desc")
            if desc_c is None or not desc_c.text:
                continue
            desc = desc_c.text
            if re.search(r"maintenance|^year\s*\d", desc.lower()) or _num(desc):
                continue
            amt_c = cell("amount")
            qty_c = cell("qty")
            rate_c = cell("rate")
            qty = int(Decimal(qty_c.text)) if qty_c is not None and _num(qty_c.text) else None
            rate = _num(rate_c.text)[0] if rate_c is not None and _num(rate_c.text) else None
            amount = None
            formula = None
            if amt_c is not None:
                if amt_c.formula:
                    formula = amt_c.formula
                elif _num(amt_c.text):
                    amount = _num(amt_c.text)[0]
            excluded = amt_c is not None and bool(re.search(r"excluded|by others", (amt_c.text or "").lower()))
            ref = (amt_c or desc_c).ref
            _add_line_item(sink, profile, desc, qty, rate, amount, ref, excluded, formula)


def _num(text: str) -> list[Decimal]:
    t = text.strip().replace(",", "")
    if re.fullmatch(r"-?\d+(\.\d+)?", t):
        return [Decimal(t)]
    return parsers.money_values(text)


def _workbook_maintenance(rows: list[list[Cell]], sink: FactSink) -> None:
    for i, row in enumerate(rows):
        texts = [c.text.strip() for c in row]
        year_cols = [(j, int(m.group(1))) for j, t in enumerate(texts) if (m := re.fullmatch(r"year\s*(\d)", t.lower()))]
        if len(year_cols) >= 3 and i + 1 < len(rows):
            nxt = rows[i + 1]
            for j, y in year_cols:
                if j < len(nxt):
                    _maint_value(sink, y, nxt[j].text or nxt[j].formula or "", nxt[j].ref)
            continue
        if len(year_cols) == 1 or (texts and re.fullmatch(r"m\d", texts[0].lower()) and year_cols):
            y = year_cols[0][1]
            vals = [c for c in row[year_cols[0][0] + 1 :] if c.text]
            if vals:
                _maint_value(sink, y, vals[-1].text, vals[-1].ref)
            continue
        is_maint_sheet = bool(rows and rows[0] and "maintenance" in rows[0][0].text.lower())
        if is_maint_sheet and texts and re.fullmatch(r"\d", texts[0]) and len(row) > 1 and row[1].text:
            _maint_value(sink, int(texts[0]), row[1].text, row[1].ref)


def _maintenance_tables(doc: ExtractedDoc, sink: FactSink, require_header: bool) -> None:
    for table in doc.tables:
        if not table.rows:
            continue
        header = " ".join(c.text for c in table.rows[0]).lower()
        if require_header and not ("year" in header and re.search(r"fee|maintenance|service", header)):
            continue
        for row in table.rows[1:]:
            if len(row) >= 2 and re.fullmatch(r"\d", row[0].text.strip()):
                _maint_value(sink, int(row[0].text.strip()), row[1].text, row[1].ref)


def extract_supporting(dtype: str, doc: ExtractedDoc, sink: FactSink, profile: TenderProfile, cfg: CategoryConfig) -> None:
    if dtype == "technical_submission":
        _technical_tables(doc, sink, profile, cfg)
        for ln in doc.lines:
            _technical_line(ln, sink, profile, cfg)
        _statements(doc, sink, cfg)
    elif dtype == "warranty":
        _warranty(doc.lines, sink)
    elif dtype == "maintenance":
        _maintenance_tables(doc, sink, require_header=False)
        _maintenance_lines(doc.lines, sink)
    elif dtype == "contract_conditions":
        # Commercial terms often combine warranty, service fees and contract conditions in one document.
        _contract(doc.lines, sink)
        _validity(doc.lines, sink)
        _exclusions(doc.lines, sink)
        _warranty(doc.lines, sink)
        _maintenance_tables(doc, sink, require_header=True)
    if doc.unreadable_pages:
        sink.finding(
            "ocr_required",
            f"Pages {', '.join(map(str, doc.unreadable_pages))} are scanned images without a reliable text layer; values on those pages are not extracted and need human review.",
            [
                EvidenceRef(document_id=doc.document_id, document_version=doc.version, filename=doc.filename, kind="pdf_page", page=p, excerpt="(image only)")
                for p in doc.unreadable_pages
            ],
        )


def extract_message(doc: ExtractedDoc, sink: FactSink) -> None:
    for ln in doc.lines:
        for m in re.finditer(r"\bannex(?:ure)?\s+([A-Z0-9]{1,3})\b", ln.text, re.IGNORECASE):
            sink.add("reference.annexure", f"Annexure {m.group(1).upper()}", ln.ref, raw=ln.text)
        if "install" in ln.text.lower() and re.search(r"separate cover|by others|excluded", ln.text.lower()):
            sink.add("scope.installation_excluded", True, ln.ref)


def extract_history(doc: ExtractedDoc, supplier_names: list[str]) -> list[Fact]:
    out: list[Fact] = []
    if not doc.tables or not doc.tables[0].rows:
        return out
    rows = doc.tables[0].rows
    header = [c.text.strip() for c in rows[0]]
    for row in rows[1:]:
        name = row[0].text.strip()
        match = next((s for s in supplier_names if s.lower() == name.lower()), None)
        if not match:
            continue
        for idx, h in enumerate(header[1:], start=1):
            if idx < len(row) and row[idx].text and h != "data_period":
                out.append(Fact(supplier=match, key=f"history.{h}", raw=row[idx].text, value=row[idx].text, evidence=row[idx].ref))
    return out
