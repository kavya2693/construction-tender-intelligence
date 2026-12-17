"""Persistent spending ledger for paid model calls.

Two records are kept and the larger committed amount always wins:
- the `llm_ledger` table, where reservations are taken under a row lock on `llm_budget`, so
  concurrent workers cannot overspend;
- an append-only floor file outside the database (var/llm_ledger_floor.jsonl). Dropping or
  resetting the database therefore cannot restore spending permission.

Anything missing or unreadable fails closed.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db.models import LlmBudget, LlmLedgerEntry
from ..settings import get_settings

USD = Decimal("0.000001")


class LedgerUnavailable(RuntimeError):
    pass


class BudgetExhausted(RuntimeError):
    pass


@dataclass
class LedgerState:
    cap_usd: Decimal
    committed_db: Decimal
    committed_floor: Decimal
    restored_from_floor: bool

    @property
    def committed(self) -> Decimal:
        return max(self.committed_db, self.committed_floor)

    @property
    def remaining(self) -> Decimal:
        return max(Decimal(0), self.cap_usd - self.committed)

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "cap_usd": str(self.cap_usd),
            "committed_usd": str(self.committed.quantize(USD)),
            "committed_db_usd": str(self.committed_db.quantize(USD)),
            "committed_floor_usd": str(self.committed_floor.quantize(USD)),
            "remaining_usd": str(self.remaining.quantize(USD)),
            "restored_from_floor": self.restored_from_floor,
        }


class FloorFile:
    def __init__(self, path: Path) -> None:
        self.path = path

    def exists(self) -> bool:
        return self.path.exists()

    def append(self, event: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**event, "ts": time.time()}, default=str) + "\n"
        with open(self.path, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
            fcntl.flock(f, fcntl.LOCK_UN)

    def read(self) -> tuple[Decimal | None, Decimal]:
        """Returns (cap, committed). Raises LedgerUnavailable if the file is unreadable."""
        if not self.path.exists():
            raise LedgerUnavailable("ledger floor file is missing")
        cap: Decimal | None = None
        reserved: dict[str, Decimal] = {}
        settled: dict[str, Decimal] = {}
        carried = Decimal(0)
        try:
            with open(self.path, encoding="utf-8") as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                lines = f.readlines()
                fcntl.flock(f, fcntl.LOCK_UN)
            for raw in lines:
                if not raw.strip():
                    continue
                e = json.loads(raw)
                kind = e["event"]
                if kind == "init" or kind == "set_cap":
                    cap = Decimal(e["cap_usd"])
                elif kind == "carry":
                    carried += Decimal(e["usd"])
                elif kind == "reserve":
                    reserved[e["id"]] = Decimal(e["usd"])
                elif kind == "settle":
                    settled[e["id"]] = Decimal(e["usd"])
                elif kind == "release":
                    reserved.pop(e["id"], None)
                elif kind == "uncertain":
                    pass  # reservation stays counted in full
        except (OSError, ValueError, KeyError) as e:
            raise LedgerUnavailable(f"ledger floor file unreadable: {e}") from e
        committed = carried
        for rid, amt in reserved.items():
            committed += settled.get(rid, amt)
        for rid, amt in settled.items():
            if rid not in reserved:
                committed += amt
        return cap, committed


class Ledger:
    def __init__(self, floor_path: Path | None = None) -> None:
        self.floor = FloorFile(floor_path or get_settings().ledger_floor_path)

    # Setup ---------------------------------------------------------------------------------

    def initialise(self, s: Session, cap_usd: Decimal) -> LedgerState:
        """Explicit one-time setup. Refuses to overwrite an existing ledger."""
        if s.get(LlmBudget, 1) is not None or self.floor.exists():
            raise LedgerUnavailable("ledger already initialised; use set_cap to change the cap")
        self.floor.append({"event": "init", "cap_usd": str(cap_usd)})
        s.add(LlmBudget(id=1, cap_usd=cap_usd))
        s.flush()
        return self.state(s)

    def set_cap(self, s: Session, cap_usd: Decimal, actor: str) -> LedgerState:
        b = self._budget(s, lock=True)
        b.cap_usd = cap_usd
        self.floor.append({"event": "set_cap", "cap_usd": str(cap_usd), "actor": actor})
        s.flush()
        return self.state(s)

    def _budget(self, s: Session, lock: bool) -> LlmBudget:
        q = select(LlmBudget).where(LlmBudget.id == 1)
        if lock:
            q = q.with_for_update()
        b = s.scalar(q)
        if b is None:
            if not self.floor.exists():
                raise LedgerUnavailable("spending ledger not initialised (run: tender-intel ledger init)")
            cap, committed = self.floor.read()
            if cap is None:
                raise LedgerUnavailable("ledger floor has no cap")
            # Database was reset: rebuild from the floor and carry spending forward.
            b = LlmBudget(id=1, cap_usd=cap, restored_from_floor=True)
            s.add(b)
            s.add(
                LlmLedgerEntry(
                    status="settled",
                    provider="ledger",
                    model="carry-forward",
                    purpose="restored from floor after database reset",
                    request_hash="-",
                    est_input_tokens=0,
                    est_output_tokens=0,
                    reserved_usd=committed,
                    actual_usd=committed,
                    pricing={},
                )
            )
            s.flush()
            if lock:
                b = s.scalar(q)
        assert b is not None
        return b

    def state(self, s: Session) -> LedgerState:
        b = self._budget(s, lock=False)
        floor_cap, floor_committed = self.floor.read()
        cap = min(Decimal(b.cap_usd), get_settings().llm_max_budget_usd)
        if floor_cap is not None:
            cap = min(cap, floor_cap)
        return LedgerState(cap, self._db_committed(s), floor_committed, b.restored_from_floor)

    def _db_committed(self, s: Session) -> Decimal:
        settled = s.scalar(select(func.coalesce(func.sum(LlmLedgerEntry.actual_usd), 0)).where(LlmLedgerEntry.status == "settled")) or 0
        open_ = s.scalar(select(func.coalesce(func.sum(LlmLedgerEntry.reserved_usd), 0)).where(LlmLedgerEntry.status.in_(["reserved", "uncertain"]))) or 0
        return Decimal(settled) + Decimal(open_)

    # Reservations --------------------------------------------------------------------------

    def reserve(
        self,
        s: Session,
        usd: Decimal,
        *,
        provider: str,
        model: str,
        purpose: str,
        run_id: str | None,
        request_hash: str,
        est_in: int,
        est_out: int,
        pricing: dict[str, Any],
    ) -> str:
        if usd <= 0 and provider != "mock":
            raise LedgerUnavailable("reservation must be positive")
        self._budget(s, lock=True)  # serialises reservations across workers
        state = self.state(s)
        if provider != "mock" and state.committed + usd > state.cap_usd:
            raise BudgetExhausted(f"reservation of ${usd} would exceed the project cap (remaining ${state.remaining.quantize(USD)})")
        e = LlmLedgerEntry(
            status="reserved",
            provider=provider,
            model=model,
            purpose=purpose,
            run_id=run_id,
            request_hash=request_hash,
            est_input_tokens=est_in,
            est_output_tokens=est_out,
            reserved_usd=usd,
            pricing=pricing,
        )
        s.add(e)
        s.flush()
        if provider != "mock":
            self.floor.append({"event": "reserve", "id": e.id, "usd": str(usd), "model": model})
        s.commit()
        return e.id

    def settle(self, s: Session, entry_id: str, actual: Decimal, usage: dict[str, Any], latency_ms: int) -> None:
        e = s.get(LlmLedgerEntry, entry_id)
        if e is None:
            raise LedgerUnavailable("ledger entry vanished")
        e.status = "settled"
        e.actual_usd = actual
        e.usage = usage
        e.latency_ms = latency_ms
        e.settled_at = func.now()
        if e.provider != "mock":
            self.floor.append({"event": "settle", "id": e.id, "usd": str(actual)})
        s.commit()

    def release(self, s: Session, entry_id: str, error: str) -> None:
        """Only for requests that provably never left this process."""
        e = s.get(LlmLedgerEntry, entry_id)
        if e is None:
            return
        e.status = "released"
        e.error = error[:500]
        if e.provider != "mock":
            self.floor.append({"event": "release", "id": e.id})
        s.commit()

    def mark_uncertain(self, s: Session, entry_id: str, error: str, latency_ms: int) -> None:
        """Timeouts and transport errors: the provider may still bill, so the full reservation stays counted."""
        e = s.get(LlmLedgerEntry, entry_id)
        if e is None:
            return
        e.status = "uncertain"
        e.error = error[:500]
        e.latency_ms = latency_ms
        if e.provider != "mock":
            self.floor.append({"event": "uncertain", "id": e.id})
        s.commit()
