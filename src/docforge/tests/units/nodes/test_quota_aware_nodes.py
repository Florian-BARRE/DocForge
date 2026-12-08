# ====== Code Summary ======
# The four quota-aware call sites (llm, vlm, figure_classify, structgen) through the REAL LangChain
# ChatOpenAI and openai SDK: only the SDK's transport seam is replaced by a scripted endpoint, and a
# recording gate is installed as the process-wide one. Off (no policy): the client is the one built
# before (SDK retries as configured, no response headers), the gate is never consulted, and a 429 is
# retried by the SDK as the characterization golden pins. Headers: the SDK does not retry (one request
# per attempt), the response headers reach the gate, a quota refusal is resent after its reset, a
# billing refusal fails the node at once (the VLM's own retry loop does not resend it), and a far
# reset suspends the run.

# ====== Standard Library Imports ======
import asyncio
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import anyio
import httpx2
import openai._base_client as openai_base_client
import pytest
from langchain_core.messages import HumanMessage

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaAdmission, QuotaGate, QuotaGateRegistry
from shared_libs.pipelines.ingest.nodes.enrich.figure_classify import (
    FigureClassifyConsumes,
    FigureClassifyNode,
)
from shared_libs.pipelines.ingest.nodes.enrich.figure_classify.config import FigureClassifyConfig
from shared_libs.pipelines.nodes.llm.base.io import LlmChatConsumes
from shared_libs.pipelines.nodes.llm.openai_compatible.config import LlmOpenAICompatibleConfig
from shared_libs.pipelines.nodes.llm.openai_compatible.core import LlmOpenAICompatibleNode
from shared_libs.pipelines.nodes.openai_compat import (
    LangChainClientPool,
    ProviderBillingError,
    quota_call,
)
from shared_libs.pipelines.nodes.structgen.base import StructGenConfig
from shared_libs.pipelines.nodes.structgen.openai_compatible.core import (
    StructGenOpenAICompatibleNode,
)
from shared_libs.pipelines.nodes.vlm.base.io import VlmConsumes
from shared_libs.pipelines.nodes.vlm.openai_compatible.core import (
    VlmOpenAICompatibleConfig,
    VlmOpenAICompatibleNode,
)
from shared_libs.public_models import FigureItem, OpenAICompatConfig
from shared_libs.public_models.llm import Prompt

URL = "http://provider.invalid/v1"
ON = {"mode": "headers"}
HEADERS = {
    "x-ratelimit-limit-requests": "50",
    "x-ratelimit-remaining-requests": "7",
    "x-ratelimit-reset-requests": "30s",
}
QUOTA_LEFT_0 = {
    "x-ratelimit-limit-requests": "50",
    "x-ratelimit-remaining-requests": "0",
    "x-ratelimit-reset-requests": "2s",
}
DAY_SPENT = {
    "x-ratelimit-limit-requests": "1000",
    "x-ratelimit-remaining-requests": "0",
    "x-ratelimit-reset-requests": "5h",
}


def _completion(content: str) -> dict:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
    }


class Endpoint:
    """Answers each request from a script of (status, headers, body); counts what reaches it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *answers: tuple[int, dict, dict]) -> None:
        self.answers = list(answers)
        self.sends = 0
        self.sdk_pauses: list[float] = []
        self.quota_waits: list[float] = []
        endpoint = self

        async def _send_request(client, request, **kwargs) -> httpx2.Response:
            endpoint.sends += 1
            status, headers, body = endpoint.answers.pop(0)
            return httpx2.Response(status, request=request, headers=headers, json=body)

        async def _sdk_sleep(delay: float, *args, **kwargs) -> None:
            endpoint.sdk_pauses.append(delay)

        async def _quota_sleep(delay: float) -> None:
            endpoint.quota_waits.append(delay)

        monkeypatch.setattr(openai_base_client.AsyncAPIClient, "_send_request", _send_request)
        monkeypatch.setattr(openai_base_client, "random", lambda: 0.0)
        monkeypatch.setattr(anyio, "sleep", _sdk_sleep)
        monkeypatch.setattr(
            quota_call,
            "asyncio",
            SimpleNamespace(sleep=_quota_sleep, timeout=asyncio.timeout, shield=asyncio.shield),
        )


class Gate(QuotaGate):
    """The process-wide gate of the test: grants and records what it is told."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def admit(self, key, estimate_tokens, *, hold_seconds=None) -> QuotaAdmission:
        self.events.append("admit")
        return QuotaAdmission.granted(key, estimate_tokens, "r")

    async def observe(self, admission, headers, usage) -> None:
        remaining = headers.requests.remaining if headers.requests else None
        self.events.append(f"observe:{remaining}:{usage.prompt_tokens if usage else None}")

    async def release(self, admission) -> None:
        self.events.append("release")


@pytest.fixture
def gate():
    installed = Gate()
    QuotaGateRegistry.install(installed)
    yield installed
    QuotaGateRegistry.reset()


def _refusal(status: int, headers: dict, **error) -> tuple[int, dict, dict]:
    return status, headers, {"error": {"message": "provider text", "type": "test", **error}}


def _ok(content: str = "answer") -> tuple[int, dict, dict]:
    return 200, HEADERS, _completion(content)


def _llm(**quota) -> LlmOpenAICompatibleNode:
    config = LlmOpenAICompatibleConfig(base_url=URL, api_key="k", model="m", **quota)
    return LlmOpenAICompatibleNode(id="llm", config=config)


def _llm_run(node: LlmOpenAICompatibleNode):
    consumes = LlmChatConsumes(prompt=Prompt(messages=[HumanMessage(content="hello")]))
    return asyncio.run(node.run(consumes))


# ───── Off: unchanged ─────


def test_off_builds_the_same_client_and_the_sdk_retries_as_before(monkeypatch, gate) -> None:
    endpoint = Endpoint(monkeypatch, _refusal(429, {}), _refusal(429, {}), _ok())

    out = _llm_run(_llm())

    assert out.completion.text == "answer" and endpoint.sends == 3
    assert endpoint.sdk_pauses == [0.5, 1.0] and gate.events == []
    (client,) = LangChainClientPool._chat_clients.values()
    assert client.max_retries == 2 and client.include_response_headers is False


# ───── Headers ─────


def test_llm_resends_a_quota_refusal_after_its_reset(monkeypatch, gate) -> None:
    endpoint = Endpoint(monkeypatch, _refusal(429, QUOTA_LEFT_0), _ok())

    out = _llm_run(_llm(quota=ON))

    assert out.completion.text == "answer"
    assert endpoint.sends == 2 and endpoint.sdk_pauses == [] and endpoint.quota_waits == [2.0]
    assert gate.events == ["admit", "observe:0:None", "admit", "observe:7:9"]
    (client,) = LangChainClientPool._chat_clients.values()
    assert client.max_retries == 0 and client.include_response_headers is True


def test_vlm_fails_a_billing_refusal_at_once_without_its_own_retry(monkeypatch, gate) -> None:
    endpoint = Endpoint(monkeypatch, _refusal(429, HEADERS, code="insufficient_quota"))
    config = VlmOpenAICompatibleConfig(base_url=URL, api_key="k", model="m", quota=ON)
    node = VlmOpenAICompatibleNode(id="vlm", config=config)

    with pytest.raises(ProviderBillingError):
        asyncio.run(node.run(VlmConsumes(figure=FigureItem(block_id="f", image=b"png"))))

    assert endpoint.sends == 1 and gate.events == ["admit", "observe:7:None"]


def test_figure_classify_suspends_the_run_on_a_spent_day(monkeypatch, gate) -> None:
    endpoint = Endpoint(monkeypatch, _refusal(429, DAY_SPENT))
    config = FigureClassifyConfig(
        base_url=URL, api_key="k", model="m", quota=ON, use_heuristics=False
    )
    node = FigureClassifyNode(id="classify", config=config)

    with pytest.raises(RunSuspended) as raised:
        asyncio.run(node.run(FigureClassifyConsumes(figure=FigureItem(block_id="f", image=b"png"))))

    assert raised.value.scope == {"model": "m", "dimension": "requests", "window": "day"}
    assert endpoint.sends == 1 and endpoint.quota_waits == []


def test_structgen_reads_the_headers_of_a_structured_answer(monkeypatch, gate) -> None:
    Endpoint(monkeypatch, _ok('{"title": "A report"}'))
    # The non-streamed call (stream=false); the streamed call's headers: test_structured_stream.py.
    node = StructGenOpenAICompatibleNode(id="sg", config=StructGenConfig(quota=ON, stream=False))
    schema = {
        "title": "fields",
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "required": ["title"],
        "additionalProperties": False,
    }
    request = SimpleNamespace(
        system_prompt="Extract.", text="A report.", temperature=0.0, max_tokens=64
    )
    endpoint = OpenAICompatConfig(base_url=URL, api_key="k", model="m")

    parsed = asyncio.run(node._generate(schema, request, endpoint))

    assert parsed == {"title": "A report"}
    assert gate.events == ["admit", "observe:7:9"]
