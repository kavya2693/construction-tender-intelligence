"""Turns PDF, DOCX, XLSX, CSV and EML files into located lines and tables.

Spreadsheet formulas are read as text and never evaluated; external links are never followed.
"""

from __future__ import annotations

import csv
import email
import email.policy
import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pdfplumber
from docx import Document
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from ..domain import EvidenceRef
from .safety import UploadRejected


@dataclass
class Line:
    text: str
    ref: EvidenceRef


@dataclass
class Cell:
    text: str
    ref: EvidenceRef
    formula: str | None = None


@dataclass
class TableData:
    rows: list[list[Cell]]
    where: str


@dataclass
class Segment:
    kind: str
    locator: dict[str, object]
    text: str
    data: dict[str, object] | None = None


@dataclass
class ExtractedDoc:
    document_id: str
    version: int
    filename: str
    suffix: str
    lines: list[Line] = field(default_factory=list)
    tables: list[TableData] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unreadable_pages: list[int] = field(default_factory=list)
    message: dict[str, str] | None = None
    title: str = ""

    @property
    def full_text(self) -> str:
        return "\n".join(seg.text for seg in self.segments)


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def read_document(document_id: str, version: int, filename: str, suffix: str, data: bytes) -> ExtractedDoc:
    doc = ExtractedDoc(document_id, version, filename, suffix)
    readers = {".pdf": _read_pdf, ".docx": _read_docx, ".xlsx": _read_xlsx, ".csv": _read_csv, ".eml": _read_eml, ".txt": _read_txt}
    try:
        readers[suffix](doc, data)
        if not doc.title and doc.lines:
            doc.title = doc.lines[0].text[:200]
    except UploadRejected:
        raise
    except Exception as e:  # noqa: BLE001 - a broken upload must not take the pipeline down
        doc.warnings.append(f"extraction failed: {type(e).__name__}: {str(e)[:200]}")
    return doc


def _ref(doc: ExtractedDoc, kind: str, **kw: object) -> EvidenceRef:
    return EvidenceRef(document_id=doc.document_id, document_version=doc.version, filename=doc.filename, kind=kind, **kw)  # type: ignore[arg-type]


def _boilerplate(pages: list[str]) -> set[str]:
    """Lines printed on every page (headers, footers, stamps) are not evidence of a text layer."""
    if len(pages) < 2:
        return set()
    sets = [{ln.strip() for ln in p.splitlines() if ln.strip()} for p in pages]
    return set.intersection(*sets)


def _image_dominant(page: Any, substantive: str) -> bool:
    """A page mostly covered by an image with only a line or two of text is a scan with a stamp or
    footer; its content is in the image."""
    area = float(page.width * page.height) or 1.0
    covered = sum(float((im["x1"] - im["x0"]) * (im["bottom"] - im["top"])) for im in page.images)
    lines = [ln for ln in substantive.splitlines() if ln.strip()]
    return covered / area >= 0.25 and len(substantive) < 200 and len(lines) <= 3


def _read_pdf(doc: ExtractedDoc, data: bytes) -> None:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        texts = [p.extract_text() or "" for p in pdf.pages]
        common = _boilerplate(texts)
        for i, page in enumerate(pdf.pages, start=1):
            text = texts[i - 1]
            ocr = False
            substantive = "\n".join(ln for ln in text.splitlines() if ln.strip() and ln.strip() not in common)
            if (len(substantive.strip()) < 15 and (page.images or len(text.strip()) < 15)) or _image_dominant(page, substantive):
                # A scanned page always goes to a person. OCR text, when usable, is kept for reading and
                # search but never extracted into facts, so results do not depend on the OCR engine.
                reason = "page has no text"
                if page.images:
                    reason = "OCR unavailable (tesseract not installed)"
                    if ocr_available():
                        recovered = _ocr_page(page)
                        if recovered is None:
                            reason = "local OCR failed"
                        elif not _usable_ocr(recovered):
                            reason = "local OCR returned no usable text"
                        else:
                            text, ocr = recovered, True
                            reason = "text recovered by local OCR is unverified"
                doc.unreadable_pages.append(i)
                doc.warnings.append(f"page {i}: no text layer, {reason}")
                doc.segments.append(Segment("pdf_page", {"page": i}, text, {"ocr": ocr}))
                continue
            doc.segments.append(Segment("pdf_page", {"page": i}, text, {"ocr": ocr}))
            for raw in text.splitlines():
                if raw.strip():
                    doc.lines.append(Line(raw.strip(), _ref(doc, "pdf_page", page=i, excerpt=raw.strip()[:300])))
            for t_idx, table in enumerate(page.extract_tables() or []):
                rows = []
                for row in table:
                    cells = [Cell(" ".join((c or "").split()), _ref(doc, "pdf_page", page=i, excerpt=" | ".join((x or "") for x in row)[:300])) for c in row]
                    rows.append(cells)
                doc.tables.append(TableData(rows, f"page {i} table {t_idx + 1}"))


def _ocr_page(page: pdfplumber.page.Page) -> str | None:
    """OCR text, or None if the engine failed or timed out."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "page.png"
            page.to_image(resolution=200).save(str(img))
            res = subprocess.run(["tesseract", str(img), "stdout"], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def _usable_ocr(text: str) -> bool:
    return len(re.findall(r"[A-Za-z0-9]{2,}", text)) >= 5


def _read_docx(doc: ExtractedDoc, data: bytes) -> None:
    d = Document(io.BytesIO(data))
    section = "Preamble"
    texts: dict[str, list[str]] = {}
    order: list[str] = []
    body = d.element.body
    tables = iter(d.tables)
    paragraphs = iter(d.paragraphs)
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = next(paragraphs)
            text = p.text.strip()
            if not text:
                continue
            if p.style is not None and p.style.name and p.style.name.lower().startswith(("heading", "title")):
                if not doc.title:
                    doc.title = text[:200]
                section = text
                continue
            texts.setdefault(section, []).append(text)
            if section not in order:
                order.append(section)
            doc.lines.append(Line(text, _ref(doc, "docx_section", section=section, excerpt=text[:300])))
        elif tag == "tbl":
            t = next(tables)
            rows = []
            for row in t.rows:
                vals = [c.text.strip() for c in row.cells]
                excerpt = " | ".join(vals)[:300]
                rows.append([Cell(v, _ref(doc, "docx_section", section=section, excerpt=excerpt)) for v in vals])
                texts.setdefault(section, []).append(" ".join(vals))
                doc.lines.append(Line(" ".join(vals), _ref(doc, "docx_section", section=section, excerpt=excerpt)))
            if section not in order:
                order.append(section)
            doc.tables.append(TableData(rows, f"section {section}"))
    for s in order:
        doc.segments.append(Segment("docx_section", {"section": s}, "\n".join(texts.get(s, []))))


MAX_SHEET_ROWS = 20_000
MAX_SHEET_COLS = 200


def _read_xlsx(doc: ExtractedDoc, data: bytes) -> None:
    wb = load_workbook(io.BytesIO(data), data_only=False, read_only=False, keep_links=False, keep_vba=False)
    for ws in wb.worksheets:
        if (ws.max_row or 0) > MAX_SHEET_ROWS or (ws.max_column or 0) > MAX_SHEET_COLS:
            raise UploadRejected(f"sheet {ws.title!r} spans {ws.max_row} rows x {ws.max_column} columns; the limit is {MAX_SHEET_ROWS} x {MAX_SHEET_COLS}")
        rows: list[list[Cell]] = []
        seg_lines = []
        for row in ws.iter_rows():
            cells = []
            any_val = False
            for c in row:
                v = c.value
                formula = None
                if isinstance(v, str) and v.startswith("="):
                    formula = v
                    text = ""
                elif v is None:
                    text = ""
                else:
                    text = str(v)
                any_val = any_val or bool(text) or bool(formula)
                cells.append(
                    Cell(text, _ref(doc, "xlsx_cell", sheet=ws.title, cell=f"{get_column_letter(c.column)}{c.row}", excerpt=(formula or text)[:300]), formula)
                )
            if any_val:
                rows.append(cells)
                line = " | ".join(x.formula or x.text for x in cells if x.text or x.formula)
                seg_lines.append(f"{cells[0].ref.cell}: {line}")
                first = next(x for x in cells if x.text or x.formula)
                doc.lines.append(Line(line, first.ref.model_copy(update={"excerpt": line[:300]})))
        doc.tables.append(TableData(rows, f"sheet {ws.title}"))
        doc.segments.append(Segment("xlsx_sheet", {"sheet": ws.title}, "\n".join(seg_lines)))
        formulas = [c for r in rows for c in r if c.formula]
        if formulas:
            doc.warnings.append(f"sheet {ws.title}: {len(formulas)} formula cell(s) read as text, not evaluated")


def _read_csv(doc: ExtractedDoc, data: bytes) -> None:
    text = data.decode("utf-8")
    reader = csv.reader(io.StringIO(text))
    rows = []
    for i, row in enumerate(reader, start=1):
        excerpt = ", ".join(row)[:300]
        rows.append([Cell(v, _ref(doc, "csv_row", cell=str(i), excerpt=excerpt)) for v in row])
        doc.lines.append(Line(", ".join(row), _ref(doc, "csv_row", cell=str(i), excerpt=excerpt)))
    doc.tables.append(TableData(rows, "csv"))
    doc.segments.append(Segment("csv", {}, text))


def _read_eml(doc: ExtractedDoc, data: bytes) -> None:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    mid = str(msg.get("Message-ID", "")).strip("<>").split("@")[0] or doc.document_id
    body_part = msg.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part is not None else ""
    doc.message = {
        "message_id": mid,
        "from": str(msg.get("From", "")),
        "to": str(msg.get("To", "")),
        "subject": str(msg.get("Subject", "")),
        "date": str(msg.get("Date", "")),
        "body": body,
    }
    if msg.get_content_maintype() == "multipart":
        attachments = [p.get_filename() for p in msg.iter_attachments()]
        if attachments:
            doc.warnings.append(f"message attachments are not extracted automatically: {', '.join(str(a) for a in attachments)}")
    text = f"Subject: {doc.message['subject']}\nFrom: {doc.message['from']}\nDate: {doc.message['date']}\n\n{body}"
    doc.segments.append(Segment("message", {"message_id": mid}, text))
    for raw in [f"Subject: {doc.message['subject']}", *body.splitlines()]:
        if raw.strip():
            doc.lines.append(Line(raw.strip(), _ref(doc, "message", message_id=mid, excerpt=raw.strip()[:300])))


def _read_txt(doc: ExtractedDoc, data: bytes) -> None:
    text = data.decode("utf-8")
    doc.segments.append(Segment("text", {}, text))
    for i, raw in enumerate(text.splitlines(), start=1):
        if raw.strip():
            doc.lines.append(Line(raw.strip(), _ref(doc, "docx_section", section=f"line {i}", excerpt=raw.strip()[:300])))
