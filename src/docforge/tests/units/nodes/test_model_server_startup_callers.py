# ====== Code Summary ======
# The bounded wait for a STARTING model server in the callers that make MANY calls per node run:
#   1. ocr.paddle (one call per crop): a starting sidecar is waited for once, every concurrent crop
#      joins that one wait, and a sidecar that never comes back costs the bound once per node run,
#      not once per crop; its preflight waits too (startup_wait_seconds);
#   2. the bge_server embed slot (one call per batch): waited for on ingest, also with
#      max_retries = 0, once per node run, never for a busy server, and never on the search query path;
#   3. cold_start_wait_seconds is bounded (0 to 3600) at blob validation.
# No network and no real sleep: support/starting_server.py answers on a simulated clock.

# ====== Standard Library Imports ======
import asyncio
import uuid

# ====== Third-Party Library Imports ======
import httpx
import pydantic
import pytest
from support.starting_server import StartingServer

# ====== Internal Project Imports ======
import shared_libs.pipelines.nodes  # noqa: F401 — auto-discovery
from shared_libs.pipelines.base import Group
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.config import (
    ParserPpStructureConfig,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.core import ParserPpStructureNode
from shared_libs.pipelines.nodes.embed.base import EmbedConsumes
from shared_libs.pipelines.nodes.embed.dense_sparse import (
    EmbedDenseSparseConfig,
    EmbedDenseSparseNode,
)
from shared_libs.pipelines.nodes.embed.providers.bge_server import BgeServerProviderConfig
from shared_libs.pipelines.nodes.model_server import ModelServerUnavailableError
from shared_libs.pipelines.nodes.ocr.paddle.config import OcrPaddleConfig
from shared_libs.pipelines.nodes.ocr.paddle.core import OcrPaddleNode
from shared_libs.pipelines.reachability import ProbeStatus, ReachabilitySweep
from shared_libs.public_models import Chunk, CollectionContract

_BGE = {"kind": "bge_server", "base_url": "http://bge_server:80"}
_CONTRACT = CollectionContract(
    collection_id=uuid.uuid4(), name="c", supported_formats=["md"], max_file_size_bytes=1, fields=[]
)
_CHUNKS = [Chunk(chunk_id=f"d#c{n}", ordinal=n, text=f"text {n}") for n in range(3)]


# ── 1. ocr.paddle ────────────────────────────────────────────────────────────────


def _ocr() -> OcrPaddleNode:
    return OcrPaddleNode(id="ocr", config=OcrPaddleConfig())


async def _read_crops(node: OcrPaddleNode, crops: int) -> list[object]:
    """Read ``crops`` crops concurrently on ONE node (one node run), keeping each outcome."""
    return await asyncio.gather(
        *(node._read(b"png", "en") for _ in range(crops)),  # noqa: SLF001 — the per-crop call
        return_exceptions=True,
    )


@pytest.mark.parametrize("mode", ["refuse", "loading"])
async def test_ocr_crops_share_one_wait_for_a_starting_sidecar(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    server = StartingServer(mode, ready_after=30.0).install(monkeypatch)

    readings = await _read_crops(_ocr(), crops=8)

    assert readings == [("read", 0.9)] * 8
    assert server.now < 60.0  # one wait for all eight crops, not one after another


async def test_ocr_that_never_gets_its_sidecar_pays_the_bound_once_per_node_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = StartingServer("refuse", ready_after=36000.0).install(monkeypatch)
    node = _ocr()

    first = await _read_crops(node, crops=4)
    later = await _read_crops(node, crops=4)  # crops of the same run, after the wait gave up

    assert all(isinstance(outcome, ModelServerUnavailableError) for outcome in first)
    assert all(isinstance(outcome, httpx.ConnectError) for outcome in later)  # no new wait
    assert server.now < 300.0 + 30.0  # the bound once, plus NetworkRetry's seconds


def test_the_ocr_preflight_waits_out_a_loading_sidecar(monkeypatch: pytest.MonkeyPatch) -> None:
    # pp_structure and ocr.paddle on the same loading paddle_server: both wait, neither fails.
    server = StartingServer("loading", ready_after=40.0).install(monkeypatch)
    parser_config = ParserPpStructureConfig(base_url="http://paddle_server:80")

    nodes = [_ocr(), ParserPpStructureNode(id="parse", config=parser_config)]
    results = asyncio.run(
        ReachabilitySweep().sweep(Group("g", nodes), "ingest", startup_wait_budget_seconds=1800.0)
    )

    assert [result.status for result in results] == [ProbeStatus.OK, ProbeStatus.OK]
    assert server.now >= 40.0


# ── 2. The bge_server embedder ───────────────────────────────────────────────────


def _embedder(**slot: object) -> EmbedDenseSparseNode:
    bge = {**_BGE, **slot}
    return EmbedDenseSparseNode(id="e", config=EmbedDenseSparseConfig(dense=bge, sparse=bge))


def _embed(node: EmbedDenseSparseNode) -> object:
    return asyncio.run(node.run(EmbedConsumes(chunks=_CHUNKS, contract=_CONTRACT)))


@pytest.mark.parametrize("mode", ["refuse", "loading"])
@pytest.mark.parametrize("max_retries", [3, 0])
def test_an_ingest_embed_waits_for_a_starting_bge_server(
    monkeypatch: pytest.MonkeyPatch, mode: str, max_retries: int
) -> None:
    server = StartingServer(mode, ready_after=60.0).install(monkeypatch)

    produced = _embed(_embedder(max_retries=max_retries))

    assert server.now >= 60.0
    assert all(item.dense and item.sparse for item in produced.embeddings.items)  # type: ignore[attr-defined]


def test_an_embed_that_never_gets_its_server_fails_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    server = StartingServer("refuse", ready_after=3600.0).install(monkeypatch)

    with pytest.raises(ModelServerUnavailableError):
        _embed(_embedder())

    assert server.now < 330.0  # one bounded wait, never one per retry or per split half


def test_a_server_that_stays_busy_after_its_wait_spends_the_retry_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # bge_server's full queue answers 503 + Retry-After like the loading gate, while /health is 200:
    # the wait returns at once, and the retries must still run out instead of looping.
    server = StartingServer("loading", ready_after=36000.0, health="ready").install(monkeypatch)

    with pytest.raises(httpx.HTTPStatusError):
        _embed(_embedder())

    assert server.count("POST", "/embed_all") <= 2 * (1 + 3)  # per frame: the budget + one rejoin


def test_a_busy_server_is_not_a_start_for_the_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    # bge_server's full queue (503 "server overloaded" + Retry-After) is retried as an overload,
    # within the budget, and never joins the startup wait.
    server = StartingServer("busy", ready_after=36000.0, health="ready").install(monkeypatch)

    with pytest.raises(httpx.HTTPStatusError):
        _embed(_embedder())

    assert ("GET", "/health") not in server.requests
    assert server.count("POST", "/embed_all") == 1 + 3  # the retry budget, no rejoin


def test_the_search_query_path_never_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    server = StartingServer("refuse", ready_after=60.0).install(monkeypatch)

    with pytest.raises(httpx.ConnectError):
        asyncio.run(_embedder().encode_query_dense("query"))

    assert ("GET", "/health") not in server.requests and server.sleeps == []


def test_the_embed_preflight_waits_out_a_loading_server(monkeypatch: pytest.MonkeyPatch) -> None:
    server = StartingServer("loading", ready_after=40.0).install(monkeypatch)

    results = asyncio.run(
        ReachabilitySweep().sweep(
            Group("g", [_embedder()]), "ingest", startup_wait_budget_seconds=1800.0
        )
    )

    assert results[0].status is ProbeStatus.OK
    assert server.now >= 40.0


# ── 3. The knob's bounds ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("config_class", [OcrPaddleConfig, BgeServerProviderConfig])
@pytest.mark.parametrize("value", [-1, 3601])
def test_cold_start_wait_seconds_is_bounded_at_validation(config_class: type, value: int) -> None:
    with pytest.raises(pydantic.ValidationError):
        config_class(base_url="http://x:80", cold_start_wait_seconds=value)
