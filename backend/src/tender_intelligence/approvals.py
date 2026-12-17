"""Approval rules. Deterministic code decides who may record which decision; nothing external
happens on approval.

The identities below are demo roles selected with a request header. They are not authentication.
A production deployment must replace `DEMO_USERS` with an identity provider.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db.models import AnalysisRun, Approval, Tender
from .services import audit


@dataclass(frozen=True)
class DemoUser:
    username: str
    display: str
    role: str
    can_approve: bool
    can_submit: bool
    authority_limit_aed: Decimal | None


DEMO_USERS = {
    u.username: u
    for u in [
        DemoUser("amira.buyer", "Amira (buyer)", "buyer", False, True, None),
        DemoUser("omar.manager", "Omar (procurement manager)", "procurement_manager", True, True, Decimal("5000000")),
        DemoUser("lina.director", "Lina (commercial director)", "commercial_director", True, True, Decimal("25000000")),
        DemoUser("sam.viewer", "Sam (viewer)", "viewer", False, False, None),
    ]
}


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject", "request_clarification"]
    recommendation_hash: str = Field(min_length=64, max_length=64)
    tender_version: int
    comment: str = Field(default="", max_length=2000)


class DecisionRejected(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def validate_decision(s: Session, tender: Tender, run: AnalysisRun, user: DemoUser, req: DecisionRequest) -> None:
    if run.tender_id != tender.id:
        raise DecisionRejected("cross_tender", "run does not belong to this tender")
    if not (user.can_approve or (req.decision == "request_clarification" and user.can_submit)):
        raise DecisionRejected("unauthorised", f"role {user.role} cannot record a {req.decision} decision")
    existing = s.scalar(select(Approval).where(Approval.run_id == run.id))
    if existing is not None:
        raise DecisionRejected("duplicate", f"a decision was already recorded for this run ({existing.decision} by {existing.reviewer})")
    if run.status != "awaiting_approval":
        raise DecisionRejected("not_pending", f"run is {run.status}, not awaiting approval")
    if run.stale or run.tender_version != tender.version or req.tender_version != tender.version:
        raise DecisionRejected("stale", f"recommendation was made on tender version {run.tender_version}; current version is {tender.version}")
    if req.recommendation_hash != run.recommendation_hash:
        raise DecisionRejected("hash_mismatch", "recommendation hash does not match the pending recommendation")
    rec = (run.result or {}).get("recommendation", {})
    if req.decision == "approve":
        if rec.get("status") == "no_eligible_bid":
            raise DecisionRejected("not_approvable", "there is no eligible bid to approve; reject or request clarification")
        amount = (run.result or {}).get("recommended_acquisition")
        if amount is not None and user.authority_limit_aed is not None and Decimal(str(amount)) > user.authority_limit_aed:
            raise DecisionRejected(
                "authority_limit",
                f"recommended acquisition AED {Decimal(str(amount)):,.2f} exceeds {user.display}'s authority of AED {user.authority_limit_aed:,.2f}",
            )


def record_decision(s: Session, tender: Tender, run: AnalysisRun, user: DemoUser, req: DecisionRequest) -> Approval:
    validate_decision(s, tender, run, user, req)
    a = Approval(
        run_id=run.id,
        tender_id=tender.id,
        tender_version=tender.version,
        recommendation_hash=req.recommendation_hash,
        reviewer=user.username,
        role=user.role,
        authority_limit=user.authority_limit_aed,
        decision=req.decision,
        comment=req.comment,
    )
    s.add(a)
    try:
        s.flush()
    except IntegrityError as e:
        s.rollback()
        raise DecisionRejected("duplicate", "a decision was already recorded for this run") from e
    audit(s, tender.id, user.username, f"approval.{req.decision}", run=run.id, hash=req.recommendation_hash, version=tender.version, role=user.role)
    return a
