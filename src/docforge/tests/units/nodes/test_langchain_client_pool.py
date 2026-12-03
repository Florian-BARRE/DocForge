# ====== Code Summary ======
# The shared LangChainClientPool — the connection-reuse fix for the hosted LLM/VLM/embed nodes.
#
# These pin the one behaviour the whole fix exists for: a node that calls its endpoint more than once
# (the metagen/contextualize/enrich per-item ForEach, a retry loop) constructs its ChatOpenAI /
# OpenAIEmbeddings — each of which owns an openai.AsyncOpenAI connection pool + TLS — ONCE and reuses
# it, instead of opening a fresh client per call. Critically, usage attribution still happens PER CALL:
# a UsageAccumulator is overlaid as a ``with_config`` callback binding over the ONE shared client, so
# two calls with two different sinks never cross-contaminate while both reuse the same connection.
#
# The autouse ``_reset_client_pools`` fixture (conftest.py) clears the process-wide pools before each
# test, so the reuse asserted here is strictly WITHIN a single test.

import asyncio

import httpx2
import openai
import openai._base_client as openai_base_client
import pytest
from langchain_core.messages import HumanMessage
from langchain_openai.chat_models.base import OpenAIConnectionError

from shared_libs.pipelines.nodes.openai_compat import (
    LangChainClientPool,
    OpenAICompatHelpers,
    UsageAccumulator,
)
from shared_libs.pipelines.nodes.openai_compat import client_pool as client_pool_module
from shared_libs.public_models import OpenAICompatConfig


def _cfg() -> OpenAICompatConfig:
    return OpenAICompatConfig(base_url="http://endpoint/v1", api_key="k", model="m")


# ==================== factory-level reuse + per-call usage (the point of the fix) ====================


def test_two_chat_calls_share_one_client_and_attribute_usage_per_call() -> None:
    """Two chat() calls (≥2 ForEach items) build ONE underlying client; each sink stays its own.

    The real ChatOpenAI is constructed (offline — no network until invoke), so we can prove both: the
    memoized client is the very same instance behind both per-call bindings (one construction), and
    each binding carries ONLY its own UsageAccumulator (no cross-contamination between concurrent
    items).
    """
    sink_a = UsageAccumulator("m")
    sink_b = UsageAccumulator("m")
    bound_a = OpenAICompatHelpers.chat(_cfg(), usage_sink=sink_a)
    bound_b = OpenAICompatHelpers.chat(_cfg(), usage_sink=sink_b)

    # One shared underlying client behind both per-call bindings — the connection is reused.
    assert bound_a.bound is bound_b.bound
    # Each invocation attributes to its OWN sink only — the bindings never cross-contaminate.
    assert bound_a.config.get("callbacks") == [sink_a]
    assert bound_b.config.get("callbacks") == [sink_b]


def test_embeddings_calls_share_one_client() -> None:
    """Two embeddings() calls on the same endpoint return the very same pooled client."""
    first = OpenAICompatHelpers.embeddings(_cfg())
    second = OpenAICompatHelpers.embeddings(_cfg())
    assert first is second


# ==================== pool semantics (offline counting stand-in) ====================


class _FakeTransport:
    """Stand-in openai.AsyncOpenAI — a closable transport whose closed-state is togglable."""

    def __init__(self) -> None:
        self._closed = False
        self.close_calls = 0

    def is_closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        self.close_calls += 1
        self._closed = True


def _counting_chat(constructions: list[dict]):
    """A ChatOpenAI stand-in appending its construction kwargs to a shared list."""

    class _Chat:
        def __init__(self, **kwargs: object) -> None:
            constructions.append(kwargs)
            self.root_async_client = _FakeTransport()

    return _Chat


def test_same_identity_returns_the_same_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two chat() pool calls with identical construction identity return one client instance."""
    constructions: list[dict] = []
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat(constructions))
    first = LangChainClientPool.chat(
        base_url="http://x/v1",
        api_key="k",
        model="m",
        temperature=0.0,
        max_tokens=None,
        timeout=30.0,
        seed=None,
        max_retries=0,
    )
    second = LangChainClientPool.chat(
        base_url="http://x/v1",
        api_key="k",
        model="m",
        temperature=0.0,
        max_tokens=None,
        timeout=30.0,
        seed=None,
        max_retries=0,
    )
    assert first is second
    assert len(constructions) == 1


def test_distinct_identity_gets_distinct_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    """A different endpoint, credential, model, or param each key a separate pooled client."""
    constructions: list[dict] = []
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat(constructions))
    base = dict(
        base_url="http://x/v1",
        api_key="k",
        model="m",
        temperature=0.0,
        max_tokens=None,
        timeout=30.0,
        seed=None,
        max_retries=0,
    )
    LangChainClientPool.chat(**base)
    LangChainClientPool.chat(**{**base, "base_url": "http://y/v1"})  # different endpoint
    LangChainClientPool.chat(**{**base, "api_key": "k2"})  # different credential
    LangChainClientPool.chat(**{**base, "temperature": 0.7})  # different sampling
    assert len(constructions) == 4


def test_a_closed_client_is_recreated(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client whose transport is found closed (cached on a now-closed loop) is recreated."""
    constructions: list[dict] = []
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat(constructions))
    args = dict(
        base_url="http://x/v1",
        api_key="k",
        model="m",
        temperature=0.0,
        max_tokens=None,
        timeout=30.0,
        seed=None,
        max_retries=0,
    )
    first = LangChainClientPool.chat(**args)
    first.root_async_client._closed = True  # simulate a dropped loop/transport
    second = LangChainClientPool.chat(**args)
    assert first is not second
    assert len(constructions) == 2


def test_shutdown_closes_transports_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    """shutdown() closes every pooled client's transport and empties both registries."""
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat([]))
    client = LangChainClientPool.chat(
        base_url="http://x/v1",
        api_key="k",
        model="m",
        temperature=0.0,
        max_tokens=None,
        timeout=30.0,
        seed=None,
        max_retries=0,
    )
    transport = client.root_async_client
    asyncio.run(LangChainClientPool.shutdown())
    assert transport.close_calls == 1
    assert LangChainClientPool._chat_clients == {}
    assert LangChainClientPool._embed_clients == {}


# ==================== restart resilience (arun() self-heal) ====================

_CHAT_KWARGS = dict(
    base_url="http://x/v1",
    api_key="k",
    model="m",
    temperature=0.0,
    max_tokens=None,
    timeout=30.0,
    seed=None,
    max_retries=0,
)


_REQUEST = httpx2.Request("POST", "http://x/v1/chat/completions")


def _sdk_error(transport_error: Exception) -> openai.APIConnectionError:
    """What the openai SDK raises on a transport failure: ``APIConnectionError from <httpx2 error>``.

    The embeddings client lets this one through unwrapped.
    """
    error = openai.APIConnectionError(request=_REQUEST)
    error.__cause__ = transport_error
    return error


def _chat_error(transport_error: Exception) -> openai.APIConnectionError:
    """What ChatOpenAI raises: LangChain re-raises the SDK error ``from`` it, one link deeper.

    The real chain is ``OpenAIConnectionError -> openai.APIConnectionError -> httpx2.<error>``
    (measured on a refused connection, see test_arun_self_heals_a_real_chat_client below).
    """
    sdk_error = _sdk_error(transport_error)
    error = OpenAIConnectionError(message=sdk_error.message, request=_REQUEST)
    error.__cause__ = sdk_error
    return error


def _connect_error() -> openai.APIConnectionError:
    """A chat connection error caused by a connect-phase httpx2 error (no byte sent → replayable)."""
    return _chat_error(httpx2.ConnectError("All connection attempts failed"))


class _Binding:
    """Stand-in for a with_config RunnableBinding — its ``.bound`` is the pooled client (vlm/structgen)."""

    def __init__(self, bound: object) -> None:
        self.bound = bound


@pytest.mark.parametrize(
    "wrap", [_chat_error, _sdk_error], ids=["langchain-chat-chain", "sdk-embeddings-chain"]
)
def test_arun_evicts_recreates_and_retries_once_on_connect_error(
    monkeypatch: pytest.MonkeyPatch, wrap
) -> None:
    """A dead-socket connect error evicts the pooled client, recreates it, and replays the op once."""
    constructions: list[dict] = []
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat(constructions))
    seen: list = []

    async def _op(model: object) -> str:
        seen.append(model)
        if len(seen) == 1:
            raise wrap(httpx2.ConnectError("All connection attempts failed"))
        return "ok"

    result = asyncio.run(
        LangChainClientPool.arun(lambda: LangChainClientPool.chat(**_CHAT_KWARGS), _op)
    )

    assert result == "ok"
    assert len(seen) == 2  # one failed attempt + one retry
    assert seen[0] is not seen[1]  # the retry ran on a FRESH client, not the dead one
    assert seen[0].root_async_client.close_calls == 1  # the dead client's transport was closed
    assert len(constructions) == 2  # original + recreated
    assert (
        LangChainClientPool.chat(**_CHAT_KWARGS) is seen[1]
    )  # the healthy fresh client stays pooled


def test_arun_evicts_the_pooled_client_behind_a_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    """The evict unwraps a with_config binding to reach and drop the real pooled client."""
    constructions: list[dict] = []
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat(constructions))
    seen: list = []

    async def _op(resource: object) -> str:
        seen.append(resource)
        if len(seen) == 1:
            raise _connect_error()
        return "ok"

    result = asyncio.run(
        LangChainClientPool.arun(lambda: _Binding(LangChainClientPool.chat(**_CHAT_KWARGS)), _op)
    )

    assert result == "ok"
    assert seen[0].bound is not seen[1].bound  # a fresh underlying client backed the retry
    assert seen[0].bound.root_async_client.close_calls == 1  # the dead pooled client was closed
    assert len(constructions) == 2


def test_arun_does_not_retry_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read/connect timeout may follow a sent request — re-raised, never replayed."""
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat([]))
    seen: list = []

    async def _op(model: object) -> str:
        seen.append(model)
        raise openai.APITimeoutError(request=_REQUEST)

    with pytest.raises(openai.APITimeoutError):
        asyncio.run(LangChainClientPool.arun(lambda: LangChainClientPool.chat(**_CHAT_KWARGS), _op))

    assert len(seen) == 1  # NOT replayed
    assert LangChainClientPool.chat(**_CHAT_KWARGS) is seen[0]  # the client was not evicted


def test_arun_does_not_retry_a_non_connect_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    """A connection error over a read/write error (bytes may have been sent) is not replayed."""
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat([]))
    seen: list = []

    async def _op(model: object) -> str:
        seen.append(model)
        raise _chat_error(httpx2.ReadError("response half-read"))

    with pytest.raises(openai.APIConnectionError):
        asyncio.run(LangChainClientPool.arun(lambda: LangChainClientPool.chat(**_CHAT_KWARGS), _op))

    assert len(seen) == 1  # NOT replayed — only a connect-phase failure is idempotency-safe


def test_arun_reraises_when_the_fresh_client_also_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """The endpoint is still down: after one evict+retry the connect error propagates (no loop)."""
    monkeypatch.setattr(client_pool_module, "ChatOpenAI", _counting_chat([]))
    seen: list = []

    async def _op(model: object) -> str:
        seen.append(model)
        raise _connect_error()

    with pytest.raises(openai.APIConnectionError):
        asyncio.run(LangChainClientPool.arun(lambda: LangChainClientPool.chat(**_CHAT_KWARGS), _op))

    assert len(seen) == 2  # exactly one retry, then give up


# ==================== the real exception chain, end to end ====================

_COMPLETION = {
    "id": "c",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "healed"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


def test_arun_self_heals_a_real_chat_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """A REAL ChatOpenAI whose first send is refused heals: the error chain is the libraries' own.

    Only the openai SDK's transport seam is replaced: the SDK maps the httpx2 error, LangChain wraps
    the SDK error, and arun() must find the connect-phase cause two links down that chain.
    """
    sends: list[object] = []

    async def _send_request(
        client: object, request: httpx2.Request, **kwargs: object
    ) -> httpx2.Response:
        sends.append(client)
        if len(sends) == 1:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(200, request=request, json=_COMPLETION)

    monkeypatch.setattr(openai_base_client.AsyncAPIClient, "_send_request", _send_request)
    seen: list = []

    async def _op(model: object) -> object:
        seen.append(model)
        return await model.ainvoke([HumanMessage(content="hello")])

    answer = asyncio.run(
        LangChainClientPool.arun(lambda: LangChainClientPool.chat(**_CHAT_KWARGS), _op)
    )

    assert answer.content == "healed"
    assert len(sends) == 2  # the refused send, then the replay (the SDK itself retries 0 times)
    assert seen[0] is not seen[1]  # the replay ran on a fresh pooled client
    assert sends[0] is not sends[1]  # ... with its own SDK client, not the dead one
