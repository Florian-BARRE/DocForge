# ====== Code Summary ======
# ModelServerCall — a document sent to a model server is resent only when it never reached the
# server's work:
#   1. the classification: a refused/timed-out connection and the loading gate's 503 are resent; a
#      read timeout, a cut connection, a 5xx, a busy server's 503 are not; a busy 503 is not a start;
#   2. the scenario it exists for: the server is killed while it parses the document, then restarts —
#      the node fails at once, with the document computed once, no wait and no second send;
#   3. the bound, over every script of three outcomes: the server computes the document at most once,
#      nothing is sent after a request that reached it, and the requests stay within max_requests.
# No network and no real sleep: support/scripted_server.py answers on a simulated clock.

# ====== Standard Library Imports ======
import asyncio
import itertools
from collections.abc import Callable

# ====== Third-Party Library Imports ======
import httpx
import pytest
from support.scripted_server import OUTCOMES, REACHED_WORK, ScriptedServer

# ====== Internal Project Imports ======
import shared_libs.pipelines.nodes  # noqa: F401 — auto-discovery
from shared_libs.pipelines.ingest.nodes.parse.parser.base import BaseParserNode
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.config import (
    ParserPpStructureConfig,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.core import ParserPpStructureNode
from shared_libs.pipelines.nodes.model_server import (
    LOADING_ERROR,
    ModelServerCall,
    ModelServerStartup,
)
from shared_libs.pipelines.nodes.ocr.base import OcrConsumes
from shared_libs.pipelines.nodes.ocr.paddle.config import OcrPaddleConfig
from shared_libs.pipelines.nodes.ocr.paddle.core import OcrPaddleNode
from shared_libs.public_models import FigureItem, IntakeResult

_PADDLE = "http://paddle_server:80"
_REQUEST = httpx.Request("POST", f"{_PADDLE}/layout-parsing")
_DEFAULT_MAX_RETRIES = ParserPpStructureConfig(base_url=_PADDLE).max_retries


def _status(status: int, body: object, headers: dict[str, str] | None = None) -> Exception:
    response = httpx.Response(status, json=body, headers=headers, request=_REQUEST)
    return httpx.HTTPStatusError(f"HTTP {status}", request=_REQUEST, response=response)


def _parse() -> object:
    node = ParserPpStructureNode(id="parse", config=ParserPpStructureConfig(base_url=_PADDLE))
    source = IntakeResult(source_hash="h", source_format="pdf", pdf_content=b"%PDF-1.7")
    return asyncio.run(node.run(BaseParserNode.Consumes(source=source)))


def _ocr() -> object:
    node = OcrPaddleNode(id="ocr", config=OcrPaddleConfig(base_url=_PADDLE))
    return asyncio.run(node.run(OcrConsumes(figure=FigureItem(block_id="f1", image=b"png"))))


_NODES: dict[str, Callable[[], object]] = {"parser.pp_structure": _parse, "ocr.paddle": _ocr}


# ── 1. What is resent, what is a start ───────────────────────────────────────────

_LOADING = {"detail": {"error": LOADING_ERROR}}
_BUSY = {"detail": {"error": "server overloaded — try again shortly"}}
_RETRY_AFTER = {"Retry-After": "10"}

_NEVER_DELIVERED: dict[str, Exception] = {
    "connect refused": httpx.ConnectError("refused", request=_REQUEST),
    "connect timeout": httpx.ConnectTimeout("slow", request=_REQUEST),
    "pool timeout": httpx.PoolTimeout("no connection", request=_REQUEST),
    "503 loading": _status(503, _LOADING, _RETRY_AFTER),
}
_MAY_HAVE_REACHED: dict[str, Exception] = {
    "read timeout": httpx.ReadTimeout("slow", request=_REQUEST),
    "connection cut": httpx.RemoteProtocolError("Server disconnected"),
    "read error": httpx.ReadError("reset", request=_REQUEST),
    "write error": httpx.WriteError("broken pipe", request=_REQUEST),
    "503 busy": _status(503, _BUSY, _RETRY_AFTER),
    "503 failed build": _status(503, {"detail": {"error": "model failed to load"}}),
    "503 loading text without Retry-After": _status(503, _LOADING),
    "500": _status(500, {"detail": {"error": "internal error"}}),
    "429": _status(429, {}),
}


@pytest.mark.parametrize("name", sorted(_NEVER_DELIVERED))
def test_a_request_that_never_reached_the_server_is_resent(name: str) -> None:
    assert ModelServerCall.never_delivered(_NEVER_DELIVERED[name])


@pytest.mark.parametrize("name", sorted(_MAY_HAVE_REACHED))
def test_a_request_that_may_have_reached_the_server_is_never_resent(name: str) -> None:
    assert not ModelServerCall.never_delivered(_MAY_HAVE_REACHED[name])


def test_a_busy_server_is_not_a_start_but_the_loading_gate_is() -> None:
    assert ModelServerStartup.is_starting(_status(503, _LOADING, _RETRY_AFTER))
    assert not ModelServerStartup.is_starting(_status(503, _BUSY, _RETRY_AFTER))
    response = httpx.Response(503, text="<html>", headers=_RETRY_AFTER, request=_REQUEST)
    not_json = httpx.HTTPStatusError("HTTP 503", request=_REQUEST, response=response)
    assert not ModelServerStartup.is_starting(not_json)  # a proxy's page is not the gate


# ── 2. Killed while parsing, then restarted ──────────────────────────────────────


@pytest.mark.parametrize("node", sorted(_NODES))
def test_a_server_killed_while_computing_is_never_sent_the_document_again(
    monkeypatch: pytest.MonkeyPatch, node: str
) -> None:
    # The first request kills the server; it then restarts (refused, then loading, then ready).
    server = ScriptedServer(["kill", "refuse", "refuse", "loading", "ok"], ready_after=60.0)
    server.install(monkeypatch)

    with pytest.raises(httpx.RemoteProtocolError):
        _NODES[node]()

    assert server.work == ["kill"]  # computed once, never sent again
    assert server.health_probes == 0 and server.sleeps == []  # no wait for the restart


@pytest.mark.parametrize("node", sorted(_NODES))
def test_a_read_timeout_is_never_resent(monkeypatch: pytest.MonkeyPatch, node: str) -> None:
    server = ScriptedServer(["timeout", "ok"]).install(monkeypatch)

    with pytest.raises(httpx.ReadTimeout):
        _NODES[node]()

    assert server.work == ["timeout"]  # the server is still computing it: no second copy


@pytest.mark.parametrize("node", sorted(_NODES))
def test_a_busy_server_is_neither_waited_for_nor_resent(
    monkeypatch: pytest.MonkeyPatch, node: str
) -> None:
    server = ScriptedServer(["busy", "ok"]).install(monkeypatch)

    with pytest.raises(httpx.HTTPStatusError):
        _NODES[node]()

    assert server.work == ["busy"] and server.health_probes == 0


def test_a_server_down_then_killed_after_its_restart_computes_the_document_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Down at first (waited for), sent once it is ready, killed by it again: the node fails there.
    server = ScriptedServer(["refuse"] * 6 + ["kill", "ok"], ready_after=60.0)
    server.install(monkeypatch)

    with pytest.raises(httpx.RemoteProtocolError):
        _parse()

    assert server.work[-1] == "kill" and server.computed == 1
    assert server.health_probes > 0  # the start was waited for
    assert "ok" not in server.work


def test_a_starting_server_is_still_waited_for_and_then_sent_the_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = ScriptedServer(["loading"] * 3 + ["ok"], ready_after=30.0).install(monkeypatch)

    _parse()

    assert server.work == ["loading", "loading", "loading", "ok"] and server.now >= 30.0


# ── 3. The bound ─────────────────────────────────────────────────────────────────

_SCRIPTS = [list(script) for script in itertools.product(OUTCOMES, repeat=3)]


@pytest.mark.parametrize("script", _SCRIPTS, ids="-".join)
def test_a_document_is_computed_at_most_once_and_the_requests_are_bounded(
    monkeypatch: pytest.MonkeyPatch, script: list[str]
) -> None:
    server = ScriptedServer(script, ready_after=30.0).install(monkeypatch)
    call = ModelServerCall(
        startup=ModelServerStartup(
            node_kind="pp_structure",
            base_url=_PADDLE,
            api_key="",
            wait_seconds=300.0,
            probe_timeout_seconds=5.0,
        ),
        base_url=_PADDLE,
        timeout_seconds=300.0,
        max_retries=_DEFAULT_MAX_RETRIES,
        retry_backoff_seconds=1.0,
        label="parser 'pp_structure'",
    )

    async def _post(client: httpx.AsyncClient) -> object:
        response = await client.post("/layout-parsing", content=b"%PDF-1.7")
        response.raise_for_status()
        return response.json()

    try:
        asyncio.run(call.run(_post))
    except Exception:  # noqa: BLE001, S110 — the bound holds whether the call fails or not
        pass

    assert server.computed <= 1
    reached = [n for n, outcome in enumerate(server.work) if outcome in REACHED_WORK]
    assert not reached or reached[0] == len(server.work) - 1  # nothing sent after it reached work
    assert len(server.work) <= call.max_requests()
