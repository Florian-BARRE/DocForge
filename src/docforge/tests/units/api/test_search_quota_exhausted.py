# ====== Code Summary ======
# A search whose query embedder's provider refused it until a known instant: the run's RunSuspended
# becomes SearchQuotaExhausted in the runner, and the route serves 503 ``provider_quota_exhausted``
# (distinct from the ingestion queue's 429 ``queue_saturated``) with ``Retry-After``, ``resume_at``
# and the wait's scope filtered like a waiting job's (a URL-like model or an unknown key is dropped).
# A busy provider that named its delay keeps ``embedder_overloaded``, with the same retry hints. No
# probe of the embedder is spent: the refusal already says what happened.

# ====== Standard Library Imports ======
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.libs.auth.principal import AuthPrincipal
from backend.libs.search import QueryEmbedderProbe, SearchQuotaExhausted, SearchRunner
from backend.routers.search.failure_responses import SearchFailureResponses
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.public_models import FieldType

_SEARCH = "/api/v1/collections/33333333-3333-3333-3333-333333333333/search"


def _signal(reason: QuotaWaitReason, seconds: float, scope: dict | None = None) -> RunSuspended:
    return RunSuspended(reason, datetime.now(UTC) + timedelta(seconds=seconds), scope or {})


@pytest.fixture
def suspended(fastapi_app, monkeypatch):
    """A collection whose search run ends suspended; returns a setter for the signal it ends on."""
    from backend.context import CONTEXT

    pipeline = {
        "node_type": "group",
        "id": "root",
        "nodes": [
            {
                "node_type": "action",
                "id": "embed",
                "family": "embed",
                "kind": "bge_server",
                "config": {"model": "BAAI/bge-m3", "base_url": "http://bge:8008"},
            }
        ],
        "transitions": [],
        "bindings": {},
    }
    collection = SimpleNamespace(pipeline=pipeline, search={})
    schema = [SimpleNamespace(field_name="topic", filterable=True, field_type=FieldType.STRING)]
    monkeypatch.setattr(CONTEXT.database.collections, "get", AsyncMock(return_value=collection))
    monkeypatch.setattr(CONTEXT.database.collections, "get_schema", AsyncMock(return_value=schema))
    probe = AsyncMock()
    monkeypatch.setattr(QueryEmbedderProbe, "classify", probe)

    def end_on(signal: RunSuspended) -> AsyncMock:
        monkeypatch.setattr(
            CONTEXT.search_service,
            "search",
            AsyncMock(side_effect=SearchQuotaExhausted(signal)),
        )
        return probe

    return end_on


def test_quota_exhausted_is_a_503_with_retry_hints(client, suspended) -> None:
    probe = suspended(
        _signal(
            QuotaWaitReason.PROVIDER_QUOTA,
            3600,
            {"model": "openweight-embeddings", "dimension": "requests", "window": "day"},
        )
    )
    response = client.post(_SEARCH, json={"query": "q"})
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "provider_quota_exhausted"
    assert detail["scope"] == {
        "model": "openweight-embeddings",
        "dimension": "requests",
        "window": "day",
    }
    resume_at = datetime.fromisoformat(detail["resume_at"])
    assert resume_at.tzinfo is not None
    assert 3590 <= int(response.headers["Retry-After"]) <= 3600
    probe.assert_not_awaited()  # the refusal says it all: no probe spent


def test_busy_provider_keeps_its_code_with_retry_hints(client, suspended) -> None:
    suspended(_signal(QuotaWaitReason.PROVIDER_BUSY, 30, {"model": "m"}))
    response = client.post(_SEARCH, json={"query": "q"})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "embedder_overloaded"
    assert 1 <= int(response.headers["Retry-After"]) <= 30


def test_a_past_reset_still_asks_for_one_second(client, suspended) -> None:
    suspended(_signal(QuotaWaitReason.PROVIDER_QUOTA, -5))
    response = client.post(_SEARCH, json={"query": "q"})
    assert response.headers["Retry-After"] == "1"


def test_the_scope_is_filtered_like_a_waiting_job() -> None:
    """A host-like model and an unknown key never reach the caller (the signal is data)."""
    signal = _signal(QuotaWaitReason.PROVIDER_QUOTA, 60, {"model": "10.0.0.5:8443/v1", "x": "y"})
    error = SearchFailureResponses.provider_wait(SearchQuotaExhausted(signal), _principal([]))
    assert error.detail["scope"] == {}


def test_a_search_only_caller_gets_the_fixed_sentence() -> None:
    signal = _signal(QuotaWaitReason.PROVIDER_QUOTA, 60)
    error = SearchFailureResponses.provider_wait(
        SearchQuotaExhausted(signal), _principal(["search"])
    )
    assert error.detail["detail"].startswith("The provider quota")
    assert "suspended" not in error.detail["detail"]  # the run text stays in the logs


@pytest.mark.asyncio
async def test_the_runner_turns_a_suspension_into_quota_exhausted(monkeypatch) -> None:
    """The engine lets RunSuspended out; the runner maps it, never to an invalid graph."""
    runner = SearchRunner()
    signal = _signal(QuotaWaitReason.PROVIDER_QUOTA, 120, {"model": "m"})
    monkeypatch.setattr(runner, "_engine", SimpleNamespace(execute=AsyncMock(side_effect=signal)))
    monkeypatch.setattr(runner, "_pool", _OneGraphPool())
    with pytest.raises(SearchQuotaExhausted) as caught:
        await runner.run({}, {}, SimpleNamespace(), None, "key")
    assert caught.value.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert caught.value.resume_at == signal.resume_at
    assert caught.value.scope == {"model": "m"}


class _OneGraphPool:
    """A pool handing out one empty group (nothing to bind), released back."""

    def acquire(self, _key, _build):
        from shared_libs.pipelines.base import Group

        return Group(id="root", children=[])

    def release(self, _key, _group) -> None:
        return None


def _principal(capabilities: list[str]) -> AuthPrincipal:
    """A scoped principal holding only ``capabilities``."""
    key = SimpleNamespace(
        id=uuid.uuid4(),
        name="k",
        prefix="df_k",
        permissions={"capabilities": capabilities, "collections": ["*"]},
        revoked_at=None,
        user_id="u",
    )
    return AuthPrincipal(user=SimpleNamespace(is_active=True), key=key, is_full_access=False)
