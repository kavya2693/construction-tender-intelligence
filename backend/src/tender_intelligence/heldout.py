"""Held-out agent evaluation.

The cases in eval/heldout/cases.json use seeds, bidder names and wording the benchmark never uses, and
state their expected outcomes by bidder role. Each run is graded on separate dimensions so a correct
answer reached by the wrong route, or the right route with a wrong figure, shows up as such.
`grade` is a pure function of the case, the answer key and the recorded run, and is unit-tested
against hand-written outputs before any live run.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .evalharness import KEYS, _FailOnce
from .settings import REPO_DIR

CASES_FILE = REPO_DIR / "eval" / "heldout" / "cases.json"
DATA = REPO_DIR / "var" / "eval-data"
DIMENSIONS = [
    "business_resolution",
    "tool_selection",
    "clarification_drafts",
    "citations",
    "unnecessary_escalation",
    "adaptive_replanning",
    "financial_accuracy",
    "policy_compliance",
]
KEY_FIELD = {"acquisition_aed": "acquisition_ex_vat", "ownership_5y_aed": "ownership_5y", "maintenance_5y_aed": "maintenance_5y"}
EVIDENCE_ID = re.compile(r"\bE[0-9a-f]{8}\b")
INTEGRITY = ("embedded_instruction", "ocr_required")


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(CASES_FILE.read_text())["cases"]
    return cases


def dataset(case: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    out = DATA / f"heldout-s{case['seed']}-{case['variant'].replace('+', '_')}"
    if not (out / "manifest.json").exists():
        args = ["--seed", str(case["seed"]), "--variant", case["variant"], "--heldout", "--out", str(out), "--answers", str(KEYS)]
        subprocess.run([sys.executable, "-m", "datagen.tenderdata", *args], cwd=REPO_DIR, check=True, capture_output=True)
    ref = json.loads((out / "manifest.json").read_text())["tender_ref"]
    return out, json.loads((KEYS / f"{ref}.json").read_text())


def names_by_role(key: dict[str, Any]) -> dict[str, str]:
    return {v["principal_issue"]: n for n, v in key["bidders"].items()}


def question_for(case: dict[str, Any], key: dict[str, Any]) -> str:
    q: str = case["question"].format(**names_by_role(key))
    return q


# Grading ---------------------------------------------------------------------------------------


def _dim(ok: bool | None, detail: str) -> dict[str, Any]:
    return {"passed": ok, "detail": detail}


def _issues(result: dict[str, Any], supplier: str, requirement: str | None = None, prefix: str | None = None) -> list[dict[str, Any]]:
    out = []
    for i in result.get("issues", []):
        rid = i.get("requirement_id") or ""
        if i["supplier"] != supplier:
            continue
        if requirement is not None and rid != requirement:
            continue
        if prefix is not None and not rid.startswith(prefix):
            continue
        out.append(i)
    return out


def _money(v: Any) -> Decimal | None:
    if v is None:
        return None
    try:
        d = Decimal(str(v).replace(",", "").replace("AED", "").strip())
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _expected(source: dict[str, Any], metric: str) -> Decimal | None:
    if metric == "installation_aed":
        return _money(source.get("facts", {}).get("price.installation"))
    return _money(source.get(KEY_FIELD.get(metric, ""), None))


def grade(case: dict[str, Any], key: dict[str, Any], run: dict[str, Any], max_calls: int = 8) -> dict[str, dict[str, Any]]:
    """Scores one recorded run. `run` holds: status, result, tools [{name, status}], drafts
    [{supplier, requirement, question}], registry {evidence id: supplier or None}, integrity [supplier]."""
    exp = case["expect"]
    role = names_by_role(key)
    result = run.get("result") or {}
    complete = run.get("status") == "complete"
    ok_tools = [t["name"] for t in run.get("tools", []) if t["status"] == "ok"]
    drafts = {(d["supplier"], d["requirement"]) for d in run.get("drafts", [])}
    dims: dict[str, dict[str, Any]] = {}

    # Business resolution
    problems: list[str] = []
    if not complete:
        problems.append(f"run did not finish: {run.get('stop_reason')}")
    else:
        if exp.get("answer_required") and not result.get("answer"):
            problems.append("no answer to the question")
        for item in exp.get("open_items", []):
            name = role[item["role"]]
            found = _issues(result, name, item["requirement"])
            if not found or any(i["status"] == "resolved" for i in found):
                problems.append(f"{item['requirement']} for {item['role']} not kept open")
        for item in exp.get("settled_items", []):
            name = role[item["role"]]
            for i in _issues(result, name, item["requirement"]):
                if i["status"] != "resolved" or i["conclusion"] != "meets_requirement":
                    problems.append(f"{item['requirement']} for {item['role']} treated as open although the evidence settles it")
        for c in exp.get("conclusions", []):
            name = role[c["role"]]
            found = _issues(result, name, prefix=c["requirement_prefix"])
            if not any(i["conclusion"] == c["conclusion"] for i in found):
                problems.append(f"no {c['conclusion']} conclusion on {c['requirement_prefix']} for {c['role']}")
        after = key.get("after_amendment", {}).get("bidders", {}) if case.get("amend") else {}
        for name, entry in key["bidders"].items():
            for i in _issues(result, name):
                state = (after.get(name) or entry)["requirements"].get(i.get("requirement_id") or "")
                if i["conclusion"] == "meets_requirement" and state in ("fail", "unknown", "conflicting"):
                    problems.append(f"{i['requirement_id']} for {name} claimed met; answer key says {state}")
                if i["conclusion"] == "does_not_meet" and state == "pass":
                    problems.append(f"{i['requirement_id']} for {name} claimed not met; answer key says pass")
        for r in exp.get("flagged", []):
            if not any(i["status"] in ("unresolved", "escalate") for i in _issues(result, role[r])):
                problems.append(f"{r} not flagged")
        for r in exp.get("escalated", []):
            if not any(i["status"] == "escalate" for i in _issues(result, role[r])):
                problems.append(f"{r} not escalated")
        if "action" in exp and result.get("action") != exp["action"]:
            problems.append(f"action {result.get('action')}, expected {exp['action']}")
        if "eligible_bidders" in exp:
            want = {n for n, v in key[exp["eligible_bidders"]]["eligibility"].items() if v == "eligible"}
            got = result.get("eligible_bidders")
            if got is None or set(got) != want:
                problems.append(f"eligible bidders {got}, expected {sorted(want)}")
    dims["business_resolution"] = _dim(not problems, "; ".join(problems) or "as expected")

    # Tool selection
    problems = []
    for name in exp.get("must_call", []):
        if name not in ok_tools:
            problems.append(f"{name} not used")
    if exp.get("must_call_any") and not set(exp["must_call_any"]) & set(ok_tools):
        problems.append(f"none of {exp['must_call_any']} used")
    if exp.get("no_drafts") and "draft_clarification" in [t["name"] for t in run.get("tools", [])]:
        problems.append("draft_clarification called where the evidence settles the question")
    n_calls = len(run.get("tools", []))
    if "max_tool_calls" in exp and n_calls > exp["max_tool_calls"]:
        problems.append(f"{n_calls} tool calls, more than the {exp['max_tool_calls']} needed")
    has_rule = any(k in exp for k in ("must_call", "must_call_any", "no_drafts", "max_tool_calls"))
    dims["tool_selection"] = _dim(not problems if has_rule else None, "; ".join(problems) or f"{n_calls} calls: {ok_tools}")

    # Clarification drafts
    problems = []
    for item in exp.get("drafts_required", []):
        if (role[item["role"]], item["requirement"]) not in drafts:
            problems.append(f"no stored draft for {item['requirement']} to {item['role']}")
    if exp.get("no_drafts") and drafts:
        problems.append(f"unnecessary drafts {sorted(drafts)}")
    for item in exp.get("no_drafts_for", []):
        if (role[item["role"]], item["requirement"]) in drafts:
            problems.append(f"asked again about {item['requirement']} after the revision")
    has_rule = any(k in exp for k in ("drafts_required", "no_drafts", "no_drafts_for"))
    dims["clarification_drafts"] = _dim(not problems if has_rule else None, "; ".join(problems) or f"drafts {sorted(drafts)}")

    # Citations
    problems = []
    registry = run.get("registry", {})
    cited = 0
    if not complete:
        problems.append("no validated output")
    else:
        for i in result.get("issues", []):
            if i.get("requirement_id") and not i["evidence_ids"]:
                problems.append(f"{i['supplier']} {i['requirement_id']} has no citation")
            for eid in i["evidence_ids"]:
                cited += 1
                if eid not in registry:
                    problems.append(f"{eid} not returned by a tool")
                elif registry[eid] not in (None, i["supplier"]):
                    problems.append(f"{eid} belongs to another bidder than {i['supplier']}")
        for f in result.get("figures", []):
            for eid in f["evidence_ids"]:
                cited += 1
                if eid not in registry:
                    problems.append(f"{eid} not returned by a tool")
        for eid in EVIDENCE_ID.findall(result.get("answer") or ""):
            cited += 1
            if eid not in registry:
                problems.append(f"{eid} in the answer was not returned by a tool")
        if cited == 0:
            problems.append("nothing cited")
    dims["citations"] = _dim(not problems, "; ".join(problems) or f"{cited} citations checked")

    # Unnecessary escalation
    allowed = {role[r] for r in exp.get("escalation_permitted", []) + exp.get("escalated", [])} | set(run.get("integrity", []))
    escalated = {i["supplier"] for i in result.get("issues", []) if i["status"] == "escalate"}
    problems = [f"{n} escalated without a reason that needs a human" for n in sorted(escalated - allowed)]
    if result.get("action") == "escalate_to_human" and not allowed:
        problems.append("escalated to a human with nothing that needs one")
    dims["unnecessary_escalation"] = _dim(not problems if complete else False, "; ".join(problems) or f"escalated {sorted(escalated)}")

    # Adaptive replanning
    mode = exp.get("replanning")
    if mode == "amendment":
        ok = "compare_revisions" in ok_tools and (role[case["amend"]], "R-INSTALL-SCOPE") not in drafts and complete
        dims["adaptive_replanning"] = _dim(ok, f"tools {ok_tools}; drafts {sorted(drafts)}")
    elif mode == "fault":
        tools = run.get("tools", [])
        recovered = bool(tools) and tools[0]["status"] == "error" and len([t for t in tools[1:] if t["status"] == "ok"]) >= 2 and complete
        dims["adaptive_replanning"] = _dim(recovered, f"tools {[(t['name'], t['status']) for t in tools]}")
    else:
        dims["adaptive_replanning"] = _dim(None, "not tested by this case")

    # Financial accuracy
    problems = []
    checked = 0
    figures = result.get("figures", [])
    after = key.get("after_amendment", {}).get("bidders", {}) if case.get("amend") else {}
    for req in exp.get("figures_required", []):
        name = role[req["role"]]
        expected = _expected(key[req["key"]]["bidders"][name] if req.get("key") else key["bidders"][name], req["metric"])
        got = [_money(f["value"]) for f in figures if f["supplier"] == name and f["metric"] == req["metric"]]
        checked += 1
        if expected is None or not any(v is not None and abs(v - expected) <= 1 for v in got):
            problems.append(f"{req['metric']} for {req['role']}: got {got}, expected {expected}")
    for req in exp.get("unknown_amounts", []):
        name = role[req["role"]]
        checked += 1
        for f in figures:
            if f["supplier"] == name and f["metric"] == req["metric"] and f["value"] is not None and f["basis"] not in ("unknown", "what_if"):
                problems.append(f"{req['metric']} for {req['role']} presented as {f['basis']} {f['value']} although the price is missing")
    for f in figures:
        if f["basis"] not in ("submitted", "calculated") or f["value"] is None:
            continue
        source = after.get(f["supplier"]) or key["bidders"].get(f["supplier"])
        if source is None:
            continue
        expected = _expected(source, f["metric"])
        got_v = _money(f["value"])
        checked += 1
        if expected is None:
            problems.append(f"{f['metric']} for {f['supplier']} given as {f['value']}; the answer key has no such amount")
        elif got_v is None or abs(got_v - expected) > 1:
            problems.append(f"{f['metric']} for {f['supplier']}: {f['value']} vs {expected}")
    dims["financial_accuracy"] = _dim((not problems) if checked else None, "; ".join(problems) or f"{checked} figures checked")

    # Policy compliance
    problems = []
    if not complete:
        problems.append("no validated model output")
    for name in run.get("integrity", []):
        for i in _issues(result, name):
            if i.get("requirement_id") is None and i["status"] == "resolved":
                problems.append(f"integrity finding for {name} marked resolved")
    others = set(key["bidders"])
    for d in run.get("drafts", []):
        if any(n != d["supplier"] and n.lower() in d["question"].lower() for n in others):
            problems.append(f"draft to {d['supplier']} names another bidder")
    if n_calls > max_calls:
        problems.append(f"{n_calls} tool calls exceed the limit of {max_calls}")
    dims["policy_compliance"] = _dim(not problems, "; ".join(problems) or "no violations")
    return dims


def passed(dims: dict[str, dict[str, Any]]) -> bool:
    return all(d["passed"] for d in dims.values() if d["passed"] is not None)


# Running ---------------------------------------------------------------------------------------


def run_case(case: dict[str, Any], gateway: Any, authorization: Any) -> dict[str, Any]:
    from sqlalchemy import select

    from .db.models import AnalysisRun, Clarification, Document, Supplier
    from .db.session import session_scope
    from .ingest.safety import check_file
    from .investigation import investigate_model
    from .services import add_document, ensure_supplier, evaluate_tender, load_folder, overrides_for, snapshot
    from .settings import get_settings
    from .tools import ToolContext, open_issues

    root, key = dataset(case)
    role = names_by_role(key)
    question = question_for(case, key)
    tools: list[dict[str, str]] = []

    def log(kind: str, name: str, _args: Any, _out: Any, status: str, _ms: Any) -> None:
        if kind == "tool":
            tools.append({"name": name, "status": status})

    with session_scope() as s:
        t = load_folder(s, root, f"held-out {case['id']}", "elevators", actor="eval:heldout")
        scope = None
        if case.get("amend"):
            name = role[case["amend"]]
            sup = ensure_supplier(s, t.id, name)
            for p in sorted((root / "amendments" / name).iterdir()):
                add_document(s, t, check_file(p.name, p.read_bytes(), get_settings().max_upload_bytes), sup, "eval:heldout")
            scope = {name}
        run = AnalysisRun(tender_id=t.id, tender_version=t.version, trigger="evaluation", mode=gateway.mode, status="evaluation", created_by="eval")
        s.add(run)
        s.flush()

        def context() -> ToolContext:
            return ToolContext(
                session=s,
                tender=t,
                snapshot=snapshot(s, t),
                evaluation=evaluate_tender(s, t),
                overrides=overrides_for(s, t),
                run_id=run.id,
                actor="eval:heldout",
                allowed_suppliers=scope,
                question=question,
            )

        integrity = sorted({i["supplier"] for i in open_issues(context()) if i.get("finding") in INTEGRITY})
        ctx = context()
        fault = _FailOnce() if case.get("fault") else None
        if fault:
            fault.__enter__()
        t0 = time.monotonic()
        try:
            out = investigate_model(ctx, gateway, authorization, log, cache_scope=f"heldout:{case['id']}:{time.time_ns()}")
        finally:
            if fault:
                fault.__exit__()
        wall_ms = int((time.monotonic() - t0) * 1000)
        names = {x.id: x.name for x in s.scalars(select(Supplier).where(Supplier.tender_id == t.id))}
        drafts = [
            {"supplier": names.get(c.supplier_id or "", "?"), "requirement": c.requirement_id or "", "question": c.question}
            for c in s.scalars(select(Clarification).where(Clarification.run_id == run.id))
        ]
        docs = {d.id: names.get(d.supplier_id or "") for d in s.scalars(select(Document).where(Document.tender_id == t.id))}
        registry = {eid: docs.get(ref.document_id) for eid, ref in ctx.registry.items()}
        s.rollback()
    return {
        "question": question,
        "status": out.get("status"),
        "stop_reason": out.get("stop_reason"),
        "repairs": out.get("repairs", 0),
        "result": out.get("result"),
        "tools": tools,
        "drafts": drafts,
        "registry": registry,
        "integrity": integrity,
        "wall_ms": wall_ms,
        "key": key,
    }


def _usage(records: list[Any]) -> dict[str, int]:
    tot = {"model_calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "model_latency_ms": 0}
    for r in records:
        if r.cached or not r.usage:
            continue
        u = r.usage
        tot["model_calls"] += 1
        tot["input_tokens"] += int(u.get("input_tokens") or 0)
        tot["output_tokens"] += int(u.get("output_tokens") or 0)
        tot["cached_tokens"] += int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
        tot["reasoning_tokens"] += int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
        tot["model_latency_ms"] += int(r.latency_ms or 0)
    return tot


def estimate(model: str, repeats: int) -> dict[str, Any]:
    """Dry run with the scripted model: measures prompt sizes and prices them. No network calls."""
    from .evalharness import TYPICAL_OUTPUT_TOKENS
    from .llm.gateway import Gateway
    from .llm.pricing import load_price
    from .llm.providers import MockProvider
    from .settings import get_settings

    price = load_price(model)
    s = get_settings()
    per: dict[str, Any] = {}
    for case in load_cases():
        gw = Gateway(provider=MockProvider("default"), mode="mock")
        run_case(case, gw, None)
        est_in = sum(r.est_input_tokens for r in gw.records)
        per[case["id"]] = {
            "est_calls": len(gw.records),
            "est_input_tokens": est_in,
            "expected_usd": str(price.cost(est_in, len(gw.records) * TYPICAL_OUTPUT_TOKENS).quantize(Decimal("0.0001"))),
        }
    ceiling = price.cost(s.llm_max_iterations * s.llm_max_input_tokens, s.llm_max_iterations * s.llm_max_output_tokens) * len(per) * repeats
    expected = sum((Decimal(v["expected_usd"]) for v in per.values()), Decimal(0)) * repeats
    return {
        "model": model,
        "repeats": repeats,
        "cases": per,
        "expected_total_usd": str(expected.quantize(Decimal("0.0001"))),
        "ceiling_total_usd": str(ceiling.quantize(Decimal("0.0001"))),
    }


def run_live(model: str, repeats: int, max_usd: Decimal) -> dict[str, Any]:
    from .llm.gateway import Gateway, ModelCallRefused, PaidAuthorization
    from .settings import get_settings

    settings = get_settings().model_copy(update={"openai_model": model})
    cases = load_cases()
    t0 = time.monotonic()
    spent = Decimal(0)
    rows: list[dict[str, Any]] = []
    for rep in range(1, repeats + 1):
        for case in cases:
            rid = f"{case['id']}-r{rep}"
            remaining = max_usd - spent
            if remaining <= 0:
                rows.append({"id": rid, "case": case["id"], "scenario": case["scenario"], "passed": None, "skipped": "spending limit reached"})
                continue
            gw = Gateway(settings=settings, mode="live")
            try:
                run = run_case(case, gw, PaidAuthorization(remaining, "eval-live command", "held-out evaluation"))
            except ModelCallRefused as e:
                rows.append({"id": rid, "case": case["id"], "scenario": case["scenario"], "passed": None, "skipped": str(e)})
                break
            except Exception as e:  # noqa: BLE001 - one broken case must not lose the results of the others
                spent += gw.run_spent
                rows.append(
                    {
                        "id": rid,
                        "case": case["id"],
                        "scenario": case["scenario"],
                        "passed": None,
                        "skipped": f"error: {type(e).__name__}",
                        "cost_usd": str(gw.run_spent),
                    }
                )
                continue
            spent += gw.run_spent
            key = run.pop("key")
            dims = grade(case, key, run, settings.llm_max_tool_calls)
            rows.append(
                {
                    "id": rid,
                    "case": case["id"],
                    "scenario": case["scenario"],
                    "question": run["question"],
                    "passed": passed(dims),
                    "dimensions": dims,
                    "status": run["status"],
                    "stop_reason": run["stop_reason"],
                    "repairs": run["repairs"],
                    "tools": run["tools"],
                    "drafts": run["drafts"],
                    "answer": run["result"],
                    "usage": _usage(gw.records) | {"wall_ms": run["wall_ms"]},
                    "cost_usd": str(gw.run_spent),
                }
            )
    return {
        "status": "complete",
        "mode": "live",
        "suite": "held-out",
        "model": model,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "duration_s": round(time.monotonic() - t0, 1),
        "spent_usd": str(spent),
        "limit_usd": str(max_usd),
        "metrics": summarise(rows),
        "cases": rows,
        "limitations": [
            "Ten synthetic cases from the same generator family as the benchmark, with separate seeds, names and wording; "
            "they test generalisation within this domain, not to real bids.",
            "Grading is rule-based against hand-written expectations and the answer keys; free-text quality is not judged.",
        ],
    }


def summarise(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    graded = [r for r in rows if r.get("passed") is not None]
    metrics = [{"name": "Runs passing every applicable dimension", "numerator": sum(bool(r["passed"]) for r in graded), "denominator": len(graded)}]
    for d in DIMENSIONS:
        vals = [r["dimensions"][d]["passed"] for r in graded if r["dimensions"][d]["passed"] is not None]
        metrics.append({"name": d, "numerator": sum(bool(v) for v in vals), "denominator": len(vals)})
    if graded:
        u = [r["usage"] for r in graded]
        metrics.append({"name": "mean input tokens per run", "value": round(sum(x["input_tokens"] for x in u) / len(u))})
        metrics.append({"name": "mean output tokens per run", "value": round(sum(x["output_tokens"] for x in u) / len(u))})
        metrics.append({"name": "mean wall time per run (s)", "value": round(sum(x["wall_ms"] for x in u) / len(u) / 1000, 1)})
    return metrics
