# ====== Code Summary ======
# The bounded wait for a STARTING model server (ModelServerStartup) in the sidecar parsers and in the
# preflight sweep (ocr.paddle and the embedder: test_model_server_startup_callers.py):
#   1. a sidecar that refuses (older image) or answers 503 "loading" with Retry-After (current image)
#      is waited for and the parse succeeds; one that never comes up fails cleanly after
#      cold_start_wait_seconds, with a message that names no endpoint; polls never come closer than
#      1 s, whatever Retry-After says;
#   2. what must NOT wait: a failed build (503 without Retry-After, /health "unhealthy"), rejected
#      credentials, a wait set to 0;
#   3. the preflight sweep: it waits out "loading" only within the budget its caller gives (the
#      worker: what is left of the job's timeout), and a refused connection still fails fast there.
# No network and no real sleep: support/starting_server.py answers on a simulated clock.

# ====== Standard Library Imports ======
import asyncio

# ====== Third-Party Library Imports ======
import httpx
import pytest
from support.starting_server import StartingServer

# ====== Internal Project Imports ======
import shared_libs.pipelines.nodes  # noqa: F401 — auto-discovery
from shared_libs.pipelines.base import Group
from shared_libs.pipelines.ingest.nodes.parse.parser.base import BaseParserNode
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.config import (
    ParserPpStructureConfig,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.core import ParserPpStructureNode
from shared_libs.pipelines.nodes.model_server import (
    ModelServerStartup,
    ModelServerUnavailableError,
)
from shared_libs.pipelines.nodes.openai_compat import (
    EndpointAuthError,
    EndpointNotReadyError,
    EndpointStartingError,
)
from shared_libs.pipelines.reachability import ProbeStatus, ReachabilitySweep
from shared_libs.public_models import IntakeResult

_PADDLE = "http://paddle_server:80"
_StartingServer = StartingServer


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
    assert server.count("POST", ParserPpStructureNode.ENDPOINT) == 1  # no resend: never recovers
    assert server.sleeps == []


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


async def test_a_zero_retry_after_on_the_probe_is_raised_to_the_minimum_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _sleep(delay: float, *args: object, **kwargs: object) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _sleep)
    probes = 0

    async def _loading() -> None:
        nonlocal probes
        probes += 1
        raise EndpointStartingError("loading", 0.0)

    with pytest.raises(ModelServerUnavailableError):
        await ModelServerStartup.poll(
            _loading, node_kind="k", wait_seconds=10.0, tolerate_unreachable=False
        )

    assert probes <= 10 / 1.0 + 1
    assert min(sleeps) >= 1.0


# ── 4. The preflight sweep ───────────────────────────────────────────────────────


def _sweep(node: object, *, budget: float) -> object:
    results = asyncio.run(
        ReachabilitySweep().sweep(
            Group("g", [node]),  # type: ignore[list-item]
            "ingest",
            startup_wait_budget_seconds=budget,
        )
    )
    return results[0]


def test_the_worker_preflight_waits_out_a_loading_server(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("loading", ready_after=40.0).install(monkeypatch)

    result = _sweep(_pp_structure(), budget=1800.0)

    assert result.status is ProbeStatus.OK  # type: ignore[attr-defined]
    assert server.now >= 40.0


def test_the_on_demand_sweep_answers_loading_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("loading", ready_after=40.0).install(monkeypatch)

    result = _sweep(_pp_structure(), budget=0.0)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert "loading" in result.detail  # type: ignore[attr-defined]
    assert server.sleeps == []


def test_the_worker_preflight_still_fails_fast_on_a_refused_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A wrong URL looks the same as an older image starting: preflight never waits for it.
    server = _StartingServer("refuse", ready_after=40.0).install(monkeypatch)

    result = _sweep(_pp_structure(), budget=1800.0)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert server.sleeps == []


def test_the_worker_preflight_wait_is_bounded_by_the_node(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _StartingServer("loading", ready_after=3600.0).install(monkeypatch)

    result = _sweep(_pp_structure(cold_start_wait_seconds=60), budget=1800.0)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert "unavailable" in result.detail and "cold_start_wait_seconds" in result.detail  # type: ignore[attr-defined]
    assert 60.0 <= server.now < 70.0


def test_the_worker_preflight_wait_is_bounded_by_the_job_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _StartingServer("loading", ready_after=3600.0).install(monkeypatch)

    result = _sweep(_pp_structure(), budget=45.0)

    assert result.status is ProbeStatus.UNREACHABLE  # type: ignore[attr-defined]
    assert "after 45 s (the job timeout)" in result.detail  # type: ignore[attr-defined]
    assert 45.0 <= server.now < 50.0
