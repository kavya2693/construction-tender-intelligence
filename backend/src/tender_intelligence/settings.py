from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(REPO_DIR / ".env",), env_file_encoding="utf-8", extra="ignore")

    app_mode: Literal["offline", "mock", "live"] = "offline"
    llm_provider: Literal["openai"] = "openai"
    openai_model: str = "gpt-5-mini"
    openai_api_key: SecretStr = SecretStr("")
    live_calls_enabled: bool = False
    llm_max_budget_usd: Decimal = Decimal("4.00")
    llm_max_iterations: int = 5
    llm_max_tool_calls: int = 8
    llm_max_input_tokens: int = 12000
    llm_max_output_tokens: int = 2000
    llm_timeout_seconds: float = 45

    database_url: str = "postgresql+psycopg://tender:tender@127.0.0.1:5433/tender_intelligence"
    storage_dir: Path = REPO_DIR / "var" / "storage"
    ledger_floor_path: Path = REPO_DIR / "var" / "llm_ledger_floor.jsonl"
    embedding_model_dir: Path = REPO_DIR / "models" / "potion-base-8M"
    config_dir: Path = BACKEND_DIR / "config"
    max_upload_bytes: int = 25 * 1024 * 1024
    cors_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:3101", "http://localhost:3101"])
    # Rejects requests addressed to any other host name (DNS rebinding). "testserver" is the test client.
    allowed_hosts: list[str] = Field(default_factory=lambda: ["127.0.0.1", "localhost", "backend", "testserver"])

    @field_validator("llm_max_budget_usd")
    @classmethod
    def _positive(cls, v: Decimal) -> Decimal:
        if v < 0:
            raise ValueError("budget must be non-negative")
        return v

    @property
    def sync_database_url(self) -> str:
        return self.database_url

    @property
    def psycopg_url(self) -> str:
        return self.database_url.replace("postgresql+psycopg://", "postgresql://")

    def public_view(self) -> dict[str, object]:
        """Settings safe to show in the UI. The key is reported only as present or absent."""
        return {
            "app_mode": self.app_mode,
            "llm_provider": self.llm_provider,
            "openai_model": self.openai_model,
            "api_key_configured": bool(self.openai_api_key.get_secret_value()),
            "live_calls_enabled": self.live_calls_enabled,
            "llm_max_budget_usd": str(self.llm_max_budget_usd),
            "llm_max_iterations": self.llm_max_iterations,
            "llm_max_tool_calls": self.llm_max_tool_calls,
            "llm_max_input_tokens": self.llm_max_input_tokens,
            "llm_max_output_tokens": self.llm_max_output_tokens,
            "llm_timeout_seconds": self.llm_timeout_seconds,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
