# ====== Code Summary ======
# A dry-run preview its provider refused until a known instant (the engine let RunSuspended out).
# The inline route serves a 503 saying when to retry, like search: ``provider_quota_exhausted`` (or
# ``provider_busy`` / ``schedule_window_closed``) with ``Retry-After``, ``resume_at`` and the scope
# filtered like a waiting job's, never the generic 500 nor the signal's text. The poll of a worker
# preview serves the report's wait filtered the same way (the queue result is data, never trusted).

# ====== Standard Library Imports ======
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason

_COLLECTION = "33333333-3333-3333-3333-333333333333"
_PREVIEW = f"/api/v1/collections/{_COLLECTION}/pipeline/preview"
_POLL = f"/api/v1/collections/{_COLLECTION}/pipeline/preview/jobs/p-1"


def _signal(reason: QuotaWaitReason, seconds: float, scope: dict | None = None) -> RunSuspended:
    return RunSuspended(
        reason, datetime.now(UTC) + timedelta(seconds=seconds), scope or {}, stage="enrich"
    )


@pytest.fixture
def collection(fastapi_app, monkeypatch):
    """A known collection the caller may preview."""
    from backend.context import CONTEXT

    row = SimpleNamespace(id=_COLLECTION, max_file_size_bytes=1024 * 1024, pipeline=None)
    monkeypatch.setattr(CONTEXT.database.collections, "get", AsyncMock(return_value=row))
    return CONTEXT


@pytest.fixture
def suspended(collection, monkeypatch):
    """A setter: the inline dry-run ends on the given suspension."""

    def end_on(signal: RunSuspended) -> None:
        monkeypatch.setattr(collection.preview_service, "preview", AsyncMock(side_effect=signal))

    return end_on


def _post(client):
    return client.post(_PREVIEW, files={"file": ("demo.txt", b"hello", "text/plain")})


def test_inline_quota_wait_is_a_503_with_retry_hints(client, suspended) -> None:
    suspended(
        _signal(
            QuotaWaitReason.PROVIDER_QUOTA,
            3600,
            {"model": "albert-large", "dimension": "requests", "window": "day"},
        )
    )
    response = _post(client)
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "provider_quota_exhausted"
    assert detail["scope"] == {"model": "albert-large", "dimension": "requests", "window": "day"}
    assert datetime.fromisoformat(detail["resume_at"]).tzinfo is not None
    assert detail["detail"].startswith("The provider quota of a pipeline node is used up until")
    assert "suspended" not in response.text  # never the signal's own text
    assert 3590 <= int(response.headers["Retry-After"]) <= 3600


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        (QuotaWaitReason.PROVIDER_BUSY, "provider_busy"),
        (QuotaWaitReason.SCHEDULE_WINDOW, "schedule_window_closed"),
    ],
)
def test_inline_other_waits_keep_their_code(client, suspended, reason, code) -> None:
    suspended(_signal(reason, 30))
    response = _post(client)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == code
    assert 1 <= int(response.headers["Retry-After"]) <= 30


def test_inline_scope_is_filtered_and_a_past_reset_asks_one_second(client, suspended) -> None:
    suspended(_signal(QuotaWaitReason.PROVIDER_QUOTA, -5, {"model": "10.0.0.5:8443/v1"}))
    response = _post(client)
    assert response.json()["detail"]["scope"] == {}
    assert response.headers["Retry-After"] == "1"


def test_polled_wait_is_served_filtered(client, collection, monkeypatch) -> None:
    """A worker report's wait reaches the caller with known codes and names only."""
    report = {
        "ok": False,
        "source_filename": "demo.txt",
        "ir": None,
        "chunk_count": 0,
        "chunks": [],
        "chunks_truncated": False,
        "vector_set_count": 0,
        "cost": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_usd": None,
            "priced_call_count": 0,
        },
        "trace": [],
        "error": "The provider quota of a pipeline node is used up.",
        # The queue result is data: an unknown reason, a bad stage and a host-like model must not
        # be served as is.
        "wait": {
            "reason": "leaked text",
            "resume_at": "2026-12-04T18:03:00+00:00",
            "stage": "Stage With Spaces",
            "scope": {"model": "10.0.0.5:8443", "x": "y"},
        },
    }
    monkeypatch.setattr(
        collection.queue, "get_preview_result", AsyncMock(return_value=("done", report, None))
    )
    response = client.get(_POLL)
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["ok"] is False
    assert result["wait"]["reason"] == "unknown"
    assert result["wait"]["stage"] is None
    assert result["wait"]["scope"] == {}
    resume_at = datetime.fromisoformat(result["wait"]["resume_at"])
    assert resume_at == datetime(2026, 12, 4, 18, 3, tzinfo=UTC)
