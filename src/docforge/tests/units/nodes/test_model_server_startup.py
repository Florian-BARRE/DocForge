# ====== Code Summary ======
# The bounded wait for a STARTING model server (ModelServerStartup), through every caller that uses it:
#   1. the sidecar parsers' run: a sidecar that refuses (older image) or answers 503 "loading" with
#      Retry-After (current image) is waited for and the parse succeeds; one that never comes up fails
#      cleanly after cold_start_wait_seconds, with a message that names no endpoint;
#   2. what must NOT wait: a failed build (503 without Retry-After, /health "unhealthy"), rejected
#      credentials, a wait set to 0, and the search query path of the embedder;
#   3. the bge_server embed provider through the embed node's retry frame (ingest);
#   4. the preflight sweep: it waits out "loading" only when its caller opts in (the worker), and a
#      refused connection still fails fast there (a wrong URL is never slowed down).
# No network and no real sleep: a scripted server answers through httpx.MockTransport on a simulated
# clock that advances only by the (recorded) asyncio.sleep calls.

# ====== Standard Library Imports ======
import asyncio
import json
import uuid

# ====== Third-Party Library Imports ======
import httpx
import pytest

# ====== Internal Project Imports ======
import shared_libs.pipelines.nodes  # noqa: F401 — auto-discovery
from shared_libs.pipelines.base import Group
from shared_libs.pipelines.ingest.nodes.parse.parser.base import BaseParserNode
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.config import (
    ParserPpStructureConfig,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.core import ParserPpStructureNode
from shared_libs.pipelines.nodes.embed.base import EmbedConsumes
from shared_libs.pipelines.nodes.embed.dense_sparse import (
    EmbedDenseSparseConfig,
    EmbedDenseSparseNode,
)
from shared_libs.pipelines.nodes.model_server import ModelServerUnavailableError
from shared_libs.pipelines.nodes.openai_compat import EndpointAuthError, EndpointNotReadyError
from shared_libs.pipelines.reachability import ProbeStatus, ReachabilitySweep
from shared_libs.public_models import Chunk, CollectionContract, IntakeResult

_PADDLE = "http://paddle_server:80"
_BGE = {"kind": "bge_server", "base_url": "http://bge_server:80"}
_PAGE = {"pages": []}
_REAL_ASYNC_CLIENT = httpx.AsyncClient


class _StartingServer:
    """A model server that can serve once ``ready_after`` simulated seconds have passed.

    Before that, ``mode`` sets its work routes and ``health`` its /health (default: same as mode):
    "refuse" (an older image, port closed), "loading" (a current image: /health 503 "loading", work
    routes 503 + Retry-After), "unhealthy" (failed build: /health 503 "unhealthy", work routes 503
    without Retry-After) or "auth" (401 everywhere).
    """

    def __init__(
        self, mode: str, ready_after: float, *, health: str | None = None, retry_after: str = "10"
    ) -> None:
        self.mode, self.health, self.retry_after = mode, health or mode, retry_after
        self.ready_after = ready_after
        self.now = 0.0
        self.sleeps: list[float] = []
        self.requests: list[tuple[str, str]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "_StartingServer":
        transport = httpx.MockTransport(self.__answer)
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda *a, **k: _REAL_ASYNC_CLIENT(*a, **{**k, "transport": transport}),
        )

        async def _sleep(delay: float, *args: object, **kwargs: object) -> None:
            self.sleeps.append(delay)
            self.now += delay

        monkeypatch.setattr(asyncio, "sleep", _sleep)
        return self

    def __answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        is_health = request.url.path == "/health"
        if self.now >= self.ready_after:
            return httpx.Response(200, json={"status": "ok"} if is_health else self.__work(request))
        state = self.health if is_health else self.mode
        if state == "refuse":
            raise httpx.ConnectError("refused", request=request)
        if state == "auth":
            return httpx.Response(401)
        if is_health:
            return httpx.Response(503, json={"status": state, "detail": "http://internal/x"})
        headers = {"Retry-After": self.retry_after} if state == "loading" else {}
        return httpx.Response(503, json={"detail": {"error": "busy"}}, headers=headers)

    @staticmethod
    def __work(request: httpx.Request) -> object:
        if not request.url.path.startswith("/embed"):
            return _PAGE
        inputs = json.loads(request.content)["inputs"]
        dense = [[0.1] * 4 for _ in inputs]
        sparse = [[{"index": 3, "value": 0.7}] for _ in inputs]
        return {"dense": dense, "sparse": sparse}


def _pp_structure(**config: object) -> ParserPpStructureNode:
    return ParserPpStructureNode(
        id="parse", config=ParserPpStructureConfig(base_url=_PADDLE, **config)
    )


def _parse(**config: object) -> object:
    source = IntakeResult(source_hash="h", source_format="pdf", pdf_content=b"%PDF-1.7")
    return asyncio.run(_pp_structure(**config).run(BaseParserNode.Consumes(source=source)))


# ── 1. Sidecar parsers: a starting sidecar is waited for ─────────────────────────


@pytest.mark.parametrize("mode", ["refuse", "loading"])
def test_a_sidecar_starting_for_20_seconds_is_waited_for_and_the_parse_succeeds(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    server = _StartingServer(mode, ready_after=20.0).install(monkeypatch)

    _parse()

    assert server.now >= 20.0  # it really waited for the start
    assert server.requests[-1] == ("POST", ParserPpStructureNode.ENDPOINT)  # the parse succeeded


def test_the_loading_gates_retry_after_is_honoured_before_the_first_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _StartingServer("loading", ready_after=20.0).install(monkeypatch)

    _parse()

    # NetworkRetry's own pauses (1 s, 2 s), then the server's Retry-After (10 s) before polling.
    assert server.sleeps[:3] == [1.0, 2.0, 10.0]


def test_a_huge_retry_after_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("loading", ready_after=20.0, retry_after="86400").install(monkeypatch)

    _parse()

    assert max(server.sleeps) == 30.0


def test_a_sidecar_that_never_starts_fails_cleanly_after_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _StartingServer("refuse", ready_after=600.0).install(monkeypatch)

    with pytest.raises(ModelServerUnavailableError) as raised:
        _parse()

    message = str(raised.value)
    assert "model server unavailable" in message and "300 s" in message
    assert "paddle_server" not in message and "http" not in message  # no endpoint served
    assert 300.0 <= server.now < 310.0  # bounded: the wait, plus NetworkRetry's 3 s


def test_the_bound_is_the_blob_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("refuse", ready_after=600.0).install(monkeypatch)

    with pytest.raises(ModelServerUnavailableError, match="after 30 s"):
        _parse(cold_start_wait_seconds=30)

    assert server.now < 40.0


# ── 2. What never waits ──────────────────────────────────────────────────────────


def test_a_failed_build_is_not_a_start_and_fails_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("unhealthy", ready_after=20.0).install(monkeypatch)

    with pytest.raises(httpx.HTTPStatusError):
        _parse()

    assert ("GET", "/health") not in server.requests  # no wait was started
    assert server.sleeps == [1.0, 2.0]  # only NetworkRetry's own schedule


def test_an_unhealthy_answer_during_the_wait_stops_it_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Refused on the parse route, then /health shows the build failed: waiting cannot fix it.
    server = _StartingServer("refuse", ready_after=600.0, health="unhealthy").install(monkeypatch)

    with pytest.raises(EndpointNotReadyError, match="unhealthy") as raised:
        _parse()

    assert "internal" not in str(raised.value)  # the server's free text is never echoed
    assert server.sleeps == [1.0, 2.0]


def test_rejected_credentials_during_the_wait_stop_it_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _StartingServer("refuse", ready_after=600.0, health="auth").install(monkeypatch)

    with pytest.raises(EndpointAuthError):
        _parse()

    assert server.sleeps == [1.0, 2.0]


def test_a_zero_bound_disables_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("refuse", ready_after=20.0).install(monkeypatch)

    with pytest.raises(httpx.ConnectError):
        _parse(cold_start_wait_seconds=0)

    assert ("GET", "/health") not in server.requests


# ── 3. The bge_server embedder ───────────────────────────────────────────────────

_CONTRACT = CollectionContract(
    collection_id=uuid.uuid4(), name="c", supported_formats=["md"], max_file_size_bytes=1, fields=[]
)
_CHUNKS = [Chunk(chunk_id=f"d#c{n}", ordinal=n, text=f"text {n}") for n in range(3)]


def _embedder() -> EmbedDenseSparseNode:
    return EmbedDenseSparseNode(id="e", config=EmbedDenseSparseConfig(dense=_BGE, sparse=_BGE))


@pytest.mark.parametrize("mode", ["refuse", "loading"])
def test_an_ingest_embed_waits_for_a_starting_bge_server(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    server = _StartingServer(mode, ready_after=60.0).install(monkeypatch)

    produced = asyncio.run(_embedder().run(EmbedConsumes(chunks=_CHUNKS, contract=_CONTRACT)))

    assert server.now >= 60.0
    assert all(item.dense and item.sparse for item in produced.embeddings.items)


def test_an_embed_that_never_gets_its_server_fails_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("refuse", ready_after=3600.0).install(monkeypatch)

    with pytest.raises(ModelServerUnavailableError):
        asyncio.run(_embedder().run(EmbedConsumes(chunks=_CHUNKS, contract=_CONTRACT)))

    assert server.now < 330.0  # one bounded wait, never one per retry or per split half


def test_the_search_query_path_never_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("refuse", ready_after=60.0).install(monkeypatch)

    with pytest.raises(httpx.ConnectError):
        asyncio.run(_embedder().encode_query_dense("query"))

    assert ("GET", "/health") not in server.requests and server.sleeps == []


# ── 4. The preflight sweep ───────────────────────────────────────────────────────


def _sweep(node: object, *, wait_for_startup: bool) -> object:
    results = asyncio.run(
        ReachabilitySweep().sweep(
            Group("g", [node]),  # type: ignore[list-item]
            "ingest",
            wait_for_startup=wait_for_startup,
        )
    )
    return results[0]


@pytest.mark.parametrize("make", [_pp_structure, _embedder], ids=["pp_structure", "embed"])
def test_the_worker_preflight_waits_out_a_loading_server(
    monkeypatch: pytest.MonkeyPatch, make
) -> None:  # noqa: ANN001
    server = _StartingServer("loading", ready_after=40.0).install(monkeypatch)

    result = _sweep(make(), wait_for_startup=True)

    assert result.status is ProbeStatus.OK  # type: ignore[attr-defined]
    assert server.now >= 40.0


def test_the_on_demand_sweep_answers_loading_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("loading", ready_after=40.0).install(monkeypatch)

    result = _sweep(_pp_structure(), wait_for_startup=False)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert "loading" in result.detail  # type: ignore[attr-defined]
    assert server.sleeps == []


def test_the_worker_preflight_still_fails_fast_on_a_refused_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A wrong URL looks the same as an older image starting: preflight never waits for it.
    server = _StartingServer("refuse", ready_after=40.0).install(monkeypatch)

    result = _sweep(_pp_structure(), wait_for_startup=True)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert server.sleeps == []


def test_the_worker_preflight_wait_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("loading", ready_after=3600.0).install(monkeypatch)

    result = _sweep(_pp_structure(cold_start_wait_seconds=60), wait_for_startup=True)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert "model server unavailable" in result.detail  # type: ignore[attr-defined]
    assert 60.0 <= server.now < 70.0
