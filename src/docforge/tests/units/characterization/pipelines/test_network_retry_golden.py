# ====== Code Summary ======
# Characterization of how the network nodes REFUSE and RETRY today (safety net for the quota-aware and
# cold-start work on NetworkRetry and the direct-HTTP nodes). Four goldens, no network:
#   1. which provider errors NetworkRetry calls transient (httpx and openai surfaces, by class/status);
#   2. the pause schedule of NetworkRetry.run for a few (max_retries, backoff) pairs;
#   3. the timeout/retry defaults every registered node Config ships with (the knobs a preset inherits);
#   4. end to end through each direct-HTTP node's public ``run`` (the four sidecar parsers, ocr.paddle,
#      gotenberg)
#      with its DEFAULT config against a provider that always fails one way: how many POSTs reach it
#      (NetworkRetry attempts x the pool's one connect-phase replay), the pauses, and what is raised.
# Tests nodes/test_network_retry.py pins the attempt-count contract; this file freezes the whole
# behaviour. A drifted golden is a behaviour decision to review (support/golden_file.py), never a test
# to fix.

# ====== Standard Library Imports ======
import asyncio
from collections.abc import Awaitable, Callable

# ====== Third-Party Library Imports ======
import httpx
import httpx2
import openai
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ActionNode
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.ingest.nodes.intake.converter.gotenberg.config import (
    ConverterGotenbergConfig,
)
from shared_libs.pipelines.ingest.nodes.intake.converter.gotenberg.core import (
    ConverterGotenbergNode,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.base import BaseParserNode
from shared_libs.pipelines.nodes.ocr.base import OcrConsumes
from shared_libs.pipelines.nodes.ocr.paddle.config import OcrPaddleConfig
from shared_libs.pipelines.nodes.ocr.paddle.core import OcrPaddleNode
from shared_libs.pipelines.nodes.retry import NetworkRetry
from shared_libs.pipelines.registry import NodeRegistry
from shared_libs.pipelines.search import SearchPipeline
from shared_libs.public_models import FigureItem, IntakeResult, SourceDocument, SourceProbe

# ====== Local Project Imports ======
from .support.failing_http import HTTP_FAILURES, FailingProvider, HttpFailure, SleepRecorder
from .support.golden_file import GoldenFile
from .support.sidecar_cases import CASES

RETRY_GOLDEN = GoldenFile("network_retry.json")

# The timeout / retry knobs a node Config may declare (inherited from TimeoutConfig/TimeoutRetryConfig,
# ModelServerStartupConfig, or re-declared per family).
RETRY_KNOBS = (
    "timeout_seconds",
    "preflight_timeout_seconds",
    "max_retries",
    "retry_backoff_seconds",
    "cold_start_wait_seconds",
)

_HTTPX_REQUEST = httpx.Request("POST", "http://provider.invalid/route")
_OPENAI_REQUEST = httpx2.Request("POST", "http://provider.invalid/v1/chat/completions")


def _httpx_status(status: int) -> httpx.HTTPStatusError:
    response = httpx.Response(status, request=_HTTPX_REQUEST)
    return httpx.HTTPStatusError(f"HTTP {status}", request=_HTTPX_REQUEST, response=response)


def _openai_status(error_class: type[openai.APIStatusError], status: int) -> Exception:
    response = httpx2.Response(status, request=_OPENAI_REQUEST)
    return error_class(f"HTTP {status}", response=response, body=None)


# Every error surface a network node raises through: raw httpx (direct-HTTP nodes), the openai SDK
# (chat/embeddings nodes), the stdlib timeout and a plain programming error.
ERRORS: dict[str, Callable[[], Exception]] = {
    "httpx.ConnectError": lambda: httpx.ConnectError("refused", request=_HTTPX_REQUEST),
    "httpx.ConnectTimeout": lambda: httpx.ConnectTimeout("slow", request=_HTTPX_REQUEST),
    "httpx.ReadTimeout": lambda: httpx.ReadTimeout("slow", request=_HTTPX_REQUEST),
    "httpx.RemoteProtocolError": lambda: httpx.RemoteProtocolError("closed"),
    **{
        f"httpx.HTTPStatusError.{s}": (lambda s=s: _httpx_status(s))
        for s in (400, 401, 403, 404, 408, 409, 413, 422, 429, 500, 501, 502, 503, 504)
    },
    "httpx2.ConnectError": lambda: httpx2.ConnectError("refused"),
    "openai.APITimeoutError": lambda: openai.APITimeoutError(request=_OPENAI_REQUEST),
    "openai.APIConnectionError": lambda: openai.APIConnectionError(request=_OPENAI_REQUEST),
    "openai.RateLimitError": lambda: _openai_status(openai.RateLimitError, 429),
    "openai.InternalServerError": lambda: _openai_status(openai.InternalServerError, 503),
    "openai.BadRequestError": lambda: _openai_status(openai.BadRequestError, 400),
    "openai.AuthenticationError": lambda: _openai_status(openai.AuthenticationError, 401),
    "openai.PermissionDeniedError": lambda: _openai_status(openai.PermissionDeniedError, 403),
    "openai.NotFoundError": lambda: _openai_status(openai.NotFoundError, 404),
    "openai.UnprocessableEntityError": lambda: _openai_status(openai.UnprocessableEntityError, 422),
    "TimeoutError": lambda: TimeoutError("deadline"),
    "ValueError": lambda: ValueError("bad payload"),
}


def test_transient_classification_matches_its_golden() -> None:
    RETRY_GOLDEN.check(
        "is_transient",
        {name: NetworkRetry.is_transient(factory()) for name, factory in ERRORS.items()},
    )


@pytest.mark.parametrize(
    ("max_retries", "backoff"), [(0, 1.0), (2, 1.0), (3, 0.5), (5, 2.0)], ids=str
)
async def test_pause_schedule_matches_its_golden(
    monkeypatch: pytest.MonkeyPatch, max_retries: int, backoff: float
) -> None:
    sleeps = SleepRecorder()
    sleeps.install(monkeypatch)
    attempts = 0

    async def _always_rate_limited() -> None:
        nonlocal attempts
        attempts += 1
        raise _httpx_status(429)

    with pytest.raises(httpx.HTTPStatusError):
        await NetworkRetry.run(
            _always_rate_limited,
            max_retries=max_retries,
            retry_backoff_seconds=backoff,
            label="characterization",
        )
    RETRY_GOLDEN.check(
        f"schedule.max_retries={max_retries}.backoff={backoff}",
        {"attempts": attempts, "pauses": sleeps.pauses},
    )


def _registered_node_classes() -> list[type[ActionNode]]:
    """Every PRODUCT node class of every family (the facades' imports register them all).

    The registry is process-global and other unit tests register their own stand-in nodes into it;
    only the classes defined under ``shared_libs`` belong to the product, so only they are kept.
    """
    assert IngestPipeline.presets() and SearchPipeline.presets()
    classes = [
        NodeRegistry.get(family, kind)
        for family in sorted(NodeRegistry.families())
        for kind in sorted(NodeRegistry.kinds(family))
    ]
    return [
        node_class for node_class in classes if node_class.__module__.startswith("shared_libs.")
    ]


def test_retry_defaults_of_every_node_config_match_their_golden() -> None:
    defaults: dict[str, dict[str, object]] = {}
    for node_class in _registered_node_classes():
        config_class = getattr(node_class, "Config", None)
        model_fields = getattr(config_class, "model_fields", {})
        knobs = {knob: model_fields[knob].default for knob in RETRY_KNOBS if knob in model_fields}
        if knobs:
            defaults[f"{NodeRegistry.family_of(node_class)}.{node_class.KIND}"] = knobs
    RETRY_GOLDEN.check("node_config_defaults", defaults)


def _sidecar_runs() -> dict[str, Callable[[], Awaitable[object]]]:
    """Each direct-HTTP node, built with its default config, as a zero-arg ``run`` on one document."""
    runs: dict[str, Callable[[], Awaitable[object]]] = {}
    engines = {case.engine: case for case in CASES.values()}  # one case per sidecar engine
    for case in engines.values():
        node = case.node_class(
            id="parse", config=case.config_class(base_url="http://sidecar.invalid:80")
        )
        source = IntakeResult(source_hash="h", source_format="pdf", pdf_content=b"%PDF-1.7")
        runs[f"parser.{case.node_class.KIND}"] = lambda node=node, source=source: node.run(
            BaseParserNode.Consumes(source=source)
        )
    gotenberg = ConverterGotenbergNode(
        id="convert", config=ConverterGotenbergConfig(base_url="http://gotenberg.invalid:3000")
    )
    docx = SourceDocument(filename="report.docx", content=b"docx-bytes", metadata={})
    probe = SourceProbe(
        format="docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        file_size=len(b"docx-bytes"),
    )
    ocr = OcrPaddleNode(id="ocr", config=OcrPaddleConfig(base_url="http://sidecar.invalid:80"))
    figure = FigureItem(block_id="f1", image=b"png")
    runs["ocr.paddle"] = lambda: ocr.run(OcrConsumes(figure=figure))
    runs["converter.gotenberg"] = lambda: gotenberg.run(
        ConverterGotenbergNode.Consumes(source=docx, probe=probe)
    )
    return runs


NODE_RUNS = sorted(_sidecar_runs())


@pytest.mark.parametrize("node_name", NODE_RUNS)
@pytest.mark.parametrize("failure", HTTP_FAILURES, ids=lambda failure: failure.name)
def test_direct_http_node_refusal_matches_its_golden(
    monkeypatch: pytest.MonkeyPatch, node_name: str, failure: HttpFailure
) -> None:
    provider = FailingProvider(failure)
    provider.install(monkeypatch)
    sleeps = SleepRecorder()
    sleeps.install(monkeypatch)
    with pytest.raises(Exception) as raised:  # noqa: PT011 — the raised class IS the snapshot
        asyncio.run(_sidecar_runs()[node_name]())
    RETRY_GOLDEN.check(
        f"refusal.{node_name}.{failure.name}",
        {
            "posts": provider.posts,
            "pauses": sleeps.pauses,
            "raised": f"{type(raised.value).__module__}.{type(raised.value).__name__}",
        },
    )
