# ====== Code Summary ======
# IdempotencyRecordStore — the middleware's record operations and their failure policy: the guard
# INSERT propagates a store error; reclaim, re-read, complete and drop are best-effort (a store error
# becomes a lost claim, an unknown record, an uncached response, an undropped guard), never an error
# for the client. The TTL windows of a claimed record come from the injected settings.
#
# All store access is mocked via CONTEXT.database.idempotency.

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.context import CONTEXT
from backend.libs.idempotency import (
    IdempotencyRecordStore,
    IdempotencyResponseBuffer,
    IdempotencySettings,
)

_ARGS = ("key:abc", "POST", "/api/v1/collections", "idem-key-123")
_SETTINGS = IdempotencySettings(
    enabled=True, ttl_hours=24, inprogress_ttl_seconds=300, max_body_bytes=1024
)


def _store(monkeypatch, **calls) -> tuple[IdempotencyRecordStore, SimpleNamespace]:
    idempotency = SimpleNamespace(**calls)
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(idempotency=idempotency))
    return IdempotencyRecordStore(_SETTINGS), idempotency


def _failing() -> AsyncMock:
    return AsyncMock(side_effect=RuntimeError("store down"))


@pytest.mark.asyncio
async def test_begin_stamps_the_ttl_and_propagates_a_store_error(monkeypatch) -> None:
    store, idempotency = _store(monkeypatch, begin=AsyncMock(return_value="begun"))
    before = datetime.now(UTC)

    assert await store.begin(*_ARGS, "fp") == "begun"
    kwargs = idempotency.begin.await_args.kwargs
    assert kwargs["path"] == "/api/v1/collections"
    assert kwargs["request_fingerprint"] == "fp"
    assert (
        before + timedelta(hours=24)
        <= kwargs["expires_at"]
        <= datetime.now(UTC) + timedelta(hours=24)
    )

    store, _ = _store(monkeypatch, begin=_failing())
    with pytest.raises(RuntimeError, match="store down"):
        await store.begin(*_ARGS, "fp")


@pytest.mark.asyncio
async def test_reclaim_passes_both_windows_and_a_store_error_is_a_lost_claim(monkeypatch) -> None:
    store, idempotency = _store(monkeypatch, reclaim_stale=AsyncMock(return_value=True))

    assert await store.reclaim(*_ARGS, "fp") is True
    kwargs = idempotency.reclaim_stale.await_args.kwargs
    now = kwargs["claimed_at"]
    assert kwargs["expires_at"] == now + timedelta(hours=24)
    assert kwargs["stale_before"] == now - timedelta(seconds=300)

    store, _ = _store(monkeypatch, reclaim_stale=_failing())
    assert await store.reclaim(*_ARGS, "fp") is False


@pytest.mark.asyncio
async def test_a_failed_re_read_is_an_unknown_record(monkeypatch) -> None:
    store, _ = _store(monkeypatch, get=_failing())

    assert await store.get(*_ARGS) is None


@pytest.mark.asyncio
async def test_complete_caches_the_buffered_response_and_swallows_a_store_error(
    monkeypatch,
) -> None:
    buffer = IdempotencyResponseBuffer()
    await buffer.send(
        {
            "type": "http.response.start",
            "status": 201,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await buffer.send({"type": "http.response.body", "body": b'{"ok":true}', "more_body": False})
    store, idempotency = _store(monkeypatch, complete=AsyncMock())

    await store.complete(*_ARGS, buffer)
    kwargs = idempotency.complete.await_args.kwargs
    assert kwargs["response_status"] == 201
    assert kwargs["response_body"] == b'{"ok":true}'
    assert kwargs["response_media_type"] == "application/json"

    store, _ = _store(monkeypatch, complete=_failing())
    await store.complete(*_ARGS, buffer)


@pytest.mark.asyncio
async def test_drop_swallows_a_store_error(monkeypatch) -> None:
    store, idempotency = _store(monkeypatch, delete=AsyncMock())

    await store.drop(*_ARGS)
    assert idempotency.delete.await_args.kwargs["idempotency_key"] == "idem-key-123"

    store, _ = _store(monkeypatch, delete=_failing())
    await store.drop(*_ARGS)
