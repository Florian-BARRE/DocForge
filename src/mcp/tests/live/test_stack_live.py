# ====== Code Summary ======
# Live smoke of the MCP server of a RUNNING stack (the full-stack workflow, or a local dev-cpu
# stack). The bearer gate refuses an anonymous request, then an agent journey runs entirely over MCP
# tools: create a throwaway collection (light preset), upload a Markdown note as bytes, wait for its
# ingestion, find it with search_collection, delete the collection. It proves the chain MCP server →
# DocForge API → worker → BGE embeddings → Qdrant search end to end.
#
# Skipped unless MCP_LIVE_URL is set (the fast gate has no stack). Once it is set nothing skips: an
# unreachable server, a refused token or a failed ingestion fails the test.
#
# Environment:
#   MCP_LIVE_URL     the streamable-HTTP endpoint, e.g. http://127.0.0.1:10048/mcp
#   DOCFORGE_TOKEN   a DocForge API key allowed to create collections (the stack's root token in CI)

from __future__ import annotations

# ====== Standard Library Imports ======
import base64
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

# ====== Third-Party Library Imports ======
import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent

LIVE_URL = os.environ.get("MCP_LIVE_URL", "")
TOKEN = os.environ.get("DOCFORGE_TOKEN", "")

pytestmark = pytest.mark.skipif(not LIVE_URL, reason="MCP_LIVE_URL unset: no running stack")

# The journey's tools: a server missing one of them is a broken catalogue, not a smoke failure.
JOURNEY_TOOLS = {
    "create_collection",
    "upload_document_bytes",
    "wait_for_job",
    "search_collection",
    "delete_collection",
}
# A cold worker (docling + BGE-M3 on a CPU runner) can take minutes on its first document.
INGEST_TIMEOUT_S = 900.0
# wait_for_job blocks at most 240 s per call; poll in slices well under the client read timeout.
WAIT_SLICE_S = 120.0
TERMINAL_JOB_STATES = {"done", "failed", "cancelled"}
# A word no other document holds, so a hit on it can only come from this note.
MARKER = "quillwort"
NOTE = f"""# Harbour lantern protocol

Every keeper of the north harbour lantern logs each fog signal in the {MARKER} ledger, with the
time, the visibility in metres and the vessel that answered.

## Maintenance

The lantern lens is cleaned every Monday; a cracked lens is replaced within two days.
"""
QUERY = f"Where do lantern keepers log fog signals? {MARKER} ledger"


class McpJourney:
    """The agent journey's tool calls over one MCP session, each result decoded from its text."""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def tool_names(self) -> set[str]:
        """Return the names the server lists."""
        return {tool.name for tool in (await self._client.list_tools()).tools}

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        """Call one tool and return its first text block; a tool error fails with its text."""
        result = await self._client.call_tool(name, arguments)
        assert isinstance(result, CallToolResult)
        text = next(block.text for block in result.content if isinstance(block, TextContent))
        assert not result.is_error, f"{name} failed: {text}"
        return text

    async def call_json(self, name: str, arguments: dict[str, Any]) -> Any:
        """Call one tool whose result is (compact) JSON text and decode it."""
        return json.loads(await self.call(name, arguments))

    async def wait_done(self, job_id: str) -> dict[str, Any]:
        """Wait for an ingestion job, slice by slice, until it is terminal or the budget is spent."""
        deadline = time.monotonic() + INGEST_TIMEOUT_S
        while True:
            job: dict[str, Any] = await self.call_json(
                "wait_for_job", {"job_id": job_id, "timeout_s": WAIT_SLICE_S}
            )
            if job["status"] in TERMINAL_JOB_STATES or time.monotonic() > deadline:
                return job


@asynccontextmanager
async def live_journey() -> AsyncIterator[McpJourney]:
    """An MCP session on the live server, authenticated with the stack's token.

    Opened inside the test (not as an async fixture): the session's cancel scopes must be entered
    and exited by the same task.
    """
    assert TOKEN, "DOCFORGE_TOKEN is unset: the live MCP smoke needs an API key"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx2.AsyncClient(headers=headers, timeout=300.0) as http:
        async with Client(streamable_http_client(LIVE_URL, http_client=http)) as client:
            yield McpJourney(client)


def test_a_request_without_bearer_is_refused() -> None:
    response = httpx.post(
        LIVE_URL,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": "application/json, text/event-stream"},
        timeout=30.0,
    )

    assert response.status_code == 401


async def test_an_agent_ingests_and_finds_a_document_over_mcp() -> None:
    async with live_journey() as journey:
        assert JOURNEY_TOOLS <= await journey.tool_names()
        collection = await journey.call_json(
            "create_collection",
            {
                "name": f"mcp-smoke-{uuid.uuid4().hex[:8]}",
                "supported_formats": ["md"],
                "max_file_size_bytes": 1_000_000,
                "preset": "light",
            },
        )
        try:
            accepted = await journey.call_json(
                "upload_document_bytes",
                {
                    "collection_id": collection["id"],
                    "filename": "harbour-lantern.md",
                    "content_base64": base64.b64encode(NOTE.encode()).decode(),
                },
            )
            job = await journey.wait_done(accepted["job_id"])
            assert job["status"] == "done", f"ingestion ended {job['status']}: {job}"

            found = await journey.call_json(
                "search_collection",
                {"collection_id": collection["id"], "query": QUERY, "limit": 5, "format": "json"},
            )

            hits = found["hits"]
            assert hits, f"no hit for {QUERY!r}"
            assert hits[0]["document_id"] == accepted["document_id"]
            assert MARKER in hits[0]["text"]
        finally:
            await journey.call("delete_collection", {"collection_id": collection["id"]})
