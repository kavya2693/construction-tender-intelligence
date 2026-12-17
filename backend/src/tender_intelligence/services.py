"""Tender, document and analysis services shared by the API, the graph and the CLI."""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .db.models import AnalysisRun, Assumption, AuditEvent, Document, FactRow, Segment, Supplier, Tender
from .evaluation.engine import Evaluation, Overrides, evaluate
from .extraction import fields
from .extraction.pipeline import DocInput, Snapshot, build_snapshot
from .ingest.readers import ExtractedDoc, read_document
from .ingest.safety import CheckedFile, check_file
from .settings import get_settings


class NotFound(LookupError):
    pass


class Forbidden(PermissionError):
    pass


# Storage ---------------------------------------------------------------------------------


def storage_path(sha: str) -> Path:
    root = get_settings().storage_dir
    return root / sha[:2] / sha


def store_bytes(data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    p = storage_path(sha)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
    return sha


def read_bytes(doc: Document) -> bytes:
    return storage_path(doc.storage_key).read_bytes()


# Audit -------------------------------------------------------------------------------------


def audit(s: Session, tender_id: str | None, actor: str, action: str, **detail: Any) -> None:
    s.add(AuditEvent(tender_id=tender_id, actor=actor, action=action, detail=detail))


# Tenders and suppliers ---------------------------------------------------------------------


def get_tender(s: Session, tender_id: str, lock: bool = False) -> Tender:
    t = s.get(Tender, tender_id, with_for_update=lock)
    if t is None:
        raise NotFound("tender not found")
    return t


def supplier_for(s: Session, tender_id: str, supplier_id: str) -> Supplier:
    sup = s.get(Supplier, supplier_id)
    if sup is None or sup.tender_id != tender_id:
        raise NotFound("supplier not found in this tender")
    return sup


def ensure_supplier(s: Session, tender_id: str, name: str) -> Supplier:
    sup = s.scalar(select(Supplier).where(Supplier.tender_id == tender_id, Supplier.name == name))
    if sup is None:
        sup = Supplier(tender_id=tender_id, name=name)
        s.add(sup)
        s.flush()
    return sup


def bump_version(s: Session, t: Tender, reason: str, actor: str) -> None:
    s.refresh(t, with_for_update=True)
    t.version += 1
    s.execute(
        update(AnalysisRun)
        .where(AnalysisRun.tender_id == t.id, AnalysisRun.stale.is_(False))
        .values(stale=True, stale_reason=f"tender changed to version {t.version}: {reason}")
    )
    audit(s, t.id, actor, "tender.version_bumped", version=t.version, reason=reason)


# Documents ---------------------------------------------------------------------------------

_extract_cache: OrderedDict[tuple[str, str, int], ExtractedDoc] = OrderedDict()
_cache_lock = threading.Lock()


def extracted(doc: Document, data: bytes | None = None) -> ExtractedDoc:
    key = (doc.storage_key, doc.id, doc.revision)
    with _cache_lock:
        if key in _extract_cache:
            _extract_cache.move_to_end(key)
            return _extract_cache[key]
    ex = read_document(doc.id, doc.revision, doc.filename, doc.suffix, data if data is not None else read_bytes(doc))
    with _cache_lock:
        _extract_cache[key] = ex
        while len(_extract_cache) > 600:
            _extract_cache.popitem(last=False)
    return ex


@dataclass
class IngestResult:
    document: Document
    duplicate: bool
    superseded: Document | None


def add_document(
    s: Session,
    t: Tender,
    checked: CheckedFile,
    supplier: Supplier | None,
    actor: str,
    doc_type: str | None = None,
    supersedes_id: str | None = None,
    bump: bool = True,
) -> IngestResult:
    sha = hashlib.sha256(checked.data).hexdigest()
    existing = s.scalar(select(Document).where(Document.tender_id == t.id, Document.sha256 == sha))
    if existing is not None:
        audit(s, t.id, actor, "document.duplicate_ignored", filename=checked.filename, existing=existing.id)
        return IngestResult(existing, True, None)
    store_bytes(checked.data)
    doc = Document(
        tender_id=t.id,
        supplier_id=supplier.id if supplier else None,
        doc_type="other",
        filename=checked.filename,
        suffix=checked.suffix,
        sha256=sha,
        size=len(checked.data),
        storage_key=sha,
        uploaded_by=actor,
        warnings=list(checked.warnings),
    )
    s.add(doc)
    s.flush()
    ex = extracted(doc, checked.data)
    doc.doc_type = doc_type or fields.classify(ex)
    doc.title = ex.title[:300]
    doc.warnings = list(checked.warnings) + ex.warnings
    doc.unreadable_pages = ex.unreadable_pages
    for i, seg in enumerate(ex.segments):
        s.add(Segment(document_id=doc.id, ordinal=i, kind=seg.kind, locator=seg.locator, text=seg.text, data=seg.data))
    old = _find_superseded(s, t.id, doc, supersedes_id)
    if old is not None:
        old.status = "superseded"
        doc.supersedes_id = old.id
        doc.revision = old.revision + 1
        s.execute(update(FactRow).where(FactRow.document_id == old.id).values(current=False))
        audit(s, t.id, actor, "document.superseded", old=old.id, new=doc.id, filename=doc.filename)
    audit(s, t.id, actor, "document.added", document=doc.id, filename=doc.filename, doc_type=doc.doc_type, sha256=sha)
    if bump:
        bump_version(s, t, f"document {doc.filename} added" + (f" (revision {doc.revision} of {old.filename})" if old else ""), actor)
    return IngestResult(doc, False, old)


def _find_superseded(s: Session, tender_id: str, doc: Document, supersedes_id: str | None) -> Document | None:
    if supersedes_id:
        old = s.get(Document, supersedes_id)
        if old is None or old.tender_id != tender_id:
            raise NotFound("superseded document not found in this tender")
        return old
    if doc.supplier_id is None or doc.doc_type in ("message", "other"):
        return None
    return s.scalar(
        select(Document)
        .where(
            Document.tender_id == tender_id,
            Document.supplier_id == doc.supplier_id,
            Document.doc_type == doc.doc_type,
            Document.status == "active",
            Document.id != doc.id,
        )
        .order_by(Document.revision.desc())
    )


def load_folder(s: Session, root: Path, title: str, category: str, actor: str = "seed", synthetic: bool = True) -> Tender:
    # Synthetic tenders may be sent to an external model; tenders created from user uploads stay local.
    t = Tender(title=title, category=category, synthetic=synthetic, allow_external_processing=synthetic)
    s.add(t)
    s.flush()
    settings = get_settings()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == "manifest.json" or path.name.startswith("."):
            continue
        rel = path.relative_to(root)
        if rel.parts[0] == "amendments":
            continue
        supplier = ensure_supplier(s, t.id, rel.parts[1]) if rel.parts[0] == "bids" and len(rel.parts) > 2 else None
        checked = check_file(path.name, path.read_bytes(), settings.max_upload_bytes)
        add_document(s, t, checked, supplier, actor, bump=False)
    snap = snapshot(s, t)
    t.ref = snap.profile.ref
    persist_facts(s, t, snap)
    audit(s, t.id, actor, "tender.seeded", source=str(root.name), documents=len(snap.docs))
    return t


# Snapshot and evaluation --------------------------------------------------------------------

_snap_cache: dict[tuple[str, int], Snapshot] = {}


def active_documents(s: Session, tender_id: str) -> list[Document]:
    return list(
        s.scalars(select(Document).where(Document.tender_id == tender_id, Document.status == "active").order_by(Document.uploaded_at, Document.filename))
    )


def snapshot(s: Session, t: Tender) -> Snapshot:
    key = (t.id, t.version)
    if key in _snap_cache:
        return _snap_cache[key]
    suppliers = {x.id: x.name for x in s.scalars(select(Supplier).where(Supplier.tender_id == t.id))}
    inputs = []
    for d in active_documents(s, t.id):
        ex_data = read_bytes(d)
        inputs.append(DocInput(d.id, d.revision, d.filename, d.suffix, ex_data, suppliers.get(d.supplier_id or ""), d.doc_type))
    snap = build_snapshot(inputs, t.category, sorted(suppliers.values()))
    for k in [k for k in _snap_cache if k[0] == t.id]:
        del _snap_cache[k]
    _snap_cache[key] = snap
    return snap


def persist_facts(s: Session, t: Tender, snap: Snapshot, only_suppliers: set[str] | None = None) -> int:
    """Replaces current facts for the given suppliers (all when None). Older rows stay as history."""
    sup_ids = {x.name: x.id for x in s.scalars(select(Supplier).where(Supplier.tender_id == t.id))}
    q = update(FactRow).where(FactRow.tender_id == t.id, FactRow.current.is_(True))
    if only_suppliers is not None:
        q = q.where(FactRow.supplier_id.in_([sup_ids[n] for n in only_suppliers if n in sup_ids]))
    s.execute(q.values(current=False))
    n = 0
    revisions = {d.id: d.revision for d in active_documents(s, t.id)}
    for f in snap.facts:
        if only_suppliers is not None and f.supplier not in only_suppliers:
            continue
        s.add(
            FactRow(
                tender_id=t.id,
                supplier_id=sup_ids.get(f.supplier or ""),
                document_id=f.evidence.document_id,
                document_revision=revisions.get(f.evidence.document_id, 1),
                key=f.key,
                raw=f.raw[:2000],
                value=f.value,
                unit=f.unit,
                status=f.status,
                note=f.note,
                evidence=f.evidence.model_dump(),
            )
        )
        n += 1
    return n


def overrides_for(s: Session, t: Tender, extra: Overrides | None = None) -> Overrides:
    base = Overrides.model_validate(t.parameter_overrides or {})
    assumptions = {a.key: a.value for a in s.scalars(select(Assumption).where(Assumption.tender_id == t.id, Assumption.active.is_(True)))}
    base.assumptions = {**assumptions, **base.assumptions}
    if extra is not None:
        merged = base.model_dump(exclude_none=True)
        merged.update(extra.model_dump(exclude_none=True, exclude={"assumptions"}))
        merged["assumptions"] = {**base.assumptions, **extra.assumptions}
        return Overrides.model_validate(merged)
    return base


def evaluate_tender(s: Session, t: Tender, extra: Overrides | None = None, with_sensitivity: bool = True) -> Evaluation:
    return evaluate(snapshot(s, t), overrides_for(s, t, extra), with_sensitivity=with_sensitivity)


def recommendation_hash(t: Tender, ev: Evaluation) -> str:
    return hashlib.sha256(f"{t.id}:{t.version}:{ev.fingerprint()}".encode()).hexdigest()
