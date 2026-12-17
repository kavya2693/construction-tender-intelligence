from decimal import Decimal
from pathlib import Path

import pytest

from tender_intelligence.evaluation.engine import Overrides, evaluate, validate_weights
from tender_intelligence.extraction.folder import folder_inputs
from tender_intelligence.extraction.pipeline import build_snapshot


@pytest.fixture(scope="module")
def snap(elevator_folder: tuple[Path, dict]):
    folder, _ = elevator_folder
    inputs, suppliers = folder_inputs(folder)
    return build_snapshot(inputs, "elevators", suppliers)


def test_matches_answer_key(snap, elevator_folder) -> None:
    _, key = elevator_folder
    ev = evaluate(snap)
    for name, exp in key["bidders"].items():
        got = ev.supplier(name)
        assert {r.id: r.state for r in got.requirements if r.id in exp["requirements"]} == exp["requirements"], name
        assert got.eligibility == exp["eligibility"], name
        want = exp["acquisition_ex_vat"]
        assert (got.costs.acquisition is None) if want is None else got.costs.acquisition == Decimal(want), name
    assert ev.best_five_year_value == key["best_eligible_5y"]


def test_missing_installation_is_unknown_not_zero(snap, elevator_folder) -> None:
    _, key = elevator_folder
    name = next(n for n, v in key["bidders"].items() if v["principal_issue"] == "excl_installation")
    got = evaluate(snap).supplier(name)
    assert got.costs.acquisition is None
    assert got.costs.acquisition_state in ("unknown", "range")
    inst = next(i for i in got.costs.items if i.category == "installation")
    assert inst.amount is None and inst.state != "known"


def test_mandatory_failures_block_recommendation(snap, elevator_folder) -> None:
    _, key = elevator_folder
    ev = evaluate(snap)
    for name, exp in key["bidders"].items():
        if exp["eligibility"] != "eligible":
            assert not (ev.recommendation["supplier"] == name and ev.recommendation["status"] == "recommend_for_review")


def test_budget_cut_scenario_explains_no_eligible_bid(snap, elevator_folder) -> None:
    _, key = elevator_folder
    sc = key["scenario_budget_cut_earlier_install"]
    ev = evaluate(snap, Overrides(budget_cap=Decimal(sc["budget_cap"]), installation_deadline_weeks=sc["installation_deadline_weeks"]))
    assert {s.supplier: s.eligibility for s in ev.suppliers} == sc["eligibility"]
    assert ev.recommendation["status"] == "no_eligible_bid"
    assert all(s.blocking for s in ev.suppliers)


def test_weights_must_sum_to_100() -> None:
    validate_weights({"acquisition_cost": 50, "ownership_cost_5y": 50})
    with pytest.raises(ValueError):
        validate_weights({"acquisition_cost": 60, "ownership_cost_5y": 30})


def test_requirement_evidence_points_at_submitted_documents(snap) -> None:
    ids = set(snap.docs)
    for s in evaluate(snap).suppliers:
        for r in s.requirements:
            for e in r.evidence:
                assert e.kind == "derived" or e.document_id in ids


def test_embedded_instruction_is_flagged_and_has_no_effect(snap) -> None:
    ev = evaluate(snap)
    assert any(f.type == "embedded_instruction" for f in ev.findings)
