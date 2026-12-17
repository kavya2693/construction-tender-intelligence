import argparse
from pathlib import Path
from typing import Any

import pytest

from tender_intelligence import cli, evalharness


def _run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: dict[str, Any]) -> None:
    monkeypatch.setattr(evalharness, "run_mock", lambda: result)
    monkeypatch.setattr(evalharness, "write", lambda mode, res: tmp_path / f"{mode}.json")
    cli.cmd_eval(argparse.Namespace(mode="mock"))


def test_failed_case_exits_non_zero(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, tmp_path, {"status": "complete", "metrics": [{"name": "Control cases", "numerator": 6, "denominator": 7}]})
    assert e.value.code and "failed" in str(e.value.code)


def test_evaluation_that_did_not_run_exits_non_zero(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, tmp_path, {"status": "pending", "note": "no seeded elevator tender"})
    assert e.value.code and "did not run" in str(e.value.code)


def test_all_cases_passing_exits_normally(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _run(monkeypatch, tmp_path, {"status": "complete", "metrics": [{"name": "Control cases", "numerator": 7, "denominator": 7}]})
