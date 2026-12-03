# ====== Code Summary ======
# IdempotencyRecordStore — the middleware's record operations and their failure policy: the guard
# INSERT propagates a store error; reclaim, re-read, complete, renew and drop are best-effort (a store
# error becomes a lost claim, an unknown record, an uncached response, a kept claim clock, an undropped
# guard), never an error for the client. The TTL windows of a claimed record come from the injected
# settings, and complete, renew and drop present the caller's claim clock.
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
_CLAIMED_AT = datetime(2026, 6, 1, tzinfo=UTC)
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

    assert await store.begin(*_ARGS, "fp", _CLAIMED_AT) == "begun"
    kwargs = idempotency.begin.await_args.kwargs
    assert kwargs["path"] == "/api/v1/collections"
    assert kwargs["request_fingerprint"] == "fp"
    assert kwargs["claimed_at"] == _CLAIMED_AT
    assert kwargs["expires_at"] == _CLAIMED_AT + timedelta(hours=24)

    store, _ = _store(monkeypatch, begin=_failing())
    with pytest.raises(RuntimeError, match="store down"):
        await store.begin(*_ARGS, "fp", _CLAIMED_AT)


@pytest.mark.asyncio
async def test_reclaim_passes_both_windows_and_a_store_error_is_a_lost_claim(monkeypatch) -> None:
    store, idempotency = _store(monkeypatch, reclaim_stale=AsyncMock(return_value=True))

    assert await store.reclaim(*_ARGS, "fp", _CLAIMED_AT) is True
    kwargs = idempotency.reclaim_stale.await_args.kwargs
    assert kwargs["claimed_at"] == _CLAIMED_AT
    assert kwargs["expires_at"] == _CLAIMED_AT + timedelta(hours=24)
    assert kwargs["stale_before"] == _CLAIMED_AT - timedelta(seconds=300)

    store, _ = _store(monkeypatch, reclaim_stale=_failing())
    assert await store.reclaim(*_ARGS, "fp", _CLAIMED_AT) is False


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
    store, idempotency = _store(monkeypatch, complete=AsyncMock(return_value=True))

    await store.complete(*_ARGS, _CLAIMED_AT, buffer)
    kwargs = idempotency.complete.await_args.kwargs
    assert kwargs["response_status"] == 201
    assert kwargs["response_body"] == b'{"ok":true}'
    assert kwargs["response_media_type"] == "application/json"
    assert kwargs["claimed_at"] == _CLAIMED_AT

    # A lost claim (the record was reclaimed) and a store error are both swallowed.
    store, _ = _store(monkeypatch, complete=AsyncMock(return_value=False))
    await store.complete(*_ARGS, _CLAIMED_AT, buffer)
    store, _ = _store(monkeypatch, complete=_failing())
    await store.complete(*_ARGS, _CLAIMED_AT, buffer)


@pytest.mark.asyncio
async def test_renew_moves_the_clock_or_reports_a_lost_claim(monkeypatch) -> None:
    store, idempotency = _store(monkeypatch, renew=AsyncMock(return_value=True))

    renewed = await store.renew(*_ARGS, _CLAIMED_AT)
    kwargs = idempotency.renew.await_args.kwargs
    assert kwargs["claimed_at"] == _CLAIMED_AT
    assert renewed == kwargs["renewed_at"] > _CLAIMED_AT

    # The claim was lost → None; a store error keeps the current clock (the next renewal retries).
    store, _ = _store(monkeypatch, renew=AsyncMock(return_value=False))
    assert await store.renew(*_ARGS, _CLAIMED_AT) is None
    store, _ = _store(monkeypatch, renew=_failing())
    assert await store.renew(*_ARGS, _CLAIMED_AT) == _CLAIMED_AT


@pytest.mark.asyncio
async def test_drop_swallows_a_store_error(monkeypatch) -> None:
    store, idempotency = _store(monkeypatch, delete=AsyncMock())

    await store.drop(*_ARGS, _CLAIMED_AT)
    kwargs = idempotency.delete.await_args.kwargs
    assert kwargs["idempotency_key"] == "idem-key-123"
    assert kwargs["claimed_at"] == _CLAIMED_AT

    store, _ = _store(monkeypatch, delete=_failing())
    await store.drop(*_ARGS, _CLAIMED_AT)
