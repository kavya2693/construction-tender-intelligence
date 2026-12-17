"""HTTP API. Every object is looked up inside the tender named in the path, so a document, run or
clarification from another tender is reported as not found."""

from __future__ import annotations

import io
import json
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response
from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import graph
from .approvals import DEMO_USERS, DecisionRejected, DecisionRequest, DemoUser, record_decision
from .db.models import (
    AnalysisRun,
    Approval,
    Assumption,
    AuditEvent,
    Clarification,
    Document,
    FactRow,
    InvestigationStep,
    LlmLedgerEntry,
    Segment,
    Supplier,
    Tender,
)
from .db.session import get_session, session_scope
from .evaluation.engine import Overrides, compare, validate_weights
from .extraction.config import available_categories
from .ingest.readers import ocr_available
from .ingest.safety import UploadRejected, check_file, unpack_bundle
from .llm.gateway import Gateway
from .llm.ledger import Ledger, LedgerUnavailable
from .reports import comparison_xlsx, executive_pdf
from .search import embeddings_available
from .services import NotFound, add_document, audit, bump_version, ensure_supplier, evaluate_tender, get_tender, read_bytes, recommendation_hash, snapshot
from .settings import get_settings
from .tools import SearchArgs, ToolContext, t_search

app = FastAPI(
    title="Construction Tender Intelligence API",
    version="0.1.0",
    description="Local decision support for comparing construction equipment tenders. All sample data is synthetic. Recommendations require human approval; the API never contacts suppliers or awards contracts.",
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=get_settings().allowed_hosts)
app.add_middleware(
    CORSMiddleware, allow_origins=get_settings().cors_origins, allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type", "X-Demo-User"]
)

DB = Annotated[Session, Depends(get_session)]


def current_user(request: Request, x_demo_user: Annotated[str | None, Header()] = None) -> DemoUser:
    # A custom header cannot be sent by a plain cross-site form post, so changes require it.
    if x_demo_user is None and request.method not in ("GET", "HEAD", "OPTIONS"):
        raise HTTPException(401, "X-Demo-User header required")
    name = x_demo_user or "amira.buyer"
    user = DEMO_USERS.get(name)
    if user is None:
        raise HTTPException(401, "unknown demo user")
    return user


User = Annotated[DemoUser, Depends(current_user)]


def require_submit(user: DemoUser) -> None:
    if not user.can_submit:
        raise HTTPException(403, f"role {user.role} is read-only")


@app.exception_handler(NotFound)
def _nf(_: Any, e: NotFound) -> JSONResponse:
    return JSONResponse({"detail": str(e)}, 404)


@app.exception_handler(UploadRejected)
def _ur(_: Any, e: UploadRejected) -> JSONResponse:
    return JSONResponse({"detail": f"upload rejected: {e}"}, 422)


DECISION_STATUS = {"unauthorised": 403, "authority_limit": 403, "cross_tender": 404}


@app.exception_handler(DecisionRejected)
def _dr(_: Any, e: DecisionRejected) -> JSONResponse:
    return JSONResponse({"detail": str(e), "code": e.code}, DECISION_STATUS.get(e.code, 409))


# System ----------------------------------------------------------------------------------------


@app.get("/api/health", tags=["system"])
def health(s: DB) -> dict[str, Any]:
    try:
        s.execute(text("select 1"))
        db = "ok"
    except (SQLAlchemyError, OSError):
        db = "unavailable"
    return {
        "status": "ok" if db == "ok" else "degraded",
        "database": db,
        "mode": get_settings().app_mode,
        "retrieval": "hybrid" if embeddings_available() else "keyword-only",
        "ocr": "available" if ocr_available() else "unavailable (tesseract not installed)",
    }


@app.get("/api/system", tags=["system"])
def system(s: DB) -> dict[str, Any]:
    settings = get_settings()
    try:
        ledger: dict[str, Any] = Ledger().state(s).as_dict()
    except LedgerUnavailable as e:
        ledger = {"error": str(e)}
    return {
        "settings": settings.public_view(),
        "gateway": Gateway(settings).describe(),
        "ledger": ledger,
        "categories": available_categories(),
        "retrieval": "hybrid" if embeddings_available() else "keyword-only",
        "ocr": ocr_available(),
        "demo_users": [u.__dict__ | {"authority_limit_aed": str(u.authority_limit_aed) if u.authority_limit_aed else None} for u in DEMO_USERS.values()],
        "auth_note": "Demo roles selected by header; not production authentication.",
    }


@app.get("/api/llm/usage", tags=["system"])
def llm_usage(s: DB) -> dict[str, Any]:
    try:
        state: dict[str, Any] = Ledger().state(s).as_dict()
    except LedgerUnavailable as e:
        state = {"error": str(e)}
    rows = s.scalars(select(LlmLedgerEntry).order_by(LlmLedgerEntry.created_at.desc()).limit(200))
    return {
        "ledger": state,
        "entries": [
            {
                "id": r.id,
                "status": r.status,
                "provider": r.provider,
                "model": r.model,
                "purpose": r.purpose,
                "run_id": r.run_id,
                "est_input_tokens": r.est_input_tokens,
                "est_output_tokens": r.est_output_tokens,
                "reserved_usd": str(r.reserved_usd),
                "actual_usd": str(r.actual_usd) if r.actual_usd is not None else None,
                "usage": r.usage,
                "latency_ms": r.latency_ms,
                "error": r.error,
                "created_at": r.created_at,
            }
            for r in rows
        ],
    }


# Tenders ---------------------------------------------------------------------------------------


class TenderCreate(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    category: str
    synthetic: bool = False


@app.get("/api/tenders", tags=["tenders"])
def list_tenders(s: DB) -> list[dict[str, Any]]:
    return [
        {"id": t.id, "ref": t.ref, "title": t.title, "category": t.category, "version": t.version, "synthetic": t.synthetic, "created_at": t.created_at}
        for t in s.scalars(select(Tender).order_by(Tender.created_at.desc()))
    ]


@app.post("/api/tenders", tags=["tenders"], status_code=201)
def create_tender(body: TenderCreate, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    if body.category not in available_categories():
        raise HTTPException(422, f"unknown category; available: {available_categories()}")
    t = Tender(title=body.title, category=body.category, synthetic=body.synthetic)
    s.add(t)
    s.flush()
    audit(s, t.id, user.username, "tender.created", title=body.title)
    return {"id": t.id}


def _latest_run(s: Session, tid: str) -> AnalysisRun | None:
    return s.scalar(select(AnalysisRun).where(AnalysisRun.tender_id == tid).order_by(AnalysisRun.created_at.desc()))


@app.get("/api/tenders/{tid}", tags=["tenders"])
def tender_overview(tid: str, s: DB) -> dict[str, Any]:
    t = get_tender(s, tid)
    snap = snapshot(s, t)
    p = snap.profile
    sups = list(s.scalars(select(Supplier).where(Supplier.tender_id == tid).order_by(Supplier.name)))
    docs = list(s.scalars(select(Document).where(Document.tender_id == tid)))
    run = _latest_run(s, tid)
    return {
        "id": t.id,
        "ref": t.ref,
        "title": t.title,
        "category": t.category,
        "version": t.version,
        "synthetic": t.synthetic,
        "allow_external_processing": t.allow_external_processing,
        "profile": p.model_dump(mode="json"),
        "parameter_overrides": t.parameter_overrides,
        "unknown_parameters": p.unknown_fields(),
        "suppliers": [{"id": x.id, "name": x.name, "documents": sum(1 for d in docs if d.supplier_id == x.id and d.status == "active")} for x in sups],
        "documents": {
            "active": sum(1 for d in docs if d.status == "active"),
            "superseded": sum(1 for d in docs if d.status == "superseded"),
            "with_warnings": sum(1 for d in docs if d.warnings),
        },
        "latest_run": _run_summary(run) if run else None,
    }


class ParameterUpdate(BaseModel):
    budget_cap: Decimal | None = Field(default=None, ge=0, le=Decimal("1000000000000"), max_digits=18, decimal_places=2)
    installation_deadline_weeks: int | None = Field(default=None, ge=1, le=260)
    handover_deadline_weeks: int | None = Field(default=None, ge=1, le=260)
    delivery_target_weeks: int | None = Field(default=None, ge=1, le=260)
    vat_rate: Decimal | None = Field(default=None, ge=0, le=1)
    weights: dict[str, int] | None = None


@app.patch("/api/tenders/{tid}/parameters", tags=["tenders"])
def update_parameters(tid: str, body: ParameterUpdate, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    t = get_tender(s, tid)
    if body.weights is not None:
        try:
            validate_weights(body.weights)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    new = {**(t.parameter_overrides or {}), **body.model_dump(mode="json", exclude_none=True)}
    t.parameter_overrides = new
    bump_version(s, t, "buyer changed evaluation parameters", user.username)
    return {"parameter_overrides": new, "version": t.version}


@app.delete("/api/tenders/{tid}/parameters", tags=["tenders"])
def clear_parameters(tid: str, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    t = get_tender(s, tid)
    t.parameter_overrides = {}
    bump_version(s, t, "buyer cleared parameter overrides", user.username)
    return {"version": t.version}


class AssumptionIn(BaseModel):
    key: str = Field(pattern=r"^installation:.{1,200}$")
    value: Decimal = Field(ge=0, le=Decimal("1000000000000"), max_digits=18, decimal_places=2)
    label: str = Field(min_length=3, max_length=300)


@app.get("/api/tenders/{tid}/assumptions", tags=["tenders"])
def list_assumptions(tid: str, s: DB) -> list[dict[str, Any]]:
    get_tender(s, tid)
    return [
        {"id": a.id, "key": a.key, "value": a.value, "label": a.label, "author": a.author, "active": a.active, "created_at": a.created_at}
        for a in s.scalars(select(Assumption).where(Assumption.tender_id == tid).order_by(Assumption.created_at))
    ]


@app.post("/api/tenders/{tid}/assumptions", tags=["tenders"], status_code=201)
def add_assumption(tid: str, body: AssumptionIn, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    t = get_tender(s, tid)
    sup = body.key.split(":", 1)[1]
    if s.scalar(select(Supplier).where(Supplier.tender_id == tid, Supplier.name == sup)) is None:
        raise HTTPException(422, "assumption refers to an unknown bidder")
    for a in s.scalars(select(Assumption).where(Assumption.tender_id == tid, Assumption.key == body.key, Assumption.active.is_(True))):
        a.active = False
    s.add(Assumption(tender_id=tid, key=body.key, value=str(body.value), label=body.label, author=user.username))
    bump_version(s, t, f"assumption {body.key} set", user.username)
    return {"version": t.version}


@app.delete("/api/tenders/{tid}/assumptions/{aid}", tags=["tenders"])
def remove_assumption(tid: str, aid: int, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    t = get_tender(s, tid)
    a = s.get(Assumption, aid)
    if a is None or a.tender_id != tid:
        raise NotFound("assumption not found")
    a.active = False
    bump_version(s, t, f"assumption {a.key} removed", user.username)
    return {"version": t.version}


# Documents -------------------------------------------------------------------------------------


def _doc_out(d: Document, sup: dict[str, str]) -> dict[str, Any]:
    return {
        "id": d.id,
        "filename": d.filename,
        "title": d.title,
        "doc_type": d.doc_type,
        "supplier": sup.get(d.supplier_id or ""),
        "supplier_id": d.supplier_id,
        "revision": d.revision,
        "status": d.status,
        "supersedes_id": d.supersedes_id,
        "sha256": d.sha256,
        "size": d.size,
        "warnings": d.warnings,
        "unreadable_pages": d.unreadable_pages,
        "uploaded_by": d.uploaded_by,
        "uploaded_at": d.uploaded_at,
        "suffix": d.suffix,
    }


def _sup_names(s: Session, tid: str) -> dict[str, str]:
    return {x.id: x.name for x in s.scalars(select(Supplier).where(Supplier.tender_id == tid))}


def _doc(s: Session, tid: str, did: str) -> Document:
    d = s.get(Document, did)
    if d is None or d.tender_id != tid:
        raise NotFound("document not found in this tender")
    return d


@app.get("/api/tenders/{tid}/documents", tags=["documents"])
def list_documents(tid: str, s: DB) -> list[dict[str, Any]]:
    get_tender(s, tid)
    sup = _sup_names(s, tid)
    return [
        _doc_out(d, sup) for d in s.scalars(select(Document).where(Document.tender_id == tid).order_by(Document.doc_type, Document.filename, Document.revision))
    ]


@app.post("/api/tenders/{tid}/documents", tags=["documents"], status_code=201)
def upload_documents(
    tid: str,
    s: DB,
    user: User,
    file: UploadFile = File(...),
    supplier_name: str | None = Form(default=None, max_length=200),
    supersedes_id: str | None = Form(default=None, max_length=32),
) -> dict[str, Any]:
    require_submit(user)
    t = get_tender(s, tid)
    limit = get_settings().max_upload_bytes
    data = file.file.read(limit + 1)
    name = file.filename or "upload"
    files = unpack_bundle(data, limit) if name.lower().endswith(".zip") else [check_file(name, data, limit)]
    supplier = ensure_supplier(s, tid, supplier_name.strip()) if supplier_name and supplier_name.strip() else None
    if supersedes_id:
        _doc(s, tid, supersedes_id)
    out = []
    for f in files:
        r = add_document(s, t, f, supplier, user.username, supersedes_id=supersedes_id)
        out.append({"document": _doc_out(r.document, _sup_names(s, tid)), "duplicate": r.duplicate, "superseded": r.superseded.id if r.superseded else None})
    return {"results": out, "version": t.version}


@app.get("/api/tenders/{tid}/documents/{did}", tags=["documents"])
def document_detail(tid: str, did: str, s: DB) -> dict[str, Any]:
    d = _doc(s, tid, did)
    segs = s.scalars(select(Segment).where(Segment.document_id == did).order_by(Segment.ordinal))
    revisions = []
    cur: Document | None = d
    while cur is not None and cur.supersedes_id:
        cur = s.get(Document, cur.supersedes_id)
        if cur is not None:
            revisions.append({"id": cur.id, "filename": cur.filename, "revision": cur.revision, "status": cur.status})
    newer = list(s.scalars(select(Document).where(Document.supersedes_id == did)))
    facts = s.scalars(select(FactRow).where(FactRow.document_id == did, FactRow.current.is_(True)))
    return {
        "document": _doc_out(d, _sup_names(s, tid)),
        "segments": [{"ordinal": g.ordinal, "kind": g.kind, "locator": g.locator, "text": g.text, "data": g.data} for g in segs],
        "older_revisions": revisions,
        "newer_revisions": [{"id": n.id, "filename": n.filename, "revision": n.revision} for n in newer],
        "facts": [
            {"key": f.key, "value": f.value, "raw": f.raw, "unit": f.unit, "note": f.note, "evidence": f.evidence}
            for f in facts
            if not f.key.startswith("line.")
        ],
    }


MEDIA = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".eml": "message/rfc822",
    ".txt": "text/plain",
}


@app.get("/api/tenders/{tid}/documents/{did}/file", tags=["documents"])
def document_file(tid: str, did: str, s: DB) -> Response:
    d = _doc(s, tid, did)
    inline = d.suffix == ".pdf"
    disp = "inline" if inline else "attachment"
    return Response(
        read_bytes(d),
        media_type=MEDIA.get(d.suffix, "application/octet-stream"),
        headers={"Content-Disposition": f'{disp}; filename="{d.id}{d.suffix}"', "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
    )


@app.get("/api/tenders/{tid}/documents/{did}/sheets", tags=["documents"])
def document_sheets(tid: str, did: str, s: DB) -> dict[str, Any]:
    d = _doc(s, tid, did)
    if d.suffix != ".xlsx":
        raise HTTPException(422, "not a workbook")
    wb = load_workbook(io.BytesIO(read_bytes(d)), data_only=False, keep_links=False)
    sheets = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(max_row=min(ws.max_row, 400), max_col=min(ws.max_column, 30)):
            rows.append(
                [
                    {"ref": c.coordinate, "value": None if c.value is None else str(c.value), "formula": isinstance(c.value, str) and c.value.startswith("=")}
                    for c in row
                ]
            )
        sheets.append({"name": ws.title, "rows": rows})
    return {"sheets": sheets, "note": "Formulas are displayed as text and never evaluated."}


# Analysis --------------------------------------------------------------------------------------


@app.get("/api/tenders/{tid}/evaluation", tags=["analysis"])
def evaluation(tid: str, s: DB) -> dict[str, Any]:
    t = get_tender(s, tid)
    ev = evaluate_tender(s, t)
    return {"version": t.version, "hash": recommendation_hash(t, ev), "evaluation": ev.model_dump(mode="json")}


class ScenarioIn(BaseModel):
    budget_cap: Decimal | None = Field(default=None, ge=0, le=Decimal("1000000000000"), max_digits=18, decimal_places=2)
    installation_deadline_weeks: int | None = Field(default=None, ge=1, le=260)
    handover_deadline_weeks: int | None = Field(default=None, ge=1, le=260)
    delivery_target_weeks: int | None = Field(default=None, ge=1, le=260)
    installation_weeks_earlier: int | None = Field(default=None, ge=0, le=52)
    budget_reduction_pct: Decimal | None = Field(default=None, ge=0, le=100)
    weights: dict[str, int] | None = None


@app.post("/api/tenders/{tid}/scenario", tags=["analysis"])
def scenario(tid: str, body: ScenarioIn, s: DB) -> dict[str, Any]:
    t = get_tender(s, tid)
    base = evaluate_tender(s, t, with_sensitivity=False)
    o = Overrides(
        budget_cap=body.budget_cap,
        installation_deadline_weeks=body.installation_deadline_weeks,
        handover_deadline_weeks=body.handover_deadline_weeks,
        delivery_target_weeks=body.delivery_target_weeks,
        weights=body.weights,
    )
    if body.budget_reduction_pct is not None and base.parameters.get("budget_cap"):
        o.budget_cap = (Decimal(base.parameters["budget_cap"]) * (100 - body.budget_reduction_pct) / 100).quantize(Decimal("0.01"))
    if body.installation_weeks_earlier is not None and base.parameters.get("installation_deadline_weeks"):
        o.installation_deadline_weeks = int(base.parameters["installation_deadline_weeks"]) - body.installation_weeks_earlier
        if o.installation_deadline_weeks < 1:
            raise HTTPException(422, "installation cannot be brought forward to before week 1")
    if body.weights is not None:
        try:
            validate_weights(body.weights)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    ev = evaluate_tender(s, t, o, with_sensitivity=False)
    explanation = []
    if not ev.ranking:
        for sup in ev.suppliers:
            explanation.append({"supplier": sup.supplier, "eligibility": sup.eligibility, "reasons": sup.blocking})
    return {
        "what_if_only": True,
        "applied": o.model_dump(mode="json", exclude_none=True),
        "evaluation": ev.model_dump(mode="json"),
        "comparison": compare(base, ev),
        "no_eligible_explanation": explanation,
    }


@app.get("/api/tenders/{tid}/facts", tags=["analysis"])
def list_facts(tid: str, s: DB, supplier: str | None = None, history: bool = False) -> list[dict[str, Any]]:
    get_tender(s, tid)
    sup = _sup_names(s, tid)
    q = select(FactRow).where(FactRow.tender_id == tid)
    if not history:
        q = q.where(FactRow.current.is_(True))
    rows = []
    for f in s.scalars(q.order_by(FactRow.key)):
        name = sup.get(f.supplier_id or "")
        if supplier and name != supplier:
            continue
        rows.append(
            {
                "supplier": name,
                "key": f.key,
                "value": f.value,
                "raw": f.raw,
                "unit": f.unit,
                "status": f.status,
                "note": f.note,
                "evidence": f.evidence,
                "document_revision": f.document_revision,
                "current": f.current,
            }
        )
    return rows


@app.get("/api/tenders/{tid}/search", tags=["analysis"])
def search(tid: str, s: DB, q: Annotated[str, Query(min_length=2, max_length=200)], supplier: str | None = None) -> dict[str, Any]:
    t = get_tender(s, tid)
    ev = evaluate_tender(s, t, with_sensitivity=False)
    ctx = ToolContext(session=s, tender=t, snapshot=snapshot(s, t), evaluation=ev, overrides=Overrides(), run_id=None, actor="search")
    if supplier is not None and supplier not in ctx.snapshot.suppliers:
        raise HTTPException(404, "supplier not found in this tender")
    res = t_search(ctx, SearchArgs(query=q, supplier=supplier, doc_types=None, k=8))
    for r in res["results"]:
        ref = ctx.registry[r["evidence_id"]]
        r["evidence"] = ref.model_dump()
    return res


# Runs ------------------------------------------------------------------------------------------


def _run_summary(r: AnalysisRun) -> dict[str, Any]:
    rec = (r.result or {}).get("recommendation") or {}
    return {
        "id": r.id,
        "status": r.status,
        "mode": r.mode,
        "trigger": r.trigger,
        "tender_version": r.tender_version,
        "stale": r.stale,
        "stale_reason": r.stale_reason,
        "parent_run_id": r.parent_run_id,
        "recommendation_hash": r.recommendation_hash,
        "recommendation": rec,
        "created_by": r.created_by,
        "created_at": r.created_at,
        "finished_at": r.finished_at,
        "error": r.error,
    }


def _run(s: Session, tid: str, rid: str, lock: bool = False) -> AnalysisRun:
    r = s.get(AnalysisRun, rid, with_for_update=lock)
    if r is None or r.tender_id != tid:
        raise NotFound("run not found in this tender")
    return r


class RunIn(BaseModel):
    pause_before_investigation: bool = False
    question: str | None = Field(default=None, min_length=5, max_length=500)


@app.get("/api/tenders/{tid}/runs", tags=["runs"])
def list_runs(tid: str, s: DB) -> list[dict[str, Any]]:
    get_tender(s, tid)
    return [_run_summary(r) for r in s.scalars(select(AnalysisRun).where(AnalysisRun.tender_id == tid).order_by(AnalysisRun.created_at.desc()))]


@app.post("/api/tenders/{tid}/runs", tags=["runs"], status_code=201)
def create_run(tid: str, body: RunIn, user: User) -> dict[str, Any]:
    require_submit(user)
    with session_scope() as s:
        get_tender(s, tid)
    question = body.question.strip() if body.question else None
    rid = graph.start_run(tid, user.username, pause_before_investigation=body.pause_before_investigation or None, question=question)
    with session_scope() as s:
        return _run_summary(_run(s, tid, rid))


@app.get("/api/tenders/{tid}/runs/{rid}", tags=["runs"])
def run_detail(tid: str, rid: str, s: DB) -> dict[str, Any]:
    r = _run(s, tid, rid)
    steps = s.scalars(select(InvestigationStep).where(InvestigationStep.run_id == rid).order_by(InvestigationStep.seq))
    pending = graph.pending_interrupt(rid) if r.status in ("awaiting_approval", "paused") else None
    approval = s.scalar(select(Approval).where(Approval.run_id == rid))
    return {
        **_run_summary(r),
        "result": r.result,
        "comparison": r.comparison,
        "pending_interrupt": pending,
        "approval": {
            "reviewer": approval.reviewer,
            "role": approval.role,
            "decision": approval.decision,
            "comment": approval.comment,
            "decided_at": approval.decided_at,
            "tender_version": approval.tender_version,
            "recommendation_hash": approval.recommendation_hash,
        }
        if approval
        else None,
        "steps": [
            {
                "seq": x.seq,
                "node": x.node,
                "kind": x.kind,
                "name": x.name,
                "arguments": x.arguments,
                "outcome": x.outcome,
                "status": x.status,
                "latency_ms": x.latency_ms,
                "created_at": x.created_at,
            }
            for x in steps
        ],
    }


class ResumeIn(BaseModel):
    confirm_paid: bool = False
    paid_max_usd: Decimal | None = Field(default=None, gt=0, le=4)
    skip_investigation: bool = False


@app.post("/api/tenders/{tid}/runs/{rid}/resume", tags=["runs"])
def resume(tid: str, rid: str, body: ResumeIn, user: User) -> dict[str, Any]:
    require_submit(user)
    with session_scope() as s:
        r = _run(s, tid, rid, lock=True)
        if r.status != "paused":
            raise HTTPException(409, f"run is {r.status}, not paused")
        r.status = "resuming"
        if r.stale:
            raise HTTPException(409, "run is stale; start a new run")
        value: dict[str, Any] = {"actor": user.username, "skip_investigation": body.skip_investigation}
        if r.mode == "live" and not body.skip_investigation:
            if not (body.confirm_paid and body.paid_max_usd):
                raise HTTPException(422, "live investigation needs confirm_paid=true and paid_max_usd")
            value["paid_max_usd"] = str(body.paid_max_usd)
            audit(s, tid, user.username, "run.paid_authorised", run=rid, max_usd=str(body.paid_max_usd))
    graph.resume_run(rid, value)
    with session_scope() as s:
        return _run_summary(_run(s, tid, rid))


@app.post("/api/tenders/{tid}/runs/{rid}/pause", tags=["runs"])
def pause(tid: str, rid: str, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    r = _run(s, tid, rid)
    if r.status not in ("queued", "running"):
        raise HTTPException(409, f"run is {r.status}; only queued or running runs can be paused")
    r.pause_requested = True
    return {"pause_requested": True}


@app.post("/api/tenders/{tid}/runs/{rid}/decision", tags=["runs"])
def decide(tid: str, rid: str, body: DecisionRequest, user: User) -> dict[str, Any]:
    with session_scope() as s:
        t = get_tender(s, tid, lock=True)
        r = _run(s, tid, rid, lock=True)
        prior = s.scalar(select(Approval).where(Approval.run_id == rid))
        # A decision already recorded whose workflow step failed can be re-sent by the same reviewer
        # to finish the run; anything else is validated as a new decision.
        retry = prior is not None and prior.reviewer == user.username and prior.decision == body.decision and r.status == "failed"
        if not retry:
            record_decision(s, t, r, user, body)
    if retry and (graph.pending_interrupt(rid) or {}).get("type") != "approval":
        raise HTTPException(409, "the run is no longer waiting for this decision")
    graph.resume_run(rid, {"decision": body.decision, "reviewer": user.username})
    with session_scope() as s:
        return _run_summary(_run(s, tid, rid))


@app.post("/api/tenders/{tid}/runs/{rid}/restart", tags=["runs"], status_code=201)
def restart(tid: str, rid: str, user: User) -> dict[str, Any]:
    require_submit(user)
    with session_scope() as s:
        old = _run(s, tid, rid)
        parent = old.parent_run_id
    new = graph.start_run(tid, user.username, trigger="restart", parent_run_id=parent)
    with session_scope() as s:
        return _run_summary(_run(s, tid, new))


@app.post("/api/tenders/{tid}/amendments", tags=["runs"], status_code=201)
def amendment(tid: str, user: User, file: UploadFile = File(...), supplier_name: str = Form(..., min_length=1, max_length=200)) -> dict[str, Any]:
    """Ingests a revised bidder document, supersedes the previous revision, invalidates stale results
    and starts a reanalysis targeted at that bidder. The new run needs a fresh approval."""
    require_submit(user)
    limit = get_settings().max_upload_bytes
    data = file.file.read(limit + 1)
    with session_scope() as s:
        t = get_tender(s, tid, lock=True)
        if s.scalar(select(Supplier).where(Supplier.tender_id == tid, Supplier.name == supplier_name)) is None:
            raise HTTPException(422, "amendments must name an existing bidder")
        sup = ensure_supplier(s, tid, supplier_name)
        r = add_document(s, t, check_file(file.filename or "amendment", data, limit), sup, user.username)
        if r.duplicate:
            raise HTTPException(409, "this file was already uploaded")
        parent = s.scalar(select(AnalysisRun).where(AnalysisRun.tender_id == tid, AnalysisRun.result.is_not(None)).order_by(AnalysisRun.created_at.desc()))
        parent_id = parent.id if parent else None
        doc = _doc_out(r.document, _sup_names(s, tid))
    rid = graph.start_run(tid, user.username, trigger="amendment", changed_suppliers=[supplier_name], parent_run_id=parent_id)
    with session_scope() as s:
        return {"document": doc, "run": _run_summary(_run(s, tid, rid))}


# Clarifications, approvals, audit ---------------------------------------------------------------


@app.get("/api/tenders/{tid}/clarifications", tags=["clarifications"])
def list_clarifications(tid: str, s: DB) -> list[dict[str, Any]]:
    get_tender(s, tid)
    sup = _sup_names(s, tid)
    return [
        {
            "id": c.id,
            "supplier": sup.get(c.supplier_id or ""),
            "requirement_id": c.requirement_id,
            "subject": c.subject,
            "question": c.question,
            "evidence": c.evidence,
            "status": c.status,
            "drafted_by": c.drafted_by,
            "run_id": c.run_id,
            "created_at": c.created_at,
        }
        for c in s.scalars(select(Clarification).where(Clarification.tender_id == tid).order_by(Clarification.created_at))
    ]


class ClarificationUpdate(BaseModel):
    status: Literal["draft", "marked_sent", "answered", "withdrawn"] | None = None
    question: str | None = Field(default=None, min_length=10, max_length=2000)


@app.patch("/api/tenders/{tid}/clarifications/{cid}", tags=["clarifications"])
def update_clarification(tid: str, cid: str, body: ClarificationUpdate, s: DB, user: User) -> dict[str, Any]:
    require_submit(user)
    c = s.get(Clarification, cid)
    if c is None or c.tender_id != tid:
        raise NotFound("clarification not found in this tender")
    if body.question is not None:
        c.question = body.question
    if body.status is not None:
        c.status = body.status
    audit(s, tid, user.username, "clarification.updated", clarification=cid, status=c.status)
    return {"id": c.id, "status": c.status, "note": "The application does not send messages. 'marked_sent' records that the buyer sent it outside the system."}


@app.get("/api/tenders/{tid}/approvals", tags=["runs"])
def list_approvals(tid: str, s: DB) -> list[dict[str, Any]]:
    get_tender(s, tid)
    return [
        {
            "run_id": a.run_id,
            "reviewer": a.reviewer,
            "role": a.role,
            "decision": a.decision,
            "comment": a.comment,
            "tender_version": a.tender_version,
            "recommendation_hash": a.recommendation_hash,
            "authority_limit": str(a.authority_limit) if a.authority_limit else None,
            "decided_at": a.decided_at,
        }
        for a in s.scalars(select(Approval).where(Approval.tender_id == tid).order_by(Approval.decided_at.desc()))
    ]


@app.get("/api/tenders/{tid}/audit", tags=["runs"])
def audit_log(tid: str, s: DB) -> list[dict[str, Any]]:
    get_tender(s, tid)
    return [
        {"actor": e.actor, "action": e.action, "detail": e.detail, "created_at": e.created_at}
        for e in s.scalars(select(AuditEvent).where(AuditEvent.tender_id == tid).order_by(AuditEvent.id.desc()).limit(300))
    ]


# Exports ---------------------------------------------------------------------------------------


def _export_source(s: Session, t: Tender, run_id: str | None) -> tuple[Any, dict[str, Any]]:
    from .evaluation.engine import Evaluation

    if run_id:
        r = _run(s, t.id, run_id)
        if not r.result:
            raise HTTPException(409, "run has no result yet")
        return Evaluation.model_validate(r.result["evaluation"]), {
            "version": r.tender_version,
            "mode": r.mode,
            "run_id": r.id,
            "hash": r.recommendation_hash,
            "stale": r.stale,
        }
    ev = evaluate_tender(s, t)
    return ev, {"version": t.version, "mode": "deterministic evaluation", "run_id": None, "hash": recommendation_hash(t, ev)}


@app.get("/api/tenders/{tid}/export.pdf", tags=["exports"])
def export_pdf(tid: str, s: DB, run_id: str | None = None) -> Response:
    t = get_tender(s, tid)
    ev, meta = _export_source(s, t, run_id)
    return Response(
        executive_pdf(ev, meta), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="tender-{t.ref or t.id}-summary.pdf"'}
    )


@app.get("/api/tenders/{tid}/export.xlsx", tags=["exports"])
def export_xlsx(tid: str, s: DB, run_id: str | None = None) -> Response:
    t = get_tender(s, tid)
    ev, meta = _export_source(s, t, run_id)
    return Response(
        comparison_xlsx(ev, meta), media_type=MEDIA[".xlsx"], headers={"Content-Disposition": f'attachment; filename="tender-{t.ref or t.id}-comparison.xlsx"'}
    )


# Evaluation results ------------------------------------------------------------------------------


@app.get("/api/evaluations", tags=["evaluation"])
def eval_results() -> dict[str, Any]:
    from .settings import REPO_DIR

    out: dict[str, Any] = {}
    root = REPO_DIR / "eval" / "results"
    for mode in ("deterministic", "mock", "live"):
        p = root / f"{mode}.json"
        out[mode] = (
            json.loads(p.read_text())
            if p.exists()
            else {"status": "pending", "note": "not run" if mode != "live" else "pending explicit approval of a paid run"}
        )
    return out
