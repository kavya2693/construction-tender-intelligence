"""Core value types shared by extraction, evaluation, the graph and the API."""

from __future__ import annotations

import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

MONEY = Decimal("0.01")


def money(x: Decimal | int | str) -> Decimal:
    return Decimal(x).quantize(MONEY, rounding=ROUND_HALF_UP)


def parse_amount(text: str) -> Decimal | None:
    """Parses '1,234.50', '(45,000.00)' or '-45000' into Decimal. Returns None if not numeric."""
    t = text.strip().replace("AED", "").replace("Dhs", "").replace(" ", "")
    neg = (t.startswith("(") and t.endswith(")")) or t.startswith("-")
    t = t.strip("()-").replace(",", "")
    try:
        v = Decimal(t)
    except (InvalidOperation, ValueError):
        return None
    return -v if neg else v


DocType = Literal[
    "rfp",
    "specification",
    "evaluation_policy",
    "boq",
    "supplier_history",
    "quotation",
    "commercial_workbook",
    "technical_submission",
    "warranty",
    "maintenance",
    "contract_conditions",
    "message",
    "other",
]

ComplianceState = Literal["pass", "fail", "unknown", "conflicting"]


class EvidenceRef(BaseModel):
    document_id: str
    document_version: int = 1
    filename: str = ""
    kind: Literal["pdf_page", "xlsx_cell", "docx_section", "message", "csv_row", "derived"]
    page: int | None = None
    sheet: str | None = None
    cell: str | None = None
    section: str | None = None
    message_id: str | None = None
    excerpt: str = ""

    def label(self) -> str:
        if self.kind == "pdf_page":
            return f"{self.filename} p.{self.page}"
        if self.kind == "xlsx_cell":
            return f"{self.filename} {self.sheet}!{self.cell}" if self.cell else f"{self.filename} sheet {self.sheet}"
        if self.kind == "docx_section":
            return f"{self.filename} \u00a7 {self.section}"
        if self.kind == "message":
            return f"message {self.message_id}"
        if self.kind == "csv_row":
            return f"{self.filename} row {self.cell}"
        return "derived"

    def key(self) -> str:
        return f"{self.document_id}:{self.kind}:{self.page}:{self.sheet}:{self.cell}:{self.section}:{self.message_id}"


class Fact(BaseModel):
    supplier: str | None
    key: str
    raw: str
    value: Any
    unit: str | None = None
    status: Literal["extracted", "derived", "assumption"] = "extracted"
    evidence: EvidenceRef
    note: str | None = None


class Finding(BaseModel):
    supplier: str | None
    type: str
    severity: Literal["info", "warning", "critical"] = "warning"
    message: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class ResolvedFact(BaseModel):
    key: str
    state: Literal["known", "unknown", "conflicting"]
    value: Any = None
    unit: str | None = None
    values: list[Fact] = Field(default_factory=list)


def stable_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()
