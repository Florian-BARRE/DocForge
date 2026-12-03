# ====== Code Summary ======
# The heartbeat of a running idempotent request, on its failure paths: it never outlives the handler,
# whether the request is cancelled (client gone) or the handler raises, and a store outage during a
# renewal is swallowed without losing the claim — a retry past the in-progress TTL still gets 409 and
# the operation runs once. Drives IdempotencyMiddleware over the in-memory store of the SQL contract.

import asyncio
from types import SimpleNamespace

import pytest
from idempotency_support import HeldHandler, MemoryIdempotencyStore, call_keyed, keyed_middleware

from backend.context import CONTEXT
from backend.libs.idempotency import IdempotencyHeartbeat
from shared_libs.services.db.postgresql.tables import IdempotencyState

_EXPORT = "/api/v1/collections/11111111-1111-1111-1111-111111111111/export"


@pytest.fixture
def store(monkeypatch) -> MemoryIdempotencyStore:
    memory = MemoryIdempotencyStore()
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(idempotency=memory))
    return memory


def _heartbeat_tasks() -> list[asyncio.Task]:
    """The renewal loops still alive in this event loop."""
    return [
        task
        for task in asyncio.all_tasks()
        if task.get_coro().__qualname__ == f"{IdempotencyHeartbeat.__name__}._run"
        and not task.done()
    ]


async def test_a_cancelled_request_leaves_no_heartbeat_and_keeps_its_guard(
    fastapi_app, store
) -> None:
    """A client gone mid-handler cancels the request: the renewals stop with it, and the guard stays
    in progress (reclaimable by the same body once stale)."""
    handler = HeldHandler()
    handler.hold = asyncio.Event()
    request = asyncio.create_task(call_keyed(keyed_middleware(handler), _EXPORT))
    await asyncio.sleep(0.05)
    assert len(_heartbeat_tasks()) == 1

    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert _heartbeat_tasks() == []
    assert [row.state for row in store.rows.values()] == [IdempotencyState.in_progress]


async def test_a_failing_handler_stops_its_heartbeat_and_drops_its_guard(
    fastapi_app, store
) -> None:
    """A handler that raises after renewing once: the renewals stop and the guard is dropped, so a
    retry runs the operation again."""
    handler = HeldHandler()
    handler.fails_after = 0.5  # past one renewal interval (a third of 1 s)

    with pytest.raises(RuntimeError, match="handler failed"):
        await call_keyed(keyed_middleware(handler, inprogress_ttl_seconds=1), _EXPORT)

    assert store.renew_calls >= 1
    assert _heartbeat_tasks() == []
    assert store.rows == {}


async def test_a_store_outage_during_renewals_keeps_the_claim(fastapi_app, store) -> None:
    """The first two renewals hit a store outage: both are swallowed, the next one renews the same
    claim, so a retry past the in-progress TTL gets 409, the operation runs once and is cached."""
    handler = HeldHandler()
    handler.hold = asyncio.Event()
    store.renew_failures = 2
    middleware = keyed_middleware(handler, inprogress_ttl_seconds=1)

    original = asyncio.create_task(call_keyed(middleware, _EXPORT))
    await asyncio.sleep(1.5)
    retry_status, _, _ = await call_keyed(middleware, _EXPORT)
    handler.hold.set()
    original_status, original_body, _ = await original
    replay_status, replay_body, headers = await call_keyed(middleware, _EXPORT)

    assert store.renew_calls >= 3 and store.renew_failures == 0
    assert retry_status == 409
    assert handler.runs == [_EXPORT]
    assert (original_status, replay_status, replay_body) == (202, 202, original_body)
    assert headers[b"idempotency-replayed"] == b"true"
