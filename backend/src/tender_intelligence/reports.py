"""Executive PDF and comparison XLSX built from one evaluation. Every figure comes from the
evaluation object; nothing is recomputed here."""

from __future__ import annotations

import io
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape as esc

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .evaluation.engine import Evaluation

LABEL = "SYNTHETIC DATA - decision support only; a human reviewer makes every award decision."


def safe_cell(v: Any) -> Any:
    """Neutralise spreadsheet formula injection in exported text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return "'" + v
    return v


def _m(v: Decimal | None) -> str:
    return f"{v:,.2f}" if v is not None else "unknown"


def _acq(s: Any) -> str:
    c = s.costs
    if c.acquisition_state == "known":
        return _m(c.acquisition)
    if c.acquisition_state == "range":
        return f"{_m(c.acquisition_low)} - {_m(c.acquisition_high)} (modelled)"
    return "unknown"


def _own(s: Any) -> str:
    c = s.costs
    if c.ownership_state == "known":
        return _m(c.ownership)
    if c.ownership_state == "range":
        return f"{_m(c.ownership_low)} - {_m(c.ownership_high)} (modelled)"
    return "unknown"


def _score(s: Any) -> str:
    if s.weighted_low is None:
        return "not scored"
    return str(s.weighted_low) if s.weighted_low == s.weighted_high else f"{s.weighted_low} - {s.weighted_high}"


def executive_pdf(ev: Evaluation, meta: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=f"Tender evaluation {ev.tender_ref}",
        invariant=1,
    )
    st = getSampleStyleSheet()
    small = st["BodyText"].clone("small", fontSize=8, leading=10)
    flow: list[Any] = [
        Paragraph(esc(f"Tender evaluation summary - {ev.tender_ref or ''}"), st["Title"]),
        Paragraph(LABEL, small),
        Paragraph(
            esc(
                f"Tender version {meta.get('version')} | mode {meta.get('mode')} | generated from run {meta.get('run_id') or 'current evaluation'} | recommendation hash {str(meta.get('hash') or '')[:16]}"
            ),
            small,
        ),
        Spacer(1, 6),
        Paragraph("Recommendation", st["Heading2"]),
        Paragraph(esc(ev.recommendation.get("narrative", "")), st["BodyText"]),
        Paragraph(esc(f"Strongest five-year value among eligible bids: {ev.best_five_year_value or 'none'}"), st["BodyText"]),
        Spacer(1, 6),
        Paragraph("Comparison (AED, excluding VAT)", st["Heading2"]),
    ]
    rows = [["Bidder", "Eligibility", "Rank", "Acquisition", "5-year ownership", "Score", "Blocking items"]]
    for s in sorted(ev.suppliers, key=lambda x: (x.rank or 99, x.supplier)):
        rows.append(
            [
                Paragraph(esc(s.supplier), small),
                s.eligibility,
                str(s.rank or "-"),
                Paragraph(esc(_acq(s)), small),
                Paragraph(esc(_own(s)), small),
                _score(s),
                Paragraph("<br/>".join(esc(b[:110]) for b in s.blocking[:4]) or "-", small),
            ]
        )
    t = Table(rows, colWidths=[42 * mm, 22 * mm, 12 * mm, 38 * mm, 38 * mm, 22 * mm, 95 * mm], repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecef")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
            ]
        )
    )
    flow += [t, Spacer(1, 6), Paragraph("Parameters and assumptions", st["Heading2"])]
    p = ev.parameters
    flow.append(
        Paragraph(
            esc(
                f"Budget cap AED {p.get('budget_cap')} on {p.get('budget_basis')}; installation complete by week {p.get('installation_deadline_weeks')} ({p.get('installation_status')}); handover by week {p.get('handover_deadline_weeks')} ({p.get('handover_status')}); delivery target week {p.get('delivery_target_weeks')} ({p.get('delivery_status')}). Weights: {p.get('weights')} ({p.get('weights_source')})."
            ),
            small,
        )
    )
    for a in ev.assumptions:
        flow.append(Paragraph(esc("- " + a), small))
    flow += [PageBreak(), Paragraph("Mandatory requirements", st["Heading2"])]
    req_ids = [r.id for r in ev.suppliers[0].requirements] if ev.suppliers else []
    rows = [["Requirement"] + [s.supplier[:22] for s in ev.suppliers]]
    for rid in req_ids:
        row = [rid]
        for s in ev.suppliers:
            r = next((x for x in s.requirements if x.id == rid), None)
            row.append(r.state if r else "-")
        rows.append(row)
    t2 = Table(rows, repeatRows=1)
    style = [("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 7.5), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecef"))]
    shade = {"fail": "#f6d5d5", "unknown": "#f8ecc8", "conflicting": "#f3dcc4", "pass": "#dcefdc"}
    for i, row in enumerate(rows[1:], start=1):
        for j, v in enumerate(row[1:], start=1):
            if v in shade:
                style.append(("BACKGROUND", (j, i), (j, i), colors.HexColor(shade[v])))
    t2.setStyle(TableStyle(style))
    flow.append(t2)
    flow += [Spacer(1, 6), Paragraph("Evidence findings", st["Heading2"])]
    for f in ev.findings[:30]:
        cites = "; ".join(e.label() for e in f.evidence[:2])
        flow.append(Paragraph(esc(f"[{f.severity}] {f.supplier or 'tender'} - {f.type}: {f.message[:220]} ({cites})"), small))
    doc.build(flow)
    return buf.getvalue()


def comparison_xlsx(ev: Evaluation, meta: dict[str, Any]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    bold = Font(bold=True)
    ws.append([safe_cell(f"Tender evaluation {ev.tender_ref or ''}")])
    ws.append([LABEL])
    ws.append([f"Tender version {meta.get('version')}", f"mode {meta.get('mode')}", f"hash {str(meta.get('hash') or '')[:16]}"])
    ws.append([])
    hdr = [
        "Bidder",
        "Eligibility",
        "Rank",
        "Acquisition state",
        "Acquisition AED",
        "Acquisition low",
        "Acquisition high",
        "VAT AED",
        "Maintenance 5y AED",
        "Ownership 5y AED",
        "Score low",
        "Score high",
    ]
    ws.append(hdr)
    for c in ws[5]:
        c.font = bold
        c.fill = PatternFill("solid", fgColor="E8ECEF")
    for s in ev.suppliers:
        c = s.costs
        ws.append(
            [
                safe_cell(s.supplier),
                s.eligibility,
                s.rank,
                c.acquisition_state,
                float(c.acquisition) if c.acquisition is not None else None,
                float(c.acquisition_low) if c.acquisition_low is not None else None,
                float(c.acquisition_high) if c.acquisition_high is not None else None,
                float(c.vat_amount) if c.vat_amount is not None else None,
                float(c.maintenance_total) if c.maintenance_total is not None else None,
                float(c.ownership) if c.ownership is not None else None,
                float(s.weighted_low) if s.weighted_low is not None else None,
                float(s.weighted_high) if s.weighted_high is not None else None,
            ]
        )
    for col in "EFGHIJ":
        for cell in ws[col][5:]:
            cell.number_format = "#,##0.00"
    ws.column_dimensions["A"].width = 32
    ws.append([])
    ws.append(["Recommendation", safe_cell(ev.recommendation.get("narrative", ""))])
    ws.append(["Best five-year value (eligible)", ev.best_five_year_value or "none"])

    rq = wb.create_sheet("Requirements")
    rq.append(["Bidder", "Requirement", "Label", "Kind", "State", "Detail", "Evidence"])
    for c in rq[1]:
        c.font = bold
    for s in ev.suppliers:
        for r in s.requirements:
            rq.append(
                [safe_cell(s.supplier), r.id, safe_cell(r.label), r.kind, r.state, safe_cell(r.detail), safe_cell("; ".join(e.label() for e in r.evidence[:3]))]
            )
    rq.column_dimensions["C"].width = 50
    rq.column_dimensions["F"].width = 70

    cs = wb.create_sheet("Costs")
    cs.append(["Bidder", "Item", "State", "Amount AED", "Low", "High", "Note", "Evidence"])
    for c in cs[1]:
        c.font = bold
    for s in ev.suppliers:
        for i in s.costs.items:
            cs.append(
                [
                    safe_cell(s.supplier),
                    i.label,
                    i.state,
                    float(i.amount) if i.amount is not None else None,
                    float(i.low) if i.low is not None else None,
                    float(i.high) if i.high is not None else None,
                    safe_cell(i.note or ""),
                    safe_cell("; ".join(e.label() for e in i.evidence[:2])),
                ]
            )
        for y in s.costs.maintenance_years:
            cs.append(
                [
                    safe_cell(s.supplier),
                    f"Maintenance year {y['year']}",
                    y["state"],
                    float(y["amount"]) if y.get("amount") is not None else None,
                    None,
                    None,
                    y.get("note") or "",
                    "",
                ]
            )
    for col in "DEF":
        for cell in cs[col][1:]:
            cell.number_format = "#,##0.00"

    sc = wb.create_sheet("Scores")
    sc.append(["Bidder", "Criterion", "Weight", "Low", "High", "Basis"])
    for c in sc[1]:
        c.font = bold
    for s in ev.suppliers:
        for x in s.scores:
            sc.append([safe_cell(s.supplier), x.criterion, x.weight, float(x.low), float(x.high), safe_cell(x.basis)])
    fd = wb.create_sheet("Findings")
    fd.append(["Bidder", "Type", "Severity", "Message", "Evidence"])
    for f in ev.findings:
        fd.append([safe_cell(f.supplier or "tender"), f.type, f.severity, safe_cell(f.message), safe_cell("; ".join(e.label() for e in f.evidence[:3]))])
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                cell.alignment = Alignment(wrap_text=False, vertical="top")
    out = io.BytesIO()
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.value = safe_cell(cell.value)
    wb.save(out)
    return out.getvalue()
