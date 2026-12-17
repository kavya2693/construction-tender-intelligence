import json

import httpx
import pytest

from tender_intelligence.integrations.azure import AzureDisabled, AzureSearchClient, AzureSettings, DocumentIntelligenceClient


def test_adapters_refuse_when_disabled() -> None:
    cfg = AzureSettings(enabled=False, search_endpoint="https://x.invalid", search_index="i", search_api_key="k")
    with pytest.raises(AzureDisabled):
        AzureSearchClient(cfg)


def test_adapters_refuse_when_not_configured() -> None:
    with pytest.raises(AzureDisabled):
        DocumentIntelligenceClient(AzureSettings(enabled=True))


def test_search_request_shape_without_network() -> None:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers["api-key"]
        return httpx.Response(200, json={"value": [{"id": "1"}]})

    cfg = AzureSettings(enabled=True, search_endpoint="https://example.invalid/", search_index="tenders", search_api_key="k")
    hits = AzureSearchClient(cfg, transport=httpx.MockTransport(handler)).search("installation", 3, tender_id="ab'c")
    assert hits == [{"id": "1"}]
    assert seen["url"].startswith("https://example.invalid/indexes/tenders/docs/search?api-version=")
    assert seen["body"] == {"search": "installation", "top": 3, "filter": "tender_id eq 'abc'"}
