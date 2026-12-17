"""Gateway controls, exercised with a fake paid provider. No network access is involved."""

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete

from tender_intelligence.db.models import LlmBudget, LlmCache, LlmLedgerEntry
from tender_intelligence.db.session import session_scope
from tender_intelligence.llm.gateway import Gateway, ModelCallRefused, PaidAuthorization
from tender_intelligence.llm.ledger import Ledger
from tender_intelligence.llm.providers import ModelTurn
from tender_intelligence.settings import Settings

FORMAT = {"type": "json_schema", "name": "x", "strict": True, "schema": {"type": "object"}}


class FakePaid:
    name = "openai"

    def __init__(self, behaviour: str = "ok") -> None:
        self.behaviour = behaviour
        self.calls = 0

    def create(self, **_: Any) -> ModelTurn:
        self.calls += 1
        if self.behaviour == "timeout":
            raise TimeoutError("simulated")
        usage = None if self.behaviour == "no_usage" else {"input_tokens": 1000, "output_tokens": 200, "input_tokens_details": {"cached_tokens": 0}}
        return ModelTurn(items=[], tool_calls=[], final_text="{}", usage=usage, status="completed")


def _gateway(tmp_path, provider: Any, model: str = "gpt-6-luna", cap: str = "1.00") -> Gateway:
    with session_scope() as s:
        s.execute(delete(LlmLedgerEntry))
        s.execute(delete(LlmBudget))
        s.execute(delete(LlmCache))
    led = Ledger(tmp_path / "floor.jsonl")
    with session_scope() as s:
        led.initialise(s, Decimal(cap))
    settings = Settings(
        app_mode="live", live_calls_enabled=True, openai_model=model, openai_api_key="sk-test-not-real", ledger_floor_path=tmp_path / "floor.jsonl"
    )
    return Gateway(settings=settings, provider=provider, ledger=led, mode="live")


def _call(gw: Gateway, auth: PaidAuthorization | None, text: str = "hello") -> Any:
    return gw.call(
        purpose="test",
        run_id=None,
        instructions="i",
        input_items=[{"role": "user", "content": text}],
        tools=[],
        text_format=FORMAT,
        authorization=auth,
        cache_scope="t",
    )


AUTH = PaidAuthorization(Decimal("0.50"), "tester", "test")


def test_offline_mode_refuses_model_calls() -> None:
    gw = Gateway(settings=Settings(app_mode="offline"))
    with pytest.raises(ModelCallRefused):
        _call(gw, AUTH)


def test_live_mode_without_key_or_opt_in_is_refused() -> None:
    with pytest.raises(ModelCallRefused):
        _call(Gateway(settings=Settings(app_mode="live", live_calls_enabled=False, openai_api_key="x"), mode="live"), AUTH)
    with pytest.raises(ModelCallRefused):
        _call(Gateway(settings=Settings(app_mode="live", live_calls_enabled=True, openai_api_key=""), mode="live"), AUTH)


def test_paid_call_requires_authorisation(tmp_path) -> None:
    gw = _gateway(tmp_path, FakePaid())
    with pytest.raises(ModelCallRefused):
        _call(gw, None)


def test_unavailable_model_pricing_fails_closed(tmp_path) -> None:
    provider = FakePaid()
    gw = _gateway(tmp_path, provider, model="gpt-5-mini")
    with pytest.raises(ModelCallRefused):
        _call(gw, AUTH)
    assert provider.calls == 0


def test_successful_call_is_settled_from_reported_usage(tmp_path) -> None:
    gw = _gateway(tmp_path, FakePaid())
    _, rec = _call(gw, AUTH)
    assert rec.actual_usd is not None and Decimal(rec.actual_usd) == Decimal("0.0002")
    with session_scope() as s:
        assert gw.ledger.state(s).committed == Decimal("0.0002")


def test_repeat_request_is_served_from_cache_without_charge(tmp_path) -> None:
    provider = FakePaid()
    gw = _gateway(tmp_path, provider)
    _call(gw, AUTH, "a")
    gw.last_hash = None
    _, rec = _call(gw, AUTH, "a")
    assert rec.cached and provider.calls == 1


def test_identical_consecutive_request_is_refused(tmp_path) -> None:
    gw = _gateway(tmp_path, FakePaid())
    _call(gw, AUTH, "b")
    with pytest.raises(ModelCallRefused):
        _call(gw, AUTH, "b")


def test_timeout_keeps_reservation_as_uncertain_charge(tmp_path) -> None:
    gw = _gateway(tmp_path, FakePaid("timeout"))
    with pytest.raises(TimeoutError):
        _call(gw, AUTH)
    with session_scope() as s:
        assert gw.ledger.state(s).committed > 0


def test_missing_usage_blocks_further_calls(tmp_path) -> None:
    gw = _gateway(tmp_path, FakePaid("no_usage"))
    with pytest.raises(ModelCallRefused):
        _call(gw, AUTH)


def test_budget_cap_refuses_before_calling_provider(tmp_path) -> None:
    provider = FakePaid()
    gw = _gateway(tmp_path, provider, cap="0.0001")
    with pytest.raises(ModelCallRefused):
        _call(gw, AUTH)
    assert provider.calls == 0


def test_run_authorisation_limit(tmp_path) -> None:
    provider = FakePaid()
    gw = _gateway(tmp_path, provider)
    with pytest.raises(ModelCallRefused):
        _call(gw, PaidAuthorization(Decimal("0.000001"), "tester", "test"))
    assert provider.calls == 0
