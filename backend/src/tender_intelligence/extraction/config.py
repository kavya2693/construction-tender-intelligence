from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from ..settings import get_settings


class AttributeConfig(BaseModel):
    id: str | None = None
    label: str
    unit: str
    parser: str
    header_hints: list[str]
    requirement: str = "info"  # mandatory | preferred | info
    compare: str = ">="


class StatementConfig(BaseModel):
    label: str
    applies_when_group_flag: str
    positive_patterns: list[str]


class CategoryConfig(BaseModel):
    category: str
    label: str
    group_label: str = "Group"
    attributes: dict[str, AttributeConfig]
    compliance_statements: dict[str, StatementConfig] = Field(default_factory=dict)
    technical_bonus_patterns: dict[str, list[str]] = Field(default_factory=dict)


@lru_cache
def load_category(name: str) -> CategoryConfig:
    path: Path = get_settings().config_dir / "categories" / f"{name}.yaml"
    if not path.exists():
        raise ValueError(f"unknown category {name!r}")
    return CategoryConfig.model_validate(yaml.safe_load(path.read_text()))


def available_categories() -> list[str]:
    return sorted(p.stem for p in (get_settings().config_dir / "categories").glob("*.yaml"))
