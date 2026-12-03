# ====== Code Summary ======
# Preflight of the nodes that call a model server: the server must be able to SERVE, not only answer.
#
# The model servers (bge_server, paddle_server, mineru_server, dots_ocr_server) open their port before
# their model is built and answer ``/health`` with 503 ("loading", or "unhealthy" after a failed build)
# until they can serve. ``EndpointReachability.check_ready`` therefore requires a 200: a 503 raises the
# named ``EndpointNotReadyError`` (an ``EndpointUnreachableError``, so the sweep reports the node
# unreachable) before any spend. The plain ``check`` keeps its "any answer is reachable" rule (gotenberg).

import asyncio
from collections.abc import Callable

import httpx
import pytest

from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.config import (
    ParserPpStructureConfig,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.pp_structure.core import ParserPpStructureNode
from shared_libs.pipelines.nodes.embed.providers.bge_server import (
    BgeServerProvider,
    BgeServerProviderConfig,
)
from shared_libs.pipelines.nodes.ocr.paddle.config import OcrPaddleConfig
from shared_libs.pipelines.nodes.ocr.paddle.core import OcrPaddleNode
from shared_libs.pipelines.nodes.openai_compat.preflight import (
    EndpointAuthError,
    EndpointNotReadyError,
    EndpointReachability,
    EndpointStartingError,
    EndpointUnreachableError,
)
from shared_libs.pipelines.search.nodes.rerank.cross_encoder.core import RerankCrossEncoderNode

_LOADING = {"status": "loading", "ready": False, "load": {"state": "loading"}}
_UNHEALTHY = {"status": "unhealthy", "ready": False, "load": {"state": "failed"}}


class _HealthResponse:
    """A /health answer: a status code and an optional JSON body."""

    def __init__(self, status_code: int, body: object = None, headers: dict | None = None) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = httpx.Headers(headers or {})

    def json(self) -> object:
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


def _health_client(
    *,
    status_code: int,
    body: object = None,
    calls: list[str] | None = None,
    response_headers: dict | None = None,
):
    """A stand-in for httpx.AsyncClient whose GET answers the given /health."""

    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None: ...

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *exc: object) -> None: ...

        async def get(self, url: str, headers: dict | None = None) -> _HealthResponse:
            if calls is not None:
                calls.append(url)
            return _HealthResponse(status_code, body, response_headers)

    return _Client


def _check_ready() -> None:
    asyncio.run(
        EndpointReachability.check_ready(
            node_kind="parser.pp_structure", base_url="http://paddle:80"
        )
    )


# ── check_ready ────────────────────────────────────────────────────────────────


def test_a_200_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=200, calls=calls))

    _check_ready()

    assert calls == ["http://paddle:80/health"]


@pytest.mark.parametrize(("body", "reason"), [(_LOADING, "loading"), (_UNHEALTHY, "unhealthy")])
def test_a_503_is_not_ready_and_names_the_servers_status(
    monkeypatch: pytest.MonkeyPatch, body: dict, reason: str
) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=503, body=body))

    with pytest.raises(EndpointNotReadyError, match=rf"not ready .*HTTP 503, {reason}\)"):
        _check_ready()


def test_loading_is_the_starting_state_with_the_servers_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # "loading" is the one not-ready state worth waiting for: a named subclass carrying the hint.
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _health_client(status_code=503, body=_LOADING, response_headers={"Retry-After": "7"}),
    )

    with pytest.raises(EndpointStartingError) as raised:
        _check_ready()

    assert raised.value.retry_after_seconds == 7.0


@pytest.mark.parametrize("value", ["", "soon", "-3", "Wed, 21 Oct 2026 07:28:00 GMT"])
def test_a_missing_or_unusable_retry_after_reads_as_none(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    headers = {"Retry-After": value} if value else None
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _health_client(status_code=503, body=_LOADING, response_headers=headers),
    )

    with pytest.raises(EndpointStartingError) as raised:
        _check_ready()

    assert raised.value.retry_after_seconds is None


def test_unhealthy_is_not_a_start(monkeypatch: pytest.MonkeyPatch) -> None:
    # A failed build never recovers by itself: it must not be mistaken for a start and waited for.
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=503, body=_UNHEALTHY))

    with pytest.raises(EndpointNotReadyError) as raised:
        _check_ready()

    assert not isinstance(raised.value, EndpointStartingError)


def test_not_ready_is_an_unreachable_endpoint_for_its_handlers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=503, body=_LOADING))

    with pytest.raises(EndpointUnreachableError):
        _check_ready()


@pytest.mark.parametrize(
    "body", [None, {"status": "secret detail from http://internal/x"}, ["not", "a", "dict"]]
)
def test_an_unknown_body_names_no_reason_and_echoes_nothing(
    monkeypatch: pytest.MonkeyPatch, body: object
) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=503, body=body))

    with pytest.raises(EndpointNotReadyError) as raised:
        _check_ready()

    assert "(HTTP 503)" in str(raised.value)
    assert "internal" not in str(raised.value)


def test_rejected_credentials_stay_an_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=401))

    with pytest.raises(EndpointAuthError, match="credentials rejected"):
        _check_ready()


def test_the_plain_check_still_accepts_any_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    # gotenberg and the hosted providers keep the "the host answered" rule.
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=503, body=_LOADING))

    asyncio.run(EndpointReachability.check(node_kind="gotenberg", base_url="http://g:3000"))


# ── The nodes that call a model server ─────────────────────────────────────────

_NODES: dict[str, Callable[[], object]] = {
    "parser.pp_structure (sidecar_base)": lambda: ParserPpStructureNode(
        id="p", config=ParserPpStructureConfig(base_url="http://paddle_server:80")
    ),
    "embed bge_server provider": lambda: BgeServerProvider(
        BgeServerProviderConfig(base_url="http://bge_server:80")
    ),
    "ocr.paddle": lambda: OcrPaddleNode(
        id="o", config=OcrPaddleConfig(base_url="http://paddle_server:80")
    ),
    "rerank.cross_encoder": lambda: RerankCrossEncoderNode(
        id="r", config=RerankCrossEncoderNode.Config()
    ),
}


@pytest.mark.parametrize("make", list(_NODES.values()), ids=list(_NODES))
@pytest.mark.parametrize("body", [_LOADING, _UNHEALTHY], ids=["loading", "unhealthy"])
def test_a_model_server_that_cannot_serve_fails_the_preflight(
    monkeypatch: pytest.MonkeyPatch, make: Callable[[], object], body: dict
) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=503, body=body))

    with pytest.raises(EndpointNotReadyError):
        asyncio.run(make().preflight())  # type: ignore[attr-defined]


@pytest.mark.parametrize("make", list(_NODES.values()), ids=list(_NODES))
def test_a_ready_model_server_passes_the_preflight(
    monkeypatch: pytest.MonkeyPatch, make: Callable[[], object]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(httpx, "AsyncClient", _health_client(status_code=200, calls=calls))

    asyncio.run(make().preflight())  # type: ignore[attr-defined]

    assert calls and calls[0].endswith("/health")
