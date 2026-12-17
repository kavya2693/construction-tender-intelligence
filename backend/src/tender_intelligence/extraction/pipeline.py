"""Builds an analysis snapshot from the active document versions of one tender."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from ..domain import Fact, Finding, ResolvedFact
from ..ingest.readers import ExtractedDoc, read_document
from . import fields
from .config import CategoryConfig, load_category
from .profile import TenderProfile, build_profile

BUYER_TYPES = {"rfp", "specification", "evaluation_policy", "boq"}


@dataclass
class DocInput:
    document_id: str
    version: int
    filename: str
    suffix: str
    data: bytes
    supplier: str | None = None
    doc_type: str | None = None


@dataclass
class DocRecord:
    doc_type: str
    supplier: str | None
    extracted: ExtractedDoc


@dataclass
class Snapshot:
    category: str
    profile: TenderProfile
    suppliers: list[str]
    docs: dict[str, DocRecord] = field(default_factory=dict)
    facts: list[Fact] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    def supplier_facts(self, supplier: str) -> list[Fact]:
        return [f for f in self.facts if f.supplier == supplier]

    def resolve(self, supplier: str, key: str) -> ResolvedFact:
        return resolve([f for f in self.facts if f.supplier == supplier and f.key == key], key)


def _norm(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v)).normalize()
    if isinstance(v, str):
        try:
            return Decimal(v).normalize()
        except InvalidOperation:
            return v.strip().lower()
    return v


def resolve(facts: list[Fact], key: str) -> ResolvedFact:
    if not facts:
        return ResolvedFact(key=key, state="unknown")
    distinct: dict[Any, list[Fact]] = defaultdict(list)
    for f in facts:
        distinct[str(_norm(f.value))].append(f)
    if len(distinct) > 1:
        return ResolvedFact(key=key, state="conflicting", values=facts, unit=facts[0].unit)
    f0 = facts[0]
    if f0.value is None:
        return ResolvedFact(key=key, state="unknown", values=facts, unit=f0.unit)
    return ResolvedFact(key=key, state="known", value=f0.value, unit=f0.unit, values=facts)


def match_supplier(text: str, suppliers: list[str]) -> str | None:
    low = text.lower()
    for s in suppliers:
        if s.lower() in low:
            return s
    return None


def build_snapshot(inputs: list[DocInput], category: str, suppliers: list[str] | None = None, cfg: CategoryConfig | None = None) -> Snapshot:
    cfg = cfg or load_category(category)
    records: dict[str, DocRecord] = {}
    for inp in inputs:
        ex = read_document(inp.document_id, inp.version, inp.filename, inp.suffix, inp.data)
        dtype = inp.doc_type or fields.classify(ex)
        records[inp.document_id] = DocRecord(dtype, inp.supplier, ex)
    names = sorted(suppliers if suppliers is not None else {r.supplier for r in records.values() if r.supplier})
    for r in records.values():
        if r.doc_type == "message" and r.supplier is None and r.extracted.message:
            r.supplier = match_supplier(r.extracted.message["from"], names)
    buyer_docs = [(r.doc_type, r.extracted) for r in records.values() if r.supplier is None and (r.doc_type in BUYER_TYPES or r.doc_type == "message")]
    profile = build_profile(buyer_docs, cfg)
    snap = Snapshot(category=category, profile=profile, suppliers=names, docs=records)
    for doc_id, r in records.items():
        sink = fields.FactSink(r.supplier)
        fields.detect_injection(r.extracted, sink)
        if r.extracted.warnings and any("extraction failed" in w for w in r.extracted.warnings):
            sink.finding("extraction_failed", "; ".join(r.extracted.warnings), [], "critical")
        if r.supplier:
            if r.doc_type == "quotation":
                fields.extract_quotation(r.extracted, sink, profile, cfg)
            elif r.doc_type == "commercial_workbook":
                fields.extract_workbook(r.extracted, sink, profile)
            elif r.doc_type == "message":
                fields.extract_message(r.extracted, sink)
            else:
                fields.extract_supporting(r.doc_type, r.extracted, sink, profile, cfg)
        elif r.doc_type == "supplier_history":
            snap.facts.extend(fields.extract_history(r.extracted, names))
        elif r.extracted.unreadable_pages:
            fields.extract_supporting(r.doc_type, r.extracted, sink, profile, cfg)
        snap.facts.extend(sink.facts)
        snap.findings.extend(sink.findings)
        del doc_id
    _cross_document_checks(snap)
    return snap


def _cross_document_checks(snap: Snapshot) -> None:
    for s in snap.suppliers:
        refs = [f for f in snap.facts if f.supplier == s and f.key == "reference.annexure"]
        for ann in {str(f.value) for f in refs}:
            letter = ann.split()[-1]
            provided = any(
                r.supplier == s
                and r.doc_type != "message"
                and any(ln.text.lower().startswith((f"annexure {letter.lower()}", f"annex {letter.lower()}")) for ln in r.extracted.lines[:3])
                for r in snap.docs.values()
            )
            if not provided:
                snap.findings.append(
                    Finding(
                        supplier=s,
                        type="missing_annexure",
                        message=f"{ann} is referenced but no document with that title was submitted.",
                        evidence=[f.evidence for f in refs if f.value == ann][:3],
                    )
                )
