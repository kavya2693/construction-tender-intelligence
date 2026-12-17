import json
from typing import Any

import pytest

from tender_intelligence.db.models import AnalysisRun, Tender
from tender_intelligence.db.session import session_scope
from tender_intelligence.investigation import InvestigationResult, _compact, _fit_context, _validate, investigate_model
from tender_intelligence.llm.gateway import CallRecord, Gateway
from tender_intelligence.llm.providers import MockProvider
from tender_intelligence.services import evaluate_tender, overrides_for, snapshot
from tender_intelligence.tools import ToolContext, ToolError, run_tool


def _ctx(s: Any, tid: str, question: str | None = None) -> ToolContext:
    t = s.get(Tender, tid)
    run = AnalysisRun(tender_id=t.id, tender_version=t.version, trigger="test", mode="mock", status="evaluation", created_by="test")
    s.add(run)
    s.flush()
    return ToolContext(
        session=s,
        tender=t,
        snapshot=snapshot(s, t),
        evaluation=evaluate_tender(s, t),
        overrides=overrides_for(s, t),
        run_id=run.id,
        question=question,
    )


def _result(**over: Any) -> InvestigationResult:
    base: dict[str, Any] = {
        "answer": None,
        "issues": [],
        "figures": [],
        "eligible_bidders": None,
        "action": "no_action_needed",
        "escalation_reason": None,
        "explanation": "x",
    }
    return InvestigationResult.model_validate(base | over)


def _issue(supplier: str, rid: str | None, status: str, clarification_id: str | None = None) -> dict[str, Any]:
    return {
        "supplier": supplier,
        "requirement_id": rid,
        "status": status,
        "conclusion": "cannot_determine",
        "summary": "s",
        "evidence_ids": [],
        "uncertainty": "high",
        "missing_facts": [],
        "clarification_id": clarification_id,
    }


def test_open_issues_carry_gap_type(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid)
        issues = run_tool(ctx, "list_open_issues", {}, 8)["issues"]
        assert issues
        assert all(i["gap"] for i in issues)
        s.rollback()


def test_unresolved_issue_needs_a_stored_draft(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid)
        issue = next(i for i in run_tool(ctx, "list_open_issues", {}, 8)["issues"] if i.get("requirement_id"))
        sup, rid = issue["supplier"], issue["requirement_id"]
        errors = _validate(_result(issues=[_issue(sup, rid, "unresolved")]), ctx)
        assert any("no stored clarification draft" in e for e in errors)
        d = run_tool(
            ctx,
            "draft_clarification",
            {"supplier": sup, "requirement_id": rid, "question": "Please confirm the missing item in writing.", "evidence_ids": issue["evidence_ids"][:1]},
            8,
        )
        assert _validate(_result(issues=[_issue(sup, rid, "unresolved", d["clarification_id"])], action="draft_clarifications"), ctx) == []
        other = next(r.id for r in ctx.evaluation.supplier(sup).requirements if r.id != rid)
        assert any("is not a draft to" in e for e in _validate(_result(issues=[_issue(sup, other, "unresolved", d["clarification_id"])]), ctx))
        s.rollback()


def test_question_requires_an_answer_and_drafts_require_a_draft(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid, question="What is the warranty period offered?")
        errors = _validate(_result(action="draft_clarifications"), ctx)
        assert any("give an answer" in e for e in errors)
        assert any("no draft was stored" in e for e in errors)
        s.rollback()


def test_search_is_bounded_and_repeats_come_back_as_references(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid)
        with pytest.raises(ToolError):
            run_tool(ctx, "search_documents", {"query": "installation price", "supplier": None, "doc_types": None, "k": 8}, 8)
        first = run_tool(ctx, "search_documents", {"query": "installation price", "supplier": None, "doc_types": None, "k": 5}, 8)["results"]
        assert 0 < len(first) <= 5
        assert all("excerpt" in r for r in first)
        again = run_tool(ctx, "search_documents", {"query": "installation lump sum price", "supplier": None, "doc_types": None, "k": 5}, 8)["results"]
        repeated = [r for r in again if r["evidence_id"] in {x["evidence_id"] for x in first}]
        assert repeated and all(r.get("shown_earlier") and "excerpt" not in r for r in repeated)
        eid = first[0]["evidence_id"]
        assert "passage" in run_tool(ctx, "read_passage", {"evidence_id": eid}, 8)
        assert run_tool(ctx, "read_passage", {"evidence_id": eid}, 8).get("already_read") is True
        s.rollback()


def test_calls_beyond_the_budget_are_refused(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid)
        run_tool(ctx, "list_open_issues", {}, 2)
        run_tool(ctx, "list_open_issues", {}, 2)
        with pytest.raises(ToolError, match="limit reached"):
            run_tool(ctx, "list_open_issues", {}, 2)
        s.rollback()


def test_tool_results_report_remaining_calls(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid)
        seen: list[list[dict[str, Any]]] = []

        class Recording(MockProvider):
            def create(self, **kw: Any) -> Any:
                seen.append(list(kw["input_items"]))
                return super().create(**kw)

        gw = Gateway(provider=Recording("default"), mode="mock")
        out = investigate_model(ctx, gw, None, lambda *a: None, cache_scope="test-budget")
        s.rollback()
    assert out["status"] == "complete", out.get("stop_reason")
    outputs = [json.loads(i["output"]) for i in seen[-1] if i.get("type") == "function_call_output"]
    assert [o["_tool_calls_left"] for o in outputs] == sorted((o["_tool_calls_left"] for o in outputs), reverse=True)
    assert outputs[-1]["_tool_calls_left"] == 8 - len(outputs)


def test_compaction_keeps_ids_and_brings_estimate_under_threshold() -> None:
    big = json.dumps({"results": [{"evidence_id": f"E{i:08x}", "location": f"quote.pdf p{i}", "excerpt": "x" * 280} for i in range(5)], "note": "n"})
    summary = json.loads(_compact(big))
    assert summary["earlier_result_summarised"] is True
    assert [r["evidence_id"] for r in summary["results"]] == [f"E{i:08x}" for i in range(5)]
    items: list[dict[str, Any]] = [{"role": "user", "content": "task"}]
    items += [{"type": "function_call_output", "call_id": f"c{i}", "output": big} for i in range(6)]
    items.append({"type": "function_call_output", "call_id": "latest", "output": big})
    logged: list[Any] = []

    def estimate() -> int:
        return len(json.dumps(items)) // 3

    limit = estimate() // 2
    _fit_context(items, len(items) - 1, estimate, limit, lambda *a: logged.append(a))
    assert estimate() <= limit
    assert items[-1]["output"] == big
    assert logged and logged[0][1] == "context_compacted"


def test_token_estimate_is_calibrated_from_reported_usage() -> None:
    gw = Gateway(provider=MockProvider("default"), mode="mock")
    assert gw.token_ratio() == 1.0
    gw.records.append(CallRecord("openai", "m", "completed", 9000, 100, "0", "0", {"input_tokens": 3000}, 1, None))
    assert gw.token_ratio() == pytest.approx(3000 / 9000)
    assert gw._for_limit(9000) == pytest.approx(9000 * (3000 / 9000) * 1.15, abs=1)
    gw.records.append(CallRecord("openai", "m", "completed", 100, 100, "0", "0", {"input_tokens": 500}, 1, None))
    assert gw.token_ratio() == 1.0


def test_compaction_keeps_every_open_issue_and_its_ids() -> None:
    issues = [
        {"supplier": f"B{i}", "requirement_id": f"R-X{i}", "gap": "information_missing", "detail": "long " * 50, "evidence_ids": [f"E{i:08x}"]}
        for i in range(9)
    ]
    out = json.loads(_compact(json.dumps({"issues": issues})))
    assert len(out["issues"]) == 9
    assert [i["evidence_ids"] for i in out["issues"]] == [[f"E{i:08x}"] for i in range(9)]
    assert all("detail" not in i for i in out["issues"])


def test_invented_ids_in_text_and_non_finite_figures_are_rejected(seeded) -> None:
    tid, _, _ = seeded
    with session_scope() as s:
        ctx = _ctx(s, tid, question="Is installation priced?")
        sup = next(iter(ctx.snapshot.suppliers))
        fig = {"supplier": sup, "metric": "acquisition_aed", "value": "NaN", "basis": "submitted", "evidence_ids": []}
        errors = _validate(_result(answer="See Edeadbeef.", figures=[fig], action="answer_question"), ctx)
        assert any("unsupported citation Edeadbeef" in e for e in errors)
        assert any("is not a number" in e for e in errors)
        esc = _issue(sup, None, "escalate")
        assert any("escalation_reason" in e for e in _validate(_result(issues=[esc], answer="a", action="answer_question"), ctx))
        s.rollback()
