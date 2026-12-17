from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import yaml

from ..settings import get_settings

MILLION = Decimal(1_000_000)


class PricingUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Price:
    model: str
    input: Decimal
    cached_input: Decimal
    output: Decimal
    source_url: str
    retrieved_on: str

    def cost(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> Decimal:
        """output_tokens already includes reasoning tokens; they are counted once here."""
        uncached = max(0, input_tokens - cached_tokens)
        return (Decimal(uncached) * self.input + Decimal(cached_tokens) * self.cached_input + Decimal(output_tokens) * self.output) / MILLION

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "input_per_1m": str(self.input),
            "cached_input_per_1m": str(self.cached_input),
            "output_per_1m": str(self.output),
            "source_url": self.source_url,
            "retrieved_on": self.retrieved_on,
        }


def load_price(model: str) -> Price:
    path = get_settings().config_dir / "pricing.yaml"
    try:
        data = yaml.safe_load(path.read_text())
    except OSError as e:
        raise PricingUnavailable("pricing file unavailable") from e
    entry = (data.get("models") or {}).get(model)
    if entry is None:
        raise PricingUnavailable(f"no verified price for model {model!r}")
    if not entry.get("available", False):
        raise PricingUnavailable(f"model {model!r} is marked unavailable: {entry.get('note', '')}")
    return Price(
        model, Decimal(str(entry["input"])), Decimal(str(entry["cached_input"])), Decimal(str(entry["output"])), data["source_url"], str(data["retrieved_on"])
    )


def estimate_tokens(text: str) -> int:
    """Conservative: about 3 characters per token for English and JSON."""
    return math.ceil(len(text) / 3) + 16
