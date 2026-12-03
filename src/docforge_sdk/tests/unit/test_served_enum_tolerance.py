# ====== Code Summary ======
# The enums the API serves in documents and health responses parse every value the server sends today
# (DocumentStatus "cancelled", ProbeStatus "blocked") and any value a newer server adds (as UNKNOWN),
# so one row with a new status never fails a whole document page or a collection's health probe.

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
import httpx
import pytest
import respx

# ====== Local Project Imports ======
from docforge_sdk import AsyncClient, Client
from docforge_sdk.models._shared import DocumentStatus
from docforge_sdk.models.health import (
    CollectionHealthResponse,
    HealthVerdict,
    ProbeStatus,
    ProviderProbeResult,
)

BASE = "http://test"
API = f"{BASE}/api/v1"
CID = "22222222-2222-2222-2222-222222222222"
DID = "33333333-3333-3333-3333-333333333333"


def _document(status: str) -> dict[str, Any]:
    return {
        "id": DID,
        "filename": "a.pdf",
        "format": "pdf",
        "status": status,
        "page_count": 3,
        "file_size": 10,
        "created_at": "2026-01-01T00:00:00Z",
        "title": "A",
        "language": "en",
        "enabled": True,
    }


def _provider(status: str) -> dict[str, Any]:
    return {
        "node_id": "embed_query",
        "kind": "bge_server",
        "family": "embed",
        "side": "search",
        "status": status,
        "endpoint": None,
        "detail": None,
        "latency_ms": None,
    }


def _health(verdict: str, provider_status: str) -> dict[str, Any]:
    return {
        "collection_id": CID,
        "verdict": verdict,
        "reason": "A provider is refused by the egress allowlist.",
        "checked_at": "2026-01-03T00:00:00Z",
        "ingest": {"buildable": True, "build_error": None, "providers": []},
        "search": {
            "buildable": True,
            "search_operational": "degraded",
            "build_error": None,
            "providers": [_provider(provider_status)],
            "index": {"vector_count": 0, "last_ingest_at": None},
        },
    }


@respx.mock
async def test_a_cancelled_document_does_not_fail_the_page() -> None:
    respx.get(f"{API}/collections/{CID}/documents").mock(
        return_value=httpx.Response(200, json=[_document("done"), _document("cancelled")])
    )
    async with AsyncClient(BASE) as client:
        result = await client.explorer.list_documents(CID)
    assert [row.status for row in result] == [DocumentStatus.DONE, DocumentStatus.CANCELLED]


@respx.mock
def test_sync_list_documents_maps_a_future_status_to_unknown() -> None:
    respx.get(f"{API}/collections/{CID}/documents").mock(
        return_value=httpx.Response(200, json=[_document("a_future_status")])
    )
    with Client(BASE) as client:
        result = client.explorer.list_documents(CID)
    assert result[0].status is DocumentStatus.UNKNOWN


@respx.mock
async def test_a_blocked_provider_does_not_fail_the_health_probe() -> None:
    respx.get(f"{API}/collections/{CID}/health").mock(
        return_value=httpx.Response(200, json=_health("degraded", "blocked"))
    )
    async with AsyncClient(BASE) as client:
        result = await client.collections.health(CID)
    assert isinstance(result, CollectionHealthResponse)
    assert result.search.providers[0].status is ProbeStatus.BLOCKED


def test_a_future_verdict_and_probe_status_parse_as_unknown() -> None:
    result = CollectionHealthResponse.model_validate(_health("a_future_verdict", "a_future_status"))
    assert result.verdict is HealthVerdict.UNKNOWN
    assert result.search.providers[0].status is ProbeStatus.UNKNOWN


@pytest.mark.parametrize("value", ["pending", "processing", "done", "failed", "cancelled"])
def test_every_served_document_status_parses_to_its_member(value: str) -> None:
    assert DocumentStatus(value).value == value


@pytest.mark.parametrize(
    "value", ["ok", "unreachable", "auth_failed", "blocked", "not_configured", "skipped"]
)
def test_every_served_probe_status_parses_to_its_member(value: str) -> None:
    assert ProviderProbeResult.model_validate(_provider(value)).status.value == value
