"""The single path for model requests.

Offline mode refuses every call. Mock mode uses the scripted provider and records zero cost.
Live mode needs APP_MODE=live, LIVE_CALLS_ENABLED=true, a configured key, a verified price for the
model, an initialised ledger and an explicit per-run spending authorisation. A key on its own never
enables a call.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from ..db.models import LlmCache
from ..db.session import session_scope
from ..settings import Settings, get_settings
from .ledger import BudgetExhausted, Ledger, LedgerUnavailable
from .pricing import Price, PricingUnavailable, estimate_tokens, load_price
from .providers import MockProvider, ModelTurn, OpenAIProvider, Provider, ToolCall


def _error_label(e: BaseException) -> str:
    """Provider messages can echo key fragments, so only the type and HTTP status are kept."""
    status = getattr(e, "status_code", None)
    return f"{type(e).__name__}" + (f" (HTTP {status})" if status else "")


class ModelCallRefused(RuntimeError):
    pass


@dataclass
class PaidAuthorization:
    max_usd: Decimal
    granted_by: str
    reason: str


# Added to the measured estimate so a slightly larger next request still stays under the limit.
TOKEN_MARGIN = 1.15


@dataclass
class CallRecord:
    provider: str
    model: str
    status: str
    est_input_tokens: int
    est_output_tokens: int
    reserved_usd: str
    actual_usd: str | None
    usage: dict[str, Any] | None
    latency_ms: int
    ledger_id: str | None
    cached: bool = False
    error: str | None = None
    input_tokens_for_limit: int | None = None


class Gateway:
    def __init__(self, settings: Settings | None = None, provider: Provider | None = None, ledger: Ledger | None = None, mode: str | None = None) -> None:
        self.settings = settings or get_settings()
        self._mode = mode or self.settings.app_mode
        self._provider = provider
        self.ledger = ledger or Ledger(self.settings.ledger_floor_path)
        self.last_hash: str | None = None
        self.run_spent = Decimal(0)
        self.records: list[CallRecord] = []

    @property
    def mode(self) -> str:
        return self._mode

    def token_ratio(self) -> float:
        """Reported input tokens per estimated token on this gateway's latest billed call, capped at 1.

        The character rule overcounts encrypted reasoning items and escaped JSON by a factor of two to
        three. Within one conversation the ratio is stable, so it gives a measured estimate for the next
        request. Without a reported figure the ratio is 1 and the conservative rule applies unchanged.
        """
        for r in reversed(self.records):
            if r.usage and not r.cached and r.est_input_tokens:
                reported = int(r.usage.get("input_tokens") or 0)
                if reported > 0:
                    return min(1.0, reported / r.est_input_tokens)
        return 1.0

    def estimate_input(
        self, instructions: str, input_items: list[dict[str, Any]], tools: list[dict[str, Any]], text_format: dict[str, Any], tool_choice: str = "auto"
    ) -> int:
        payload = json.dumps({"i": instructions, "in": input_items, "t": tools, "f": text_format, "c": tool_choice}, sort_keys=True, default=str)
        return self._for_limit(estimate_tokens(payload))

    def _for_limit(self, est_in: int) -> int:
        ratio = self.token_ratio()
        return est_in if ratio >= 1.0 else min(est_in, math.ceil(est_in * ratio * TOKEN_MARGIN))

    def describe(self) -> dict[str, Any]:
        s = self.settings
        live_ready = s.app_mode == "live" and s.live_calls_enabled and bool(s.openai_api_key.get_secret_value())
        return {"mode": s.app_mode, "live_ready": live_ready, "model": s.openai_model, "provider": s.llm_provider}

    def _provider_for_mode(self) -> Provider:
        if self._provider is not None:
            return self._provider
        s = self.settings
        if self._mode == "mock":
            self._provider = MockProvider()
        elif self._mode == "live":
            if not s.live_calls_enabled:
                raise ModelCallRefused("live mode selected but LIVE_CALLS_ENABLED is false")
            key = s.openai_api_key.get_secret_value()
            if not key:
                raise ModelCallRefused("live mode selected but no API key is configured")
            self._provider = OpenAIProvider(key, s.llm_timeout_seconds)
        else:
            raise ModelCallRefused("offline mode: model calls are disabled")
        return self._provider

    def call(
        self,
        *,
        purpose: str,
        run_id: str | None,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        text_format: dict[str, Any],
        authorization: PaidAuthorization | None,
        cache_scope: str,
        tool_choice: str = "auto",
    ) -> tuple[ModelTurn, CallRecord]:
        s = self.settings
        provider = self._provider_for_mode()
        model = s.openai_model
        live = provider.name != "mock"
        if live:
            if authorization is None:
                raise ModelCallRefused("paid call requires an explicit spending authorisation for this run")
            try:
                price: Price | None = load_price(model)
            except PricingUnavailable as e:
                raise ModelCallRefused(str(e)) from e
        else:
            price = None
        payload = json.dumps({"i": instructions, "in": input_items, "t": tools, "f": text_format, "c": tool_choice}, sort_keys=True, default=str)
        req_hash = hashlib.sha256(f"{model}:{payload}".encode()).hexdigest()
        if req_hash == self.last_hash:
            raise ModelCallRefused("identical request repeated; stopping to avoid a loop")
        self.last_hash = req_hash
        # Reservations use the conservative estimate; the token limit uses the measured one.
        est_in = estimate_tokens(payload)
        for_limit = self._for_limit(est_in)
        if for_limit > s.llm_max_input_tokens:
            raise ModelCallRefused(f"estimated input {for_limit} tokens exceeds LLM_MAX_INPUT_TOKENS={s.llm_max_input_tokens}")
        est_out = s.llm_max_output_tokens
        cache_key = hashlib.sha256(f"{cache_scope}:{req_hash}".encode()).hexdigest()
        with session_scope() as db:
            hit = db.scalar(select(LlmCache).where(LlmCache.key == cache_key))
            if hit is not None:
                turn = ModelTurn(**{**hit.response, "tool_calls": [ToolCall(**c) for c in hit.response["tool_calls"]]})
                rec = CallRecord(provider.name, model, "cached", est_in, est_out, "0", "0", turn.usage, 0, None, cached=True)
                self.records.append(rec)
                return turn, rec
        reserve = price.cost(est_in, est_out) if price else Decimal(0)
        if live and authorization is not None and self.run_spent + reserve > authorization.max_usd:
            raise ModelCallRefused(f"run authorisation of ${authorization.max_usd} would be exceeded")
        if not live:
            return self._mock_call(provider, model, instructions, input_items, tools, text_format, est_in, est_out, cache_key, tool_choice)
        with session_scope() as db:
            try:
                entry = self.ledger.reserve(
                    db,
                    reserve,
                    provider=provider.name,
                    model=model,
                    purpose=purpose,
                    run_id=run_id,
                    request_hash=req_hash,
                    est_in=est_in,
                    est_out=est_out,
                    pricing=price.as_dict() if price else {"mock": True},
                )
            except (LedgerUnavailable, BudgetExhausted) as e:
                raise ModelCallRefused(str(e)) from e
        self.run_spent += reserve
        t0 = time.monotonic()
        try:
            turn = provider.create(
                model=model,
                instructions=instructions,
                input_items=input_items,
                tools=tools,
                text_format=text_format,
                max_output_tokens=est_out,
                tool_choice=tool_choice,
                timeout=s.llm_timeout_seconds,
            )
        except Exception as e:
            ms = int((time.monotonic() - t0) * 1000)
            with session_scope() as db:
                self.ledger.mark_uncertain(db, entry, _error_label(e), ms)
            rec = CallRecord(provider.name, model, "error", est_in, est_out, str(reserve), None, None, ms, entry, error=type(e).__name__)
            self.records.append(rec)
            raise
        ms = int((time.monotonic() - t0) * 1000)
        usage = turn.usage
        with session_scope() as db:
            if usage is None:
                self.ledger.mark_uncertain(db, entry, "provider returned no usage", ms)
                actual = None
            else:
                cached = int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
                actual = price.cost(int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), cached) if price else Decimal(0)
                self.ledger.settle(db, entry, actual, usage, ms)
                self.run_spent += actual - reserve
            db.merge(
                LlmCache(
                    key=cache_key,
                    model=model,
                    response={
                        "items": turn.items,
                        "tool_calls": [c.__dict__ for c in turn.tool_calls],
                        "final_text": turn.final_text,
                        "usage": turn.usage,
                        "status": turn.status,
                        "response_id": turn.response_id,
                        "refusal": turn.refusal,
                        "raw_status_detail": turn.raw_status_detail,
                    },
                )
            )
        rec = CallRecord(
            provider.name,
            model,
            turn.status,
            est_in,
            est_out,
            str(reserve),
            str(actual) if actual is not None else None,
            usage,
            ms,
            entry,
            input_tokens_for_limit=for_limit,
        )
        self.records.append(rec)
        if usage is None:
            raise ModelCallRefused("usage unavailable; further calls blocked for this run")
        return turn, rec

    def _mock_call(
        self,
        provider: Provider,
        model: str,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        text_format: dict[str, Any],
        est_in: int,
        est_out: int,
        cache_key: str,
        tool_choice: str = "auto",
    ) -> tuple[ModelTurn, CallRecord]:
        t0 = time.monotonic()
        try:
            turn = provider.create(
                model=model,
                instructions=instructions,
                input_items=input_items,
                tools=tools,
                text_format=text_format,
                max_output_tokens=est_out,
                tool_choice=tool_choice,
                timeout=self.settings.llm_timeout_seconds,
            )
        except Exception as e:
            rec = CallRecord(provider.name, model, "error", est_in, est_out, "0", "0", None, int((time.monotonic() - t0) * 1000), None, error=type(e).__name__)
            self.records.append(rec)
            raise
        rec = CallRecord(provider.name, model, turn.status, est_in, est_out, "0", "0", turn.usage, int((time.monotonic() - t0) * 1000), None)
        self.records.append(rec)
        return turn, rec
