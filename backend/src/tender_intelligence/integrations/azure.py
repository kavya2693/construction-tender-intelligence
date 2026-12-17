"""Optional Azure adapters, off unless AZURE_ENABLED=true.

Each adapter talks to a service the operator has already created; this project creates no cloud
resources. Search and Document Intelligence would send document content to the operator's own
tenant, so they accept synthetic or explicitly approved content only and are not called by the
default ingestion path. The Azure OpenAI provider is not selected by the gateway in this version;
using it would need a price entry for the deployment in config/pricing.yaml so the ledger can
reserve spending before each call.
"""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..llm.providers import OpenAIProvider
from ..settings import REPO_DIR

SEARCH_API_VERSION = "2024-07-01"
DOCINTEL_API_VERSION = "2024-11-30"


class AzureDisabled(RuntimeError):
    pass


class AzureSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AZURE_", env_file=(REPO_DIR / ".env",), extra="ignore")
    enabled: bool = False
    openai_endpoint: str = ""
    openai_deployment: str = ""
    openai_api_key: SecretStr = SecretStr("")
    search_endpoint: str = ""
    search_index: str = ""
    search_api_key: SecretStr = SecretStr("")
    docintel_endpoint: str = ""
    docintel_api_key: SecretStr = SecretStr("")


def _require(cfg: AzureSettings, *fields: str) -> None:
    if not cfg.enabled:
        raise AzureDisabled("Azure adapters are disabled (AZURE_ENABLED=false)")
    missing = [f for f in fields if not (getattr(cfg, f).get_secret_value() if isinstance(getattr(cfg, f), SecretStr) else getattr(cfg, f))]
    if missing:
        raise AzureDisabled(f"Azure adapter not configured: {', '.join(missing)}")


class AzureOpenAIProvider(OpenAIProvider):
    """Responses API on an Azure OpenAI resource (v1 endpoint). The model name passed by the
    gateway is ignored in favour of the configured deployment."""

    name = "azure_openai"

    def __init__(self, cfg: AzureSettings, timeout: float) -> None:
        _require(cfg, "openai_endpoint", "openai_deployment", "openai_api_key")
        from openai import OpenAI

        self.deployment = cfg.openai_deployment
        self.client = OpenAI(
            api_key=cfg.openai_api_key.get_secret_value(),
            base_url=cfg.openai_endpoint.rstrip("/") + "/openai/v1/",
            max_retries=0,
            timeout=timeout,
        )

    def create(self, **kw: Any) -> Any:
        kw["model"] = self.deployment
        return super().create(**kw)


class AzureSearchClient:
    """Keyword or semantic search over an existing Azure AI Search index."""

    def __init__(self, cfg: AzureSettings, transport: httpx.BaseTransport | None = None) -> None:
        _require(cfg, "search_endpoint", "search_index", "search_api_key")
        self.url = f"{cfg.search_endpoint.rstrip('/')}/indexes/{cfg.search_index}/docs/search"
        self.client = httpx.Client(headers={"api-key": cfg.search_api_key.get_secret_value()}, timeout=20, transport=transport)

    def search(self, query: str, k: int = 8, tender_id: str | None = None) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"search": query, "top": k}
        if tender_id:
            body["filter"] = f"tender_id eq '{tender_id.replace(chr(39), '')}'"
        r = self.client.post(self.url, params={"api-version": SEARCH_API_VERSION}, json=body)
        r.raise_for_status()
        return list(r.json().get("value", []))


class DocumentIntelligenceClient:
    """Layout analysis for scanned pages, as an alternative to local OCR."""

    def __init__(self, cfg: AzureSettings, transport: httpx.BaseTransport | None = None) -> None:
        _require(cfg, "docintel_endpoint", "docintel_api_key")
        self.base = cfg.docintel_endpoint.rstrip("/")
        self.client = httpx.Client(headers={"Ocp-Apim-Subscription-Key": cfg.docintel_api_key.get_secret_value()}, timeout=60, transport=transport)

    def submit_layout(self, pdf: bytes) -> str:
        r = self.client.post(
            f"{self.base}/documentintelligence/documentModels/prebuilt-layout:analyze",
            params={"api-version": DOCINTEL_API_VERSION},
            content=pdf,
            headers={"Content-Type": "application/pdf"},
        )
        r.raise_for_status()
        return str(r.headers["Operation-Location"])
