"""Analysis workflow as a LangGraph state machine with durable Postgres checkpoints.

The supervisor routes between specialist nodes. Extraction, technical compliance, commercial
evaluation, contract risk, clarification and recommendation are ordinary deterministic functions.
Only the investigation node may use a model, and only when the mode allows it. Approval is an
interrupt: the graph stops until a human decision is recorded and the run is resumed.
"""

from __future__ import annotations

import datetime as dt
import operator
import threading
import time
from decimal import Decimal
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.models import AnalysisRun, Clarification, InvestigationStep, Supplier, Tender
from .db.session import session_scope
from .evaluation.engine import Evaluation, compare
from .investigation import QUESTIONS, investigate_model, investigate_rules
from .llm.gateway import Gateway, PaidAuthorization
from .services import audit, evaluate_tender, get_tender, overrides_for, persist_facts, recommendation_hash, snapshot
from .settings import get_settings
from .tools import ToolContext, evidence_id


class RunState(TypedDict, total=False):
    tender_id: str
    run_id: str
    tender_version: int
    mode: str
    trigger: str
    changed_suppliers: list[str]
    question: str | None
    pause_before_investigation: bool
    paid_max_usd: str | None
    paid_granted_by: str | None
    fresh_calls: bool
    status: str
    open_issues: int
    investigated: bool
    investigation: dict[str, Any]
    recommendation_hash: str
    decision: dict[str, Any]
    log: Annotated[list[dict[str, Any]], operator.add]


_eval_cache: dict[tuple[str, int, str], Evaluation] = {}


def _evaluation(s: Session, t: Tender) -> Evaluation:
    o = overrides_for(s, t)
    key = (t.id, t.version, o.model_dump_json())
    if key not in _eval_cache:
        for k in [k for k in _eval_cache if k[0] == t.id]:
            del _eval_cache[k]
        _eval_cache[key] = evaluate_tender(s, t)
    return _eval_cache[key]


class StaleRun(RuntimeError):
    pass


def _load(s: Session, state: RunState) -> tuple[Tender, AnalysisRun]:
    t = get_tender(s, state["tender_id"])
    run = s.get(AnalysisRun, state["run_id"])
    if run is None:
        raise RuntimeError("run missing")
    if t.version != state["tender_version"]:
        run.status = "stale"
        run.stale = True
        run.stale_reason = run.stale_reason or f"tender moved to version {t.version} during the run"
        raise StaleRun(run.stale_reason)
    return t, run


def _step(
    s: Session, run_id: str, node: str, kind: str, name: str, args: dict[str, Any] | None, outcome: dict[str, Any] | None, status: str, ms: int | None
) -> None:
    seq = (s.scalar(select(func.max(InvestigationStep.seq)).where(InvestigationStep.run_id == run_id)) or 0) + 1
    s.add(InvestigationStep(run_id=run_id, seq=seq, node=node, kind=kind, name=name, arguments=args, outcome=outcome, status=status, latency_ms=ms))
    s.flush()


def supervisor(state: RunState) -> dict[str, Any]:
    with session_scope() as s:
        _, run = _load(s, state)
        run.status = "running"
        plan = "targeted reanalysis of " + ", ".join(state.get("changed_suppliers") or []) if state.get("changed_suppliers") else "full analysis"
        _step(s, run.id, "supervisor", "node", "plan", {"trigger": state.get("trigger")}, {"plan": plan, "mode": state["mode"]}, "ok", 0)
    return {"status": "running", "log": [{"node": "supervisor", "plan": plan}]}


def extraction(state: RunState) -> dict[str, Any]:
    t0 = time.monotonic()
    with session_scope() as s:
        t, run = _load(s, state)
        snap = snapshot(s, t)
        changed = set(state.get("changed_suppliers") or [])
        n = persist_facts(s, t, snap, only_suppliers=changed or None)
        out = {
            "documents": len(snap.docs),
            "facts_written": n,
            "re_extracted": sorted(changed) or "all suppliers",
            "findings": len(snap.findings),
            "unknown_parameters": snap.profile.unknown_fields(),
        }
        _step(s, run.id, "extraction", "node", "extract_facts", None, out, "ok", int((time.monotonic() - t0) * 1000))
    return {"log": [{"node": "extraction", **out}]}


def _specialist(name: str, summarise: Any) -> Any:
    def node(state: RunState) -> dict[str, Any]:
        t0 = time.monotonic()
        with session_scope() as s:
            t, run = _load(s, state)
            ev = _evaluation(s, t)
            out = summarise(ev)
            _step(s, run.id, name, "node", name, None, out, "ok", int((time.monotonic() - t0) * 1000))
        return {"log": [{"node": name, **out}]}

    return node


def _tech(ev: Evaluation) -> dict[str, Any]:
    return {
        s.supplier: {r.id: r.state for r in s.requirements if r.id.startswith(("R-LOAD", "R-SPEED", "R-CAP", "R-EFF", "R-FIRE", "R-REFR", "R-AIR"))}
        for s in ev.suppliers
    }


def _commercial(ev: Evaluation) -> dict[str, Any]:
    return {
        s.supplier: {
            "acquisition": str(s.costs.acquisition) if s.costs.acquisition is not None else s.costs.acquisition_state,
            "ownership_5y": str(s.costs.ownership) if s.costs.ownership is not None else s.costs.ownership_state,
            "budget": next((r.state for r in s.requirements if r.id == "R-BUDGET"), None),
            "findings": sorted({f.type for f in s.costs.findings}),
        }
        for s in ev.suppliers
    }


def _contract(ev: Evaluation) -> dict[str, Any]:
    out = {}
    for s in ev.suppliers:
        risk = next((sc for sc in s.scores if sc.criterion == "contract_risk"), None)
        out[s.supplier] = {
            "warranty": next((r.state for r in s.requirements if r.id == "R-WARRANTY"), None),
            "risk_score": str(risk.low) if risk else None,
            "basis": risk.basis if risk else None,
        }
    return out


def review(state: RunState) -> dict[str, Any]:
    with session_scope() as s:
        t, run = _load(s, state)
        ev = _evaluation(s, t)
        scope = set(state.get("changed_suppliers") or []) or None
        n = sum(
            1
            for sup in ev.suppliers
            if scope is None or sup.supplier in scope
            for r in sup.requirements
            if r.kind == "mandatory" and r.state in ("unknown", "conflicting")
        )
        _step(
            s,
            run.id,
            "supervisor",
            "decision",
            "route",
            None,
            {"open_mandatory_items": n, "next": "investigation" if n and not state.get("investigated") else "clarification"},
            "ok",
            0,
        )
        pause = (state.get("pause_before_investigation") or run.pause_requested) and n and not state.get("investigated")
        if pause:
            run.status = "paused"
    if pause:
        value = interrupt({"type": "pause", "reason": "paused before investigation", "open_mandatory_items": n})
        with session_scope() as s:
            resumed = s.get(AnalysisRun, state["run_id"])
            assert resumed is not None
            resumed.status = "running"
            resumed.pause_requested = False
            _step(s, resumed.id, "supervisor", "decision", "resumed", None, {"by": (value or {}).get("actor")}, "ok", 0)
        upd: dict[str, Any] = {"open_issues": n}
        if isinstance(value, dict) and value.get("paid_max_usd"):
            upd["paid_max_usd"] = value["paid_max_usd"]
            upd["paid_granted_by"] = value.get("actor")
            # Repeated evaluation runs must reach the model rather than replay cached answers.
            upd["fresh_calls"] = bool(value.get("fresh_calls"))
        if isinstance(value, dict) and value.get("skip_investigation"):
            upd["investigated"] = True
        return upd
    return {"open_issues": n}


def route_after_review(state: RunState) -> Literal["investigation", "clarification"]:
    if state.get("open_issues") and not state.get("investigated"):
        return "investigation"
    return "clarification"


def investigation(state: RunState) -> dict[str, Any]:
    with session_scope() as s:
        t, run = _load(s, state)
        ev = _evaluation(s, t)
        ctx = ToolContext(
            session=s,
            tender=t,
            snapshot=snapshot(s, t),
            evaluation=ev,
            overrides=overrides_for(s, t),
            run_id=run.id,
            actor=f"investigation:{state['mode']}",
            allowed_suppliers=set(state.get("changed_suppliers") or []) or None,
            question=state.get("question"),
        )

        def log(kind: str, name: str, args: dict[str, Any] | None, outcome: dict[str, Any] | None, status: str, ms: int | None) -> None:
            _step(s, run.id, "investigation", kind, name, args, outcome, status, ms)

        mode = state["mode"]
        if mode == "offline":
            result = investigate_rules(ctx, log)
        else:
            auth = None
            if mode == "live" and not t.allow_external_processing:
                log("decision", "external_processing_not_allowed", None, {"reason": "this tender is restricted to local processing"}, "refused", None)
                result = {"policy": "model:live", "status": "incomplete", "stop_reason": "tender restricted to local processing"}
            elif mode == "live":
                if not state.get("paid_max_usd"):
                    log("decision", "paid_authorisation_missing", None, {"reason": "live run resumed without a spending authorisation"}, "refused", None)
                    result = {"policy": "model:live", "status": "incomplete", "stop_reason": "no spending authorisation"}
                    auth = None
                else:
                    auth = PaidAuthorization(Decimal(str(state["paid_max_usd"])), state.get("paid_granted_by") or "unknown", "investigation")
            if mode == "mock" or auth is not None:
                gw = Gateway(mode=mode)
                result = investigate_model(
                    ctx, gw, auth, log, cache_scope=f"{t.id}:{t.version}:{ev.fingerprint()}" + (f":{run.id}" if state.get("fresh_calls") else "")
                )
                result["calls_detail"] = [r.__dict__ for r in gw.records]
            if result.get("status") != "complete":
                reason = result.get("stop_reason", result.get("status"))
                log("decision", "fallback", None, {"reason": reason, "policy": "rules"}, "ok", None)
                fb = investigate_rules(ctx, log)
                fb["fallback_after"] = reason
                fb["model_attempt"] = {k: v for k, v in result.items() if k != "calls_detail"}
                fb["calls_detail"] = result.get("calls_detail", [])
                result = fb
        result["question"] = state.get("question")
        audit(
            s,
            t.id,
            f"investigation:{mode}",
            "investigation.completed",
            run=run.id,
            policy=result.get("policy"),
            status=result.get("status"),
            fallback=result.get("fallback_after"),
        )
    return {"investigated": True, "investigation": result, "log": [{"node": "investigation", "policy": result.get("policy"), "status": result.get("status")}]}


def clarification(state: RunState) -> dict[str, Any]:
    created = 0
    with session_scope() as s:
        t, run = _load(s, state)
        ev = _evaluation(s, t)
        sup_ids = {x.name: x.id for x in s.scalars(select(Supplier).where(Supplier.tender_id == t.id))}
        scope = set(state.get("changed_suppliers") or []) or None
        for sup in ev.suppliers:
            if scope is not None and sup.supplier not in scope:
                continue
            for r in sup.requirements:
                # R-BUDGET is derived from priced items; the clarification goes to the missing price instead.
                if r.kind != "mandatory" or r.state not in ("unknown", "conflicting") or r.id == "R-BUDGET":
                    continue
                exists = s.scalar(
                    select(Clarification).where(
                        Clarification.tender_id == t.id,
                        Clarification.supplier_id == sup_ids[sup.supplier],
                        Clarification.requirement_id == r.id,
                        Clarification.status.in_(["draft", "marked_sent"]),
                    )
                )
                if exists is not None:
                    continue
                q = QUESTIONS.get(r.id, f"Please clarify the following item, which is {r.state} in your submission: {r.label}. Provide supporting evidence.")
                s.add(
                    Clarification(
                        tender_id=t.id,
                        supplier_id=sup_ids[sup.supplier],
                        run_id=run.id,
                        requirement_id=r.id,
                        subject=f"{t.ref or 'Tender'} - clarification on {r.id}",
                        question=q,
                        evidence=[e.model_dump() for e in r.evidence[:3]],
                        drafted_by="rules",
                    )
                )
                created += 1
        _step(s, run.id, "clarification", "node", "draft_clarifications", None, {"drafts_created": created}, "ok", 0)
    return {"log": [{"node": "clarification", "drafts_created": created}]}


def recommendation(state: RunState) -> dict[str, Any]:
    with session_scope() as s:
        t, run = _load(s, state)
        ev = _evaluation(s, t)
        h = recommendation_hash(t, ev)
        rec_sup = ev.recommendation.get("supplier")
        rc = ev.supplier(rec_sup).costs if rec_sup else None
        acq = (rc.acquisition if rc.acquisition is not None else rc.acquisition_high) if rc else None
        run.result = {
            "evaluation": ev.model_dump(mode="json"),
            "recommendation": ev.recommendation,
            "recommended_acquisition": str(acq) if acq is not None else None,
            "best_five_year_value": ev.best_five_year_value,
            "investigation": state.get("investigation"),
            "evidence_ids": {evidence_id(e): e.model_dump() for sup in ev.suppliers for r in sup.requirements for e in r.evidence},
        }
        run.recommendation_hash = h
        if run.parent_run_id:
            parent = s.get(AnalysisRun, run.parent_run_id)
            if parent is not None and parent.result:
                run.comparison = compare(Evaluation.model_validate(parent.result["evaluation"]), ev)
        run.status = "awaiting_approval"
        _step(s, run.id, "recommendation", "node", "recommend", None, {"status": ev.recommendation["status"], "supplier": rec_sup, "hash": h[:12]}, "ok", 0)
    return {"recommendation_hash": h, "status": "awaiting_approval", "log": [{"node": "recommendation", "status": ev.recommendation["status"]}]}


def approval(state: RunState) -> dict[str, Any]:
    decision = interrupt({"type": "approval", "recommendation_hash": state["recommendation_hash"], "tender_version": state["tender_version"]})
    status = {"approve": "approved", "reject": "rejected", "request_clarification": "clarification_requested"}[decision["decision"]]
    with session_scope() as s:
        run = s.get(AnalysisRun, state["run_id"])
        assert run is not None
        run.status = status
        run.finished_at = dt.datetime.now(dt.UTC)
        _step(s, run.id, "approval", "decision", decision["decision"], {"reviewer": decision.get("reviewer")}, {"status": status}, "ok", 0)
    return {"decision": decision, "status": status, "log": [{"node": "approval", "decision": decision["decision"]}]}


def build_graph() -> StateGraph[RunState]:
    g = StateGraph(RunState)
    g.add_node("supervisor", supervisor)
    g.add_node("extraction", extraction)
    g.add_node("technical", _specialist("technical", _tech))
    g.add_node("commercial", _specialist("commercial", _commercial))
    g.add_node("contract_risk", _specialist("contract_risk", _contract))
    g.add_node("review", review)
    g.add_node("investigation", investigation)
    g.add_node("clarification", clarification)
    g.add_node("recommendation", recommendation)
    g.add_node("approval", approval)
    g.add_edge(START, "supervisor")
    g.add_edge("supervisor", "extraction")
    g.add_edge("extraction", "technical")
    g.add_edge("technical", "commercial")
    g.add_edge("commercial", "contract_risk")
    g.add_edge("contract_risk", "review")
    g.add_conditional_edges("review", route_after_review)
    g.add_edge("investigation", "review")
    g.add_edge("clarification", "recommendation")
    g.add_edge("recommendation", "approval")
    g.add_edge("approval", END)
    return g


_pool: ConnectionPool | None = None
_compiled: Any = None
_lock = threading.Lock()


def checkpointer() -> PostgresSaver:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            get_settings().psycopg_url, min_size=1, max_size=5, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}, open=True
        )
    return PostgresSaver(_pool)  # type: ignore[arg-type]


def setup_checkpointer() -> None:
    checkpointer().setup()


def compiled() -> Any:
    global _compiled
    with _lock:
        if _compiled is None:
            _compiled = build_graph().compile(checkpointer=checkpointer())
    return _compiled


def reset_graph() -> None:
    global _compiled, _pool
    _compiled = None
    if _pool is not None:
        _pool.close()
        _pool = None
    _eval_cache.clear()


def _invoke(run_id: str, payload: Any) -> None:
    try:
        compiled().invoke(payload, {"configurable": {"thread_id": run_id}})
    except StaleRun as e:
        with session_scope() as s:
            run = s.get(AnalysisRun, run_id)
            if run is not None:
                run.status = "stale"
                run.stale = True
                run.stale_reason = run.stale_reason or str(e)
    except Exception as e:
        with session_scope() as s:
            run = s.get(AnalysisRun, run_id)
            if run is not None:
                run.status = "failed"
                run.error = f"{type(e).__name__}: {str(e)[:500]}"
        raise


def start_run(
    tender_id: str,
    actor: str,
    trigger: str = "manual",
    changed_suppliers: list[str] | None = None,
    parent_run_id: str | None = None,
    pause_before_investigation: bool | None = None,
    mode: str | None = None,
    question: str | None = None,
) -> str:
    settings = get_settings()
    mode = mode or settings.app_mode
    if mode == "live" and pause_before_investigation is None:
        pause_before_investigation = True  # a paid investigation always needs an explicit go-ahead
    with session_scope() as s:
        t = get_tender(s, tender_id)
        run = AnalysisRun(tender_id=t.id, tender_version=t.version, parent_run_id=parent_run_id, trigger=trigger, mode=mode, status="queued", created_by=actor)
        s.add(run)
        s.flush()
        audit(s, t.id, actor, "run.started", run=run.id, trigger=trigger, mode=mode)
        state: RunState = {
            "tender_id": t.id,
            "run_id": run.id,
            "tender_version": t.version,
            "mode": mode,
            "trigger": trigger,
            "changed_suppliers": changed_suppliers or [],
            "question": question,
            "pause_before_investigation": bool(pause_before_investigation),
            "log": [],
        }
        run_id = run.id
    _invoke(run_id, state)
    return run_id


def resume_run(run_id: str, value: dict[str, Any]) -> None:
    _invoke(run_id, Command(resume=value))


def pending_interrupt(run_id: str) -> dict[str, Any] | None:
    snap = compiled().get_state({"configurable": {"thread_id": run_id}})
    for task in snap.tasks or []:
        for itr in task.interrupts or []:
            return dict(itr.value)
    return None
