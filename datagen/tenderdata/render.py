"""Deterministic writers for PDF, DOCX and XLSX files.

Office files are ZIP containers whose entries carry wall-clock timestamps, so every
writer rewrites the archive with a fixed timestamp. reportlab's ``invariant`` flag
removes creation dates and random document IDs from PDFs.
"""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image as RLImage,
)
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

FIXED_TIME = dt.datetime(2027, 1, 4, 9, 0, 0)
ZIP_TIME = (2027, 1, 4, 9, 0, 0)
SYNTHETIC_FOOTER = "SYNTHETIC DOCUMENT - fictional scenario generated for software evaluation. Not a real offer."


def normalise_zip(path: Path) -> None:
    src = path.read_bytes()
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(src)) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in sorted(zin.infolist(), key=lambda i: i.filename):
            data = zin.read(info.filename)
            if info.filename == "docProps/core.xml":
                data = _strip_core_dates(data)
            zi = zipfile.ZipInfo(info.filename, date_time=ZIP_TIME)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zout.writestr(zi, data)
    path.write_bytes(out.getvalue())


def _strip_core_dates(xml: bytes) -> bytes:
    import re

    text = xml.decode("utf-8")
    text = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z", "2027-01-04T09:00:00Z", text)
    return text.encode("utf-8")


# PDF -----------------------------------------------------------------------------------


@dataclass
class PdfBlock:
    kind: str  # heading | para | table | kv | spacer | pagebreak | scan
    content: Any = None
    widths: list[float] | None = None
    style: str = "grid"


@dataclass
class PdfSpec:
    title: str
    blocks: list[PdfBlock] = field(default_factory=list)
    landscape: bool = False
    font: str = "Helvetica"
    header_note: str = ""

    def h(self, text: str) -> PdfSpec:
        self.blocks.append(PdfBlock("heading", text))
        return self

    def p(self, text: str) -> PdfSpec:
        self.blocks.append(PdfBlock("para", text))
        return self

    def table(self, rows: list[list[str]], widths: list[float] | None = None, style: str = "grid") -> PdfSpec:
        self.blocks.append(PdfBlock("table", rows, widths, style))
        return self

    def kv(self, pairs: list[tuple[str, str]]) -> PdfSpec:
        self.blocks.append(PdfBlock("kv", pairs))
        return self

    def gap(self, size: float = 4) -> PdfSpec:
        self.blocks.append(PdfBlock("spacer", size))
        return self

    def page(self) -> PdfSpec:
        self.blocks.append(PdfBlock("pagebreak"))
        return self

    def scan(self, lines: list[str]) -> PdfSpec:
        """A page carrying only a raster image of text, as a scanner would produce."""
        self.blocks.append(PdfBlock("scan", lines))
        return self


def _styles(font: str) -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    bold = {"Helvetica": "Helvetica-Bold", "Times-Roman": "Times-Bold", "Courier": "Courier-Bold"}[font]
    return {
        "title": ParagraphStyle("t", parent=base["Title"], fontName=bold, fontSize=15, spaceAfter=8),
        "h": ParagraphStyle("h", parent=base["Heading2"], fontName=bold, fontSize=11.5, spaceBefore=8, spaceAfter=4),
        "p": ParagraphStyle("p", parent=base["BodyText"], fontName=font, fontSize=9.5, leading=12.5),
        "cell": ParagraphStyle("c", parent=base["BodyText"], fontName=font, fontSize=8.5, leading=10.5),
        "foot": ParagraphStyle("f", parent=base["BodyText"], fontName=font, fontSize=7, textColor=colors.grey),
    }


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_pdf(path: Path, spec: PdfSpec) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    size = landscape(A4) if spec.landscape else A4
    st = _styles(spec.font)
    doc = SimpleDocTemplate(
        str(path),
        pagesize=size,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=spec.title,
        author="Synthetic generator",
        invariant=1,
    )
    flow: list[Any] = [Paragraph(_esc(spec.title), st["title"])]
    if spec.header_note:
        flow.append(Paragraph(_esc(spec.header_note), st["p"]))
        flow.append(Spacer(1, 4))
    avail = size[0] - 32 * mm
    for b in spec.blocks:
        if b.kind == "heading":
            flow.append(Paragraph(_esc(b.content), st["h"]))
        elif b.kind == "para":
            flow.append(Paragraph(_esc(b.content), st["p"]))
            flow.append(Spacer(1, 3))
        elif b.kind == "spacer":
            flow.append(Spacer(1, b.content * mm))
        elif b.kind == "pagebreak":
            flow.append(PageBreak())
        elif b.kind in ("table", "kv"):
            rows = [[k, v] for k, v in b.content] if b.kind == "kv" else b.content
            data = [[Paragraph(_esc(str(c)), st["cell"]) for c in r] for r in rows]
            ncol = max(len(r) for r in rows)
            widths = [w * avail for w in b.widths] if b.widths else [avail / ncol] * ncol
            t = Table(data, colWidths=widths, repeatRows=0 if b.kind == "kv" else 1)
            style = [("VALIGN", (0, 0), (-1, -1), "TOP")]
            if b.style == "grid" or b.kind == "kv":
                style += [("GRID", (0, 0), (-1, -1), 0.4, colors.grey)]
            elif b.style == "lines":
                style += [("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.lightgrey)]
            if b.kind == "table" and b.style != "plain":
                style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecef"))]
            t.setStyle(TableStyle(style))
            flow.append(t)
            flow.append(Spacer(1, 4))
        elif b.kind == "scan":
            flow.append(PageBreak())
            flow.append(RLImage(_scan_image(b.content), width=avail, height=avail * 1.25))
    flow.append(Spacer(1, 6))
    flow.append(Paragraph(SYNTHETIC_FOOTER, st["foot"]))
    doc.build(flow)


def _scan_image(lines: list[str]) -> io.BytesIO:
    img = Image.new("L", (1200, 1500), 236)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    y = 80
    for line in lines:
        draw.text((80, y), line, fill=40, font=font)
        y += 34
    img = img.rotate(0.7, fillcolor=236).filter(ImageFilter.GaussianBlur(0.6))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    buf.seek(0)
    return buf


# DOCX ----------------------------------------------------------------------------------


@dataclass
class DocxSpec:
    title: str
    sections: list[tuple[str, list[str | list[list[str]]]]] = field(default_factory=list)

    def section(self, heading: str, *items: str | list[list[str]]) -> DocxSpec:
        self.sections.append((heading, list(items)))
        return self


def write_docx(path: Path, spec: DocxSpec) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    cp = doc.core_properties
    cp.author = "Synthetic generator"
    cp.title = spec.title
    cp.created = FIXED_TIME
    cp.modified = FIXED_TIME
    cp.last_printed = FIXED_TIME
    cp.revision = 1
    doc.add_heading(spec.title, level=0)
    for heading, items in spec.sections:
        doc.add_heading(heading, level=1)
        for item in items:
            if isinstance(item, list):
                table = doc.add_table(rows=len(item), cols=max(len(r) for r in item))
                table.style = "Table Grid"
                for r, row in enumerate(item):
                    for c, val in enumerate(row):
                        table.cell(r, c).text = str(val)
            else:
                doc.add_paragraph(item)
    doc.add_paragraph(SYNTHETIC_FOOTER)
    doc.save(str(path))
    normalise_zip(path)


# XLSX ----------------------------------------------------------------------------------


@dataclass
class SheetSpec:
    name: str
    rows: list[tuple[int, list[Any]]]  # (row number, values from column A)
    widths: dict[str, float] = field(default_factory=dict)
    bold_rows: list[int] = field(default_factory=list)


def write_xlsx(path: Path, sheets: list[SheetSpec]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.creator = "Synthetic generator"
    wb.properties.created = FIXED_TIME
    wb.properties.modified = FIXED_TIME
    for spec in sheets:
        ws = wb.create_sheet(spec.name)
        for rownum, values in spec.rows:
            for col, v in enumerate(values, start=1):
                if v is None:
                    continue
                ws.cell(row=rownum, column=col, value=v)
        for r in spec.bold_rows:
            for cell in ws[r]:
                cell.font = Font(bold=True)
        for col, w in spec.widths.items():
            ws.column_dimensions[col].width = w
    wb.save(str(path))
    normalise_zip(path)
