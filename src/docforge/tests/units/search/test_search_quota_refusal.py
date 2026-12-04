# ====== Code Summary ======
# The query encode under a provider QUOTA refusal: an OpenAI-compatible embedder answering 429 with
# rate-limit headers. With no axis left, the encode node raises RunSuspended (provider_quota, until
# the reset the headers name, scope of the model and the binding window) and the engine lets it out of
# the whole search run, so the route can answer "used up until <time>". With a surviving axis the
# search degrades as before, its note naming the quota. Any other failure keeps QueryEncodeError.

# ====== Standard Library Imports ======
import asyncio
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import httpx
import openai
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ActionNode, RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.engine import FlowEngine
from shared_libs.pipelines.nodes.embed.base import BaseEmbedConfig, BaseEmbedderNode
from shared_libs.pipelines.registry import NodeRegistry
from shared_libs.pipelines.search import (
    COLLECTION_READ_CAPABILITY,
    CollectionReadPort,
    SearchPipeline,
)
from shared_libs.pipelines.search.nodes.encode.collection.core import QueryEncodeError
from shared_libs.public_models.embed import SparseVector
from shared_libs.public_models.search import (
    Candidate,
    Hit,
    QueryFilters,
    RawQuery,
    SearchContract,
)

# What the provider says in its refusal: never to be carried by the signal.
_PROVIDER_TEXT = "Rate limit reached for key sk-secret-123 at https://internal.example/v1"


def _rate_limited(reset: str = "5h12m30s") -> openai.RateLimitError:
    """A 429 as the openai SDK raises it, with a day window spent until ``reset``."""
    request = httpx.Request("POST", "https://provider.test/v1/embeddings")
    response = httpx.Response(
        429,
        request=request,
        headers={
            "x-ratelimit-limit-requests": "1000",
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": reset,
        },
    )
    return openai.RateLimitError(_PROVIDER_TEXT, response=response, body=None)


class _QuotaEmbedConfig(BaseEmbedConfig):
    """Config of the quota-refused test embedders."""


@NodeRegistry.register("embed")
class QuotaRefusedEmbedNode(BaseEmbedderNode):
    """Both axes refused by the provider's quota (429 with a far reset)."""

    KIND = "fake_quota_refused"
    NAME = "Fake quota-refused embedder"
    SUMMARY = "Dense and sparse raise a 429 quota refusal (no HTTP)."
    Config = _QuotaEmbedConfig

    async def _embed_dense(self, texts: list[str]) -> list[list[float]]:
        raise _rate_limited()

    async def _embed_sparse(self, texts: list[str]):
        raise _rate_limited("49s")


@NodeRegistry.register("embed")
class QuotaRefusedDenseEmbedNode(BaseEmbedderNode):
    """The dense axis refused by its provider's quota; the sparse axis still answers."""

    KIND = "fake_quota_refused_dense"
    NAME = "Fake quota-refused dense embedder"
    SUMMARY = "Dense raises a 429 quota refusal; sparse returns a vector (no HTTP)."
    Config = _QuotaEmbedConfig

    async def _embed_dense(self, texts: list[str]) -> list[list[float]]:
        raise _rate_limited()

    async def _embed_sparse(self, texts: list[str]):
        return [SparseVector(indices=[7], values=[1.0]) for _ in texts]


@NodeRegistry.register("embed")
class AuthRefusedEmbedNode(BaseEmbedderNode):
    """Both axes refused for their credentials (401): a failure, not a wait."""

    KIND = "fake_auth_refused"
    NAME = "Fake auth-refused embedder"
    SUMMARY = "Dense and sparse raise a 401 (no HTTP)."
    Config = _QuotaEmbedConfig

    async def _embed_dense(self, texts: list[str]) -> list[list[float]]:
        request = httpx.Request("POST", "https://provider.test/v1/embeddings")
        raise openai.AuthenticationError(
            "bad key", response=httpx.Response(401, request=request), body=None
        )

    async def _embed_sparse(self, texts: list[str]):
        raise TimeoutError("sparse down")


class _OneHitReadPort(CollectionReadPort):
    """One hydratable candidate, whatever the encoded query."""

    async def hybrid_search(
        self, encoded, filters, limit, targets=None, fusion="rrf", measure_branch_contribution=False
    ):
        return [Candidate(chunk_id="c1", score=0.8, source="hybrid")]

    async def hydrate(self, chunk_ids):
        return {cid: Hit(chunk_id=cid, document_id="d", text="t", metadata={}) for cid in chunk_ids}


def _run(kind: str):
    """Run the stock search graph against the embedder ``kind`` (sparse axis on)."""
    group = PipelineBuilder().build(SearchPipeline.default_blob())
    for child in group.children:
        if isinstance(child, ActionNode):
            child.bind({COLLECTION_READ_CAPABILITY: _OneHitReadPort()})
    run_input = {
        "query": RawQuery(text="hello", top_k=3, flags={}),
        "filters": QueryFilters(filters={}),
        "contract": SearchContract(
            collection_id="col-1",
            embed_kind=kind,
            embed_config={"model": "openweight-embeddings", "embed_sparse": True},
        ),
    }
    return asyncio.run(FlowEngine().execute(group, run_input))


def test_no_axis_under_a_quota_suspends_the_whole_search() -> None:
    before = datetime.now(UTC)
    with pytest.raises(RunSuspended) as caught:
        _run("fake_quota_refused")
    signal = caught.value
    assert signal.reason is QuotaWaitReason.PROVIDER_QUOTA
    # The later of the two resets (5 h 12 min 30 s, not 49 s): no axis is refused again.
    waited = (signal.resume_at - before).total_seconds()
    assert 18_740 <= waited <= 18_760
    assert signal.scope == {
        "model": "openweight-embeddings",
        "dimension": "requests",
        "window": "day",
    }
    assert "sk-secret" not in str(signal) and "internal.example" not in str(signal)


def test_a_surviving_axis_degrades_and_names_the_quota() -> None:
    output, record = _run("fake_quota_refused_dense")
    assert record.status.value == "success", record
    assert "provider quota used up" in output.result.debug["degraded"]


def test_a_non_quota_failure_keeps_the_encode_error() -> None:
    """A rejected key and a timeout are failures, not waits: the run fails with QueryEncodeError."""
    output, record = _run("fake_auth_refused")
    assert output is None
    assert QueryEncodeError.__name__ in repr(record)
