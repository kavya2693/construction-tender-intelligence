import threading
from decimal import Decimal

import pytest
from sqlalchemy import delete

from tender_intelligence.db.models import LlmBudget, LlmLedgerEntry
from tender_intelligence.db.session import session_scope
from tender_intelligence.llm.ledger import BudgetExhausted, Ledger, LedgerUnavailable


def _reset(tmp_path) -> Ledger:
    with session_scope() as s:
        s.execute(delete(LlmLedgerEntry))
        s.execute(delete(LlmBudget))
    return Ledger(tmp_path / "floor.jsonl")


def _reserve(led: Ledger, usd: str) -> str:
    with session_scope() as s:
        return led.reserve(s, Decimal(usd), provider="openai", model="m", purpose="test", run_id=None, request_hash="h", est_in=1, est_out=1, pricing={})


def test_uninitialised_ledger_fails_closed(tmp_path) -> None:
    led = _reset(tmp_path)
    with pytest.raises(LedgerUnavailable):
        _reserve(led, "0.01")


def test_reservations_stop_at_cap(tmp_path) -> None:
    led = _reset(tmp_path)
    with session_scope() as s:
        led.initialise(s, Decimal("0.10"))
    _reserve(led, "0.06")
    with pytest.raises(BudgetExhausted):
        _reserve(led, "0.06")


def test_concurrent_reservations_never_exceed_cap(tmp_path) -> None:
    led = _reset(tmp_path)
    with session_scope() as s:
        led.initialise(s, Decimal("1.00"))
    ok: list[str] = []
    refused: list[str] = []

    def worker() -> None:
        try:
            ok.append(_reserve(led, "0.15"))
        except BudgetExhausted:
            refused.append("x")

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 6 and len(refused) == 6
    with session_scope() as s:
        assert led.state(s).committed <= Decimal("1.00")


def test_database_reset_does_not_restore_spending_permission(tmp_path) -> None:
    led = _reset(tmp_path)
    with session_scope() as s:
        led.initialise(s, Decimal("0.50"))
    entry = _reserve(led, "0.30")
    with session_scope() as s:
        led.settle(s, entry, Decimal("0.30"), {"input_tokens": 1, "output_tokens": 1}, 5)
        s.execute(delete(LlmLedgerEntry))
        s.execute(delete(LlmBudget))
    with session_scope() as s:
        st = led.state(s)
        assert st.committed >= Decimal("0.30")
        assert st.remaining <= Decimal("0.20")
    with pytest.raises(BudgetExhausted):
        _reserve(led, "0.25")


def test_uncertain_charge_stays_committed(tmp_path) -> None:
    led = _reset(tmp_path)
    with session_scope() as s:
        led.initialise(s, Decimal("0.50"))
    entry = _reserve(led, "0.20")
    with session_scope() as s:
        led.mark_uncertain(s, entry, "timeout", 45000)
    with session_scope() as s:
        assert led.state(s).committed >= Decimal("0.20")
