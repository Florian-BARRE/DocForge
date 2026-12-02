# ====== Code Summary ======
# Characterization of the LLM chat path's refusals (safety net for the quota-aware work on the
# OpenAI-compatible nodes). The OpenAI-compatible LLM node hands its ``max_retries`` to the openai SDK
# (via LangChain's ChatOpenAI): the SDK owns the retries, the backoff, the Retry-After parsing and the
# error mapping, and the node's ``retry_backoff_seconds`` does not apply. The node is run through its
# public ``run`` against a fake endpoint (support/fake_openai_endpoint.py: only the SDK's transport
# seam is replaced, jitter pinned to none) and the golden records, per refusal: how many requests reach
# the endpoint, the SDK's pauses, what ``run`` raises and its message. It pins in particular that a 429
# is retried twice within about 1.5 s and then fails the node, that a Retry-After up to 120 s is
# honoured and a longer one is not retried at all, and how a refused connection is retried.
# The behaviour belongs to the openai SDK version in uv.lock as much as to this code: an SDK bump that
# moves it is a behaviour change to review too. A drifted golden is a decision, never a test to fix.

# ====== Standard Library Imports ======
import asyncio

# ====== Third-Party Library Imports ======
import httpx2
import pytest
from langchain_core.messages import HumanMessage

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.llm.base.io import LlmChatConsumes
from shared_libs.pipelines.nodes.llm.openai_compatible.config import LlmOpenAICompatibleConfig
from shared_libs.pipelines.nodes.llm.openai_compatible.core import LlmOpenAICompatibleNode
from shared_libs.public_models.llm import Prompt

# ====== Local Project Imports ======
from .support.fake_openai_endpoint import EndpointRefusal, FakeOpenAIEndpoint
from .support.golden_file import GoldenFile

LLM_GOLDEN = GoldenFile("llm_refusal.json")

REFUSALS = [
    EndpointRefusal("status_429", status=429),
    EndpointRefusal("status_429_retry_after_7s", status=429, headers={"retry-after": "7"}),
    EndpointRefusal("status_429_retry_after_ms", status=429, headers={"retry-after-ms": "2500"}),
    EndpointRefusal("status_429_retry_after_300s", status=429, headers={"retry-after": "300"}),
    EndpointRefusal(
        "status_429_should_retry_false", status=429, headers={"x-should-retry": "false"}
    ),
    EndpointRefusal(
        "status_429_ratelimit_headers",
        status=429,
        headers={"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "60s"},
    ),
    EndpointRefusal("status_400", status=400),
    EndpointRefusal("status_401", status=401),
    EndpointRefusal("status_408", status=408),
    EndpointRefusal("status_409", status=409),
    EndpointRefusal("status_413", status=413),
    EndpointRefusal("status_500", status=500),
    EndpointRefusal("status_503", status=503),
    EndpointRefusal("connect_refused", raises=lambda r: httpx2.ConnectError("refused", request=r)),
    EndpointRefusal("read_timeout", raises=lambda r: httpx2.ReadTimeout("slow", request=r)),
]

# The node's own ``max_retries`` values worth pinning: the default (2) and "no retry" (0).
MAX_RETRIES = {"default": None, "max_retries=0": 0}


def _node(max_retries: int | None) -> LlmOpenAICompatibleNode:
    """The OpenAI-compatible LLM node on a fake endpoint, with its default knobs unless pinned."""
    overrides = {} if max_retries is None else {"max_retries": max_retries}
    config = LlmOpenAICompatibleConfig(
        base_url="http://llm.invalid/v1", api_key="test-key", model="characterization", **overrides
    )
    return LlmOpenAICompatibleNode(id="llm", config=config)


@pytest.mark.parametrize("retries", list(MAX_RETRIES))
@pytest.mark.parametrize("refusal", REFUSALS, ids=lambda refusal: refusal.name)
def test_llm_refusal_matches_its_golden(
    monkeypatch: pytest.MonkeyPatch, refusal: EndpointRefusal, retries: str
) -> None:
    endpoint = FakeOpenAIEndpoint(refusal)
    endpoint.install(monkeypatch)
    node = _node(MAX_RETRIES[retries])
    consumes = LlmChatConsumes(prompt=Prompt(messages=[HumanMessage(content="hello")]))

    with pytest.raises(Exception) as raised:  # noqa: PT011 — the raised class IS the snapshot
        asyncio.run(node.run(consumes))

    LLM_GOLDEN.check(
        f"{retries}.{refusal.name}",
        {
            "sends": endpoint.sends,
            "pauses": endpoint.pauses,
            "raised": f"{type(raised.value).__module__}.{type(raised.value).__name__}",
            "message": str(raised.value),
        },
    )
