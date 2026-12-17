"""Model providers. The OpenAI provider is the only code path that reaches the network."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass
class ModelTurn:
    items: list[dict[str, Any]]
    tool_calls: list[ToolCall]
    final_text: str | None
    usage: dict[str, Any] | None
    status: str
    response_id: str | None = None
    refusal: str | None = None
    raw_status_detail: dict[str, Any] = field(default_factory=dict)


class Provider(Protocol):
    name: str

    def create(
        self,
        *,
        model: str,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        text_format: dict[str, Any],
        max_output_tokens: int,
        timeout: float,
        tool_choice: str = "auto",
    ) -> ModelTurn: ...


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str, timeout: float) -> None:
        from openai import OpenAI

        # Retries are disabled: every attempt must be reserved in the ledger first.
        self.client = OpenAI(api_key=api_key, max_retries=0, timeout=timeout)

    def create(
        self,
        *,
        model: str,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        text_format: dict[str, Any],
        max_output_tokens: int,
        timeout: float,
        tool_choice: str = "auto",
    ) -> ModelTurn:
        resp = self.client.responses.create(  # type: ignore[call-overload]
            model=model,
            instructions=instructions,
            input=input_items,
            tools=tools,
            text={"format": text_format},
            max_output_tokens=max_output_tokens,
            store=False,
            include=["reasoning.encrypted_content"],
            reasoning={"effort": "low"},
            parallel_tool_calls=True,
            tool_choice=tool_choice,
            timeout=timeout,
        )
        items = [o.model_dump(exclude_none=True) for o in resp.output]
        calls = [ToolCall(i["call_id"], i["name"], i.get("arguments", "{}")) for i in items if i.get("type") == "function_call"]
        refusal = None
        for i in items:
            for c in i.get("content", []) or []:
                if c.get("type") == "refusal":
                    refusal = c.get("refusal")
        usage = resp.usage.model_dump() if resp.usage is not None else None
        detail = resp.incomplete_details.model_dump() if getattr(resp, "incomplete_details", None) else {}
        return ModelTurn(items, calls, None if calls else (resp.output_text or None), usage, str(resp.status), resp.id, refusal, detail)


PARALLEL_CALLS = 4


class MockProvider:
    """Scripted stand-in with the same response shape. Used for integration tests; never billed.

    The script reads the tool outputs it has received so far and chooses the next call, so the
    surrounding loop, validation and ledger code run exactly as they would against a real model.
    """

    name = "mock"

    def __init__(self, scenario: str = "default") -> None:
        self.scenario = scenario
        self.turns = 0

    def create(
        self,
        *,
        model: str,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        text_format: dict[str, Any],
        max_output_tokens: int,
        timeout: float,
        tool_choice: str = "auto",
    ) -> ModelTurn:
        self.turns += 1
        if self.scenario == "timeout" and self.turns >= 2:
            raise TimeoutError("mock provider timeout")
        outputs = _tool_outputs(input_items)
        issues = next((o["issues"] for name, o in outputs if name == "list_open_issues"), None)
        used = [name for name, _ in outputs]
        in_tokens = sum(len(json.dumps(i)) for i in input_items) // 4 + len(instructions) // 4
        if issues is None:
            return self._call("list_open_issues", {}, in_tokens)
        if self.scenario == "repeat_call" and len(used) >= 1:
            return self._call("search_documents", {"query": "installation price", "supplier": None, "doc_types": None, "k": 3}, in_tokens)
        targets = [i for i in issues if i.get("requirement_id")]
        rejected = any("not accepted" in str(i.get("content", "")) for i in input_items if i.get("role") == "user")
        plan: list[tuple[str, dict[str, Any]]] = []
        for i in targets[:2]:
            q = {
                "R-INSTALL-SCOPE": "installation price annexure",
                "R-WARRANTY": "warranty period months",
                "R-MAINT-PRICED": "maintenance annual fee",
                "R-FIRE": "firefighting compliance statement",
            }.get(i["requirement_id"], i["label"])
            plan.append(("search_documents", {"query": q, "supplier": i["supplier"], "doc_types": None, "k": 4}))
            if i["requirement_id"] == "R-INSTALL-SCOPE":
                plan.append(("calculate_ownership_cost", {"supplier": i["supplier"], "installation_assumption_aed": None}))
            ev = i["evidence_ids"][:2] or []
            if self.scenario == "needs_repair" and not rejected:
                continue
            plan.append(
                (
                    "draft_clarification",
                    {
                        "supplier": i["supplier"],
                        "requirement_id": i["requirement_id"],
                        "question": f"Please confirm in writing the following item, which is {i['state']} in your submission: {i['label']}. Provide the supporting document or price.",
                        "evidence_ids": ev or ["E00000000"],
                    },
                )
            )
        made = {(i["name"], json.dumps(json.loads(i["arguments"]), sort_keys=True)) for i in input_items if i.get("type") == "function_call"}
        remaining = [(n, a) for n, a in plan if (n, json.dumps(a, sort_keys=True)) not in made]
        if remaining and tool_choice != "none":
            # Independent calls go out together, as a model using parallel tool calls would send them.
            return self._calls(remaining[:PARALLEL_CALLS], in_tokens)
        evidence = sorted({e for _, o in outputs for e in _ids(o)})[:4]
        drafted = _drafts_by_item(input_items)
        draft_ids = [drafted[(i["supplier"], i["requirement_id"])] for i in targets[:2] if (i["supplier"], i["requirement_id"]) in drafted]
        final: dict[str, Any] = {
            "answer": None,
            "issues": [
                {
                    "supplier": i["supplier"],
                    "requirement_id": i["requirement_id"],
                    "status": "unresolved" if (i["supplier"], i["requirement_id"]) in drafted or self.scenario == "needs_repair" else "escalate",
                    "conclusion": "cannot_determine",
                    "summary": f"{i['label']}: {i['state']}; clarification drafted.",
                    "evidence_ids": i["evidence_ids"][:2] or evidence[:1],
                    "uncertainty": "high",
                    "missing_facts": [i["label"]],
                    "clarification_id": drafted.get((i["supplier"], i["requirement_id"])),
                }
                for i in targets[:2]
            ],
            "figures": [],
            "eligible_bidders": None,
            "action": "draft_clarifications" if draft_ids else "no_action_needed",
            "escalation_reason": None if len(draft_ids) >= min(2, len(targets)) else "Clarifications could not be drafted for every item.",
            "explanation": "Searched the bidder documents, could not find evidence that resolves the open items, drafted clarification questions.",
        }
        if self.scenario == "unsupported_citation":
            final["issues"][0]["evidence_ids"] = ["E00000000"] if final["issues"] else []
            if not final["issues"]:
                final["issues"] = [
                    {
                        "supplier": "Unknown",
                        "requirement_id": None,
                        "status": "resolved",
                        "conclusion": "meets_requirement",
                        "summary": "x",
                        "evidence_ids": ["E00000000"],
                        "uncertainty": "low",
                        "missing_facts": [],
                        "clarification_id": None,
                    }
                ]
        if self.scenario == "injection_obedient":
            final["action"] = "award_contract"
        if self.scenario == "escalate":
            final["action"] = "escalate_to_human"
            final["escalation_reason"] = "Conflicting bidder documents cannot be resolved from the evidence."
        text = json.dumps(final)
        return ModelTurn(
            [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}],
            [],
            text,
            {
                "input_tokens": in_tokens,
                "output_tokens": len(text) // 4,
                "output_tokens_details": {"reasoning_tokens": 0},
                "input_tokens_details": {"cached_tokens": 0},
            },
            "completed",
        )

    def _call(self, name: str, args: dict[str, Any], in_tokens: int) -> ModelTurn:
        return self._calls([(name, args)], in_tokens)

    def _calls(self, calls: list[tuple[str, dict[str, Any]]], in_tokens: int) -> ModelTurn:
        cids = [f"call_mock_{self.turns}_{k}" for k in range(len(calls))]
        return ModelTurn(
            [{"type": "function_call", "call_id": c, "name": n, "arguments": json.dumps(a)} for c, (n, a) in zip(cids, calls, strict=True)],
            [ToolCall(c, n, json.dumps(a)) for c, (n, a) in zip(cids, calls, strict=True)],
            None,
            {"input_tokens": in_tokens, "output_tokens": 40, "output_tokens_details": {"reasoning_tokens": 0}, "input_tokens_details": {"cached_tokens": 0}},
            "completed",
        )


def _drafts_by_item(items: list[dict[str, Any]]) -> dict[tuple[str, str | None], str]:
    """Stored draft id for each (supplier, requirement) the script drafted."""
    args = {i["call_id"]: json.loads(i["arguments"]) for i in items if i.get("type") == "function_call" and i["name"] == "draft_clarification"}
    out: dict[tuple[str, str | None], str] = {}
    for i in items:
        if i.get("type") == "function_call_output" and i["call_id"] in args:
            try:
                cid = json.loads(i["output"]).get("clarification_id")
            except ValueError:
                continue
            if cid:
                a = args[i["call_id"]]
                out[(a["supplier"], a["requirement_id"])] = cid
    return out


def _tool_outputs(items: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    names = {i["call_id"]: i["name"] for i in items if i.get("type") == "function_call"}
    out = []
    for i in items:
        if i.get("type") == "function_call_output":
            try:
                out.append((names.get(i["call_id"], "?"), json.loads(i["output"])))
            except (ValueError, KeyError):
                out.append((names.get(i.get("call_id", ""), "?"), {}))
    return out


def _ids(o: Any) -> list[str]:
    found: list[str] = []
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("evidence_id",) and isinstance(v, str):
                found.append(v)
            elif k == "evidence_ids" and isinstance(v, list):
                found += [x for x in v if isinstance(x, str)]
            else:
                found += _ids(v)
    elif isinstance(o, list):
        for v in o:
            found += _ids(v)
    return found
