# ====== Code Summary ======
# Unit tests for ErrorTranslatingMCPServer / translate_sdk_errors (finding 361): a failed SDK call
# must surface the API's own error detail — not just the opaque status code — to the calling LLM,
# bounded, and never a body the API did not shape (a proxy page) nor a transport exception's text.
# Built via build_mcp (not a bare MCPServer) so the real registration path (ErrorTranslatingMCPServer)
# is exercised, then driven through mcp.call_tool to also cover MCPServer's own wrapping layer.

from __future__ import annotations

# ====== Standard Library Imports ======
import json
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest
from docforge_sdk import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncClient,
    NotFoundError,
)
from mcp.server.mcpserver.exceptions import ToolError

# ====== Internal Project Imports ======
from libs.server import build_mcp
from libs.tool_error_messages import MAX_MESSAGE_CHARS

CID = "11111111-1111-1111-1111-111111111111"
# What a proxy answering in the API's place returns: an HTML page naming internal hosts.
_PROXY_PAGE = (
    "<!DOCTYPE HTML><html><head><title>Notification: DNS Failure</title></head><body>"
    "The host internal-gw-01.corp.example could not be resolved. Proxy/9.1</body></html>" * 20
)


def _build_with_failing_get_collection(exc: Exception) -> AsyncClient:
    """Build an AsyncClient whose sdk.collections.get always raises the given exception."""
    sdk = AsyncClient("http://localhost:8000")
    sdk.collections.get = AsyncMock(side_effect=exc)  # type: ignore[method-assign]
    return sdk


async def test_api_status_error_body_detail_reaches_the_tool_error() -> None:
    """A 404 with a JSON {"detail": ...} body surfaces that detail, not just the status code."""
    sdk = _build_with_failing_get_collection(
        NotFoundError(
            "API request failed with status 404",
            status_code=404,
            body={"detail": "Collection 11111111-1111-1111-1111-111111111111 not found."},
        )
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    message = str(excinfo.value)
    assert "404" in message
    assert "Collection 11111111-1111-1111-1111-111111111111 not found." in message


async def test_api_status_error_structured_detail_reaches_the_tool_error() -> None:
    """A structured JSON detail (a dict with a public code and message) is relayed as well."""
    sdk = _build_with_failing_get_collection(
        APIStatusError(
            "API request failed with status 429",
            status_code=429,
            body={"detail": {"code": "queue_saturated", "message": "Retry later."}},
        )
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    assert "queue_saturated" in str(excinfo.value)


async def test_a_provider_quota_refusal_is_relayed_as_the_api_json() -> None:
    """A 503 provider_quota_exhausted reaches the model as the API's JSON (code, resume_at, scope)."""
    detail = {
        "code": "provider_quota_exhausted",
        "detail": "The provider quota of the collection's query embedder is used up.",
        "resume_at": "2026-12-04T17:12:30+00:00",
        "scope": {"model": "openweight-embeddings", "window": "day"},
    }
    sdk = _build_with_failing_get_collection(
        APIStatusError(
            "API request failed with status 503", status_code=503, body={"detail": detail}
        )
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    message = str(excinfo.value)
    prefix = "DocForge API error 503: "
    assert prefix in message
    assert json.loads(message.split(prefix, 1)[1]) == detail


@pytest.mark.parametrize(
    "body",
    [
        _PROXY_PAGE,
        {"error": "upstream connect error", "upstream": "internal-gw-01.corp.example"},
        ["internal-gw-01.corp.example"],
    ],
)
async def test_a_body_not_shaped_by_the_api_is_never_relayed(body: object) -> None:
    """
    A 502/503 answered by a proxy or gateway in front of the API (an HTML page, a JSON body without
    `detail`) never reaches the LLM: its host names and banner stay in the server log.
    """
    sdk = _build_with_failing_get_collection(
        APIStatusError("API request failed with status 503", status_code=503, body=body)
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    message = str(excinfo.value)
    assert "DocForge API error 503" in message
    assert "internal-gw-01" not in message
    assert "<html" not in message.lower()
    assert len(message) < 300


async def test_a_huge_api_detail_is_bounded() -> None:
    """Even the API's own detail is capped, so one error never floods the LLM's context."""
    sdk = _build_with_failing_get_collection(
        NotFoundError(
            "API request failed with status 404", status_code=404, body={"detail": "x" * 50_000}
        )
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    assert len(str(excinfo.value)) <= MAX_MESSAGE_CHARS + 100


async def test_pydantic_validation_error_building_a_typed_model_is_translated() -> None:
    """
    A malformed nested dict (here: create_collection's `fields`, built into FieldSpec at the tool
    boundary) raises a bare pydantic ValidationError BEFORE any SDK call — must still surface as
    an actionable ToolError, not MCPServer's generic unhandled-exception path.
    """
    sdk = AsyncClient("http://localhost:8000")
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool(
            "create_collection",
            {
                "name": "demo",
                "supported_formats": ["pdf"],
                "max_file_size_bytes": 1_000_000,
                # Missing the required `field_type` — FieldSpec(**field) raises ValidationError.
                "fields": [{"field_name": "author"}],
            },
        )

    message = str(excinfo.value)
    assert "field_type" in message
    assert "Invalid argument or response field(s)" in message


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (APITimeoutError(""), "DocForge API timed out"),
        (
            APIConnectionError("[Errno 11001] getaddrinfo failed for internal-api.corp.example"),
            "unreachable",
        ),
    ],
)
async def test_a_transport_failure_gets_a_fixed_message(exc: Exception, expected: str) -> None:
    """
    A network-level failure (no HTTP response) yields a fixed, useful message: a timeout used to
    surface as "DocForge API unreachable: " with nothing after it, and the transport text (host
    names, TLS or proxy details) is for the server log, not the LLM.
    """
    sdk = _build_with_failing_get_collection(exc)
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    message = str(excinfo.value)
    assert expected in message
    assert "corp.example" not in message
    assert not message.rstrip().endswith(":")


async def test_a_huge_validation_input_is_bounded() -> None:
    """The value echoed for an invalid field is capped (a whole response object can land there)."""
    sdk = AsyncClient("http://localhost:8000")
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool(
            "create_collection",
            {
                "name": "demo",
                "supported_formats": ["pdf"],
                "max_file_size_bytes": 1_000_000,
                "fields": [{"field_name": "author", "field_type": "y" * 50_000}],
            },
        )

    message = str(excinfo.value)
    assert "field_type" in message
    assert len(message) <= MAX_MESSAGE_CHARS + 100


@pytest.mark.parametrize("status", ["canceled", "unknown"])
async def test_an_undeclared_filter_status_is_refused_before_the_sdk_call(status: str) -> None:
    """A wrong status in query_documents' filter is an invalid argument, never sent as "unknown"."""
    sdk = AsyncClient("http://localhost:8000")
    query_mock = AsyncMock()
    sdk.corpus.query = query_mock  # type: ignore[method-assign]
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool(
            "query_documents", {"collection_id": CID, "filter": {"status": [status]}}
        )

    message = str(excinfo.value)
    assert "Invalid argument or response field(s)" in message
    assert "status" in message
    query_mock.assert_not_awaited()


async def test_a_traceback_in_a_dict_detail_is_not_relayed() -> None:
    """The API's debug-mode 500 detail carries a traceback: its error is relayed, not the trace."""
    sdk = _build_with_failing_get_collection(
        APIStatusError(
            "API request failed with status 500",
            status_code=500,
            body={"detail": {"error": "boom", "traceback": "File /app/x.py", "function": "f"}},
        )
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    message = str(excinfo.value)
    assert "boom" in message
    assert "traceback" not in message and "/app/x.py" not in message


async def test_a_plain_text_500_is_not_blamed_on_a_proxy() -> None:
    """The API's own unhandled 500 (plain text) gets a neutral message, not "a proxy answered"."""
    sdk = _build_with_failing_get_collection(
        APIStatusError(
            "API request failed with status 500", status_code=500, body="Internal Server Error"
        )
    )
    mcp = build_mcp(sdk)

    with pytest.raises(ToolError) as excinfo:
        await mcp.call_tool("get_collection", {"collection_id": CID})

    message = str(excinfo.value)
    assert "no DocForge error detail" in message
    assert "did not come from" not in message
