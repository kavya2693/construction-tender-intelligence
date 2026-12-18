from decimal import Decimal

import pytest

from tender_intelligence.extraction import parsers


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1350 kg", Decimal("1350")), ("18 persons", Decimal("1350")), ("1,600 kg", Decimal("1600"))],
)
def test_load_units(text: str, expected: Decimal) -> None:
    parsed = parsers.load_kg(text)
    assert parsed is not None and Decimal(str(parsed[0])) == expected


def test_speed_from_metres_per_minute() -> None:
    parsed = parsers.speed_ms("240 m/min")
    assert parsed is not None and parsed[0] == Decimal("4.00")


def test_capacity_and_efficiency_conversions() -> None:
    kw = parsers.capacity_kw("412 TR")
    assert kw is not None and kw[0] == Decimal("1449.0") and "TR" in (kw[1] or "")
    cop = parsers.cop("EER 19.4")
    assert cop is not None and cop[0] == Decimal("5.69")


def test_durations_convert_to_weeks() -> None:
    assert parsers.duration_weeks("140 days from loa")[0] == 20  # type: ignore[index]
    assert parsers.duration_weeks("13 weeks after delivery")[0] == 13  # type: ignore[index]


def test_amounts_are_decimal_and_unknown_stays_none() -> None:
    assert parsers.money_values("AED 4,208,500.00") == [Decimal("4208500.00")]
    assert parsers.money_values("(45,000.00) credit") == [Decimal("-45000.00")]
    assert parsers.money_values("to be advised") == []
