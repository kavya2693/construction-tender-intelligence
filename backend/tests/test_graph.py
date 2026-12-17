"""Durable workflow: a paused run survives a process restart and resumes from its checkpoint."""

from sqlalchemy import func, select

from tender_intelligence import graph
from tender_intelligence.db.models import AnalysisRun, InvestigationStep
from tender_intelligence.db.session import reset_caches, session_scope


def test_pause_restart_resume(seeded) -> None:
    tid, _, _ = seeded
    run_id = graph.start_run(tid, "amira.buyer", pause_before_investigation=True)
    with session_scope() as s:
        run = s.get(AnalysisRun, run_id)
        assert run is not None and run.status == "paused"
        steps_before = s.scalar(select(func.count()).select_from(InvestigationStep).where(InvestigationStep.run_id == run_id))
    assert (graph.pending_interrupt(run_id) or {}).get("type") == "pause"

    graph.reset_graph()  # drop the compiled graph and connection pool, as a restart would
    reset_caches()

    graph.resume_run(run_id, {"actor": "amira.buyer"})
    with session_scope() as s:
        run = s.get(AnalysisRun, run_id)
        assert run is not None and run.status == "awaiting_approval"
        nodes = list(s.scalars(select(InvestigationStep.node).where(InvestigationStep.run_id == run_id).order_by(InvestigationStep.seq)))
    assert nodes.count("extraction") == 1  # work before the pause is not repeated
    assert "investigation" in nodes and nodes[-1] == "recommendation"
    assert steps_before < len(nodes)


def test_reject_and_request_clarification_end_the_run(seeded) -> None:
    from fastapi.testclient import TestClient

    from tender_intelligence.api import app

    tid, _, _ = seeded
    c = TestClient(app)
    for decision, status in (("reject", "rejected"), ("request_clarification", "clarification_requested")):
        run = c.post(f"/api/tenders/{tid}/runs", json={}, headers={"X-Demo-User": "amira.buyer"}).json()
        who = "lina.director" if decision == "reject" else "amira.buyer"
        r = c.post(
            f"/api/tenders/{tid}/runs/{run['id']}/decision",
            json={"decision": decision, "recommendation_hash": run["recommendation_hash"], "tender_version": run["tender_version"]},
            headers={"X-Demo-User": who},
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == status
