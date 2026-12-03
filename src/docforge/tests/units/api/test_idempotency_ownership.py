# ====== Code Summary ======
# Idempotency records belong to ONE resource and ONE owner. Drives IdempotencyMiddleware over an
# in-memory store that applies the same conditions as the SQL (UNIQUE scope, stale reclaim, and the
# claim clock that complete / renew / delete must present), and checks: the same key on two
# collections runs both operations (the record is scoped by the concrete path, not the route
# template); a handler slower than the in-progress TTL is kept alive by its heartbeat, so a retry gets
# 409 instead of running it a second time; an owner whose record was reclaimed neither overwrites nor
# drops the new owner's record; a stale guard is only taken over by the same body; a path too long
# for the store streams through untouched.

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from idempotency_support import HeldHandler, MemoryIdempotencyStore, call_keyed, keyed_middleware

from backend.context import CONTEXT

_EXPORT_A = "/api/v1/collections/11111111-1111-1111-1111-111111111111/export"
_EXPORT_B = "/api/v1/collections/22222222-2222-2222-2222-222222222222/export"


@pytest.fixture
def store(monkeypatch) -> MemoryIdempotencyStore:
    memory = MemoryIdempotencyStore()
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(idempotency=memory))
    return memory


# ── one key, two resources ───────────────────────────────────────────────────────────────────────


async def test_same_key_on_two_collections_runs_both_exports(fastapi_app, store) -> None:
    """A deterministic key reused on another collection is another operation: it runs, never replays
    the first collection's response."""
    handler = HeldHandler()
    middleware = keyed_middleware(handler)

    _, first, _ = await call_keyed(middleware, _EXPORT_A)
    status, second, headers = await call_keyed(middleware, _EXPORT_B)

    assert handler.runs == [_EXPORT_A, _EXPORT_B]
    assert status == 202
    assert b"2222" in second and second != first
    assert b"idempotency-replayed" not in headers


async def test_same_key_on_the_same_collection_still_replays(fastapi_app, store) -> None:
    handler = HeldHandler()
    middleware = keyed_middleware(handler)

    _, first, _ = await call_keyed(middleware, _EXPORT_A)
    status, again, headers = await call_keyed(middleware, _EXPORT_A)

    assert handler.runs == [_EXPORT_A]
    assert (status, again) == (202, first)
    assert headers[b"idempotency-replayed"] == b"true"


async def test_a_path_too_long_for_the_store_streams_through(fastapi_app, store) -> None:
    handler = HeldHandler()
    path = f"/api/v1/collections/{'x' * 600}/export"

    status, _, _ = await call_keyed(keyed_middleware(handler), path)

    assert status == 202
    assert handler.runs == [path]
    assert store.rows == {}


# ── a slow owner keeps its record; a stale one loses it ─────────────────────────────────────────


async def test_a_handler_slower_than_the_inprogress_ttl_is_not_run_twice(
    fastapi_app, store
) -> None:
    """The heartbeat renews the running request's claim, so a retry past the in-progress TTL gets 409
    instead of reclaiming the record and running the operation a second time."""
    handler = HeldHandler()
    handler.hold = asyncio.Event()
    middleware = keyed_middleware(handler, inprogress_ttl_seconds=1)

    original = asyncio.create_task(call_keyed(middleware, _EXPORT_A))
    await asyncio.sleep(1.5)
    retry_status, _, _ = await call_keyed(middleware, _EXPORT_A)
    handler.hold.set()
    original_status, original_body, _ = await original
    replay_status, replay_body, _ = await call_keyed(middleware, _EXPORT_A)

    assert retry_status == 409
    assert handler.runs == [_EXPORT_A]
    assert original_status == replay_status == 202
    assert replay_body == original_body


@pytest.mark.parametrize("late_status", [202, 500])
async def test_an_owner_that_lost_its_record_leaves_the_new_owner_alone(
    fastapi_app, store, late_status
) -> None:
    """Once a retry reclaimed a stale record, the late original neither overwrites the cached outcome
    (a 2xx) nor drops it (a 5xx): the retry's response stays the one replayed."""
    handler = HeldHandler()
    handler.hold = asyncio.Event()
    handler.statuses = [late_status, 202]
    middleware = keyed_middleware(handler)

    original = asyncio.create_task(call_keyed(middleware, _EXPORT_A))
    await asyncio.sleep(0.05)
    store.age(3600)  # the original stopped renewing: its record is stale
    retry_status, retry_body, _ = await call_keyed(middleware, _EXPORT_A)
    handler.hold.set()
    await original
    replay_status, replay_body, headers = await call_keyed(middleware, _EXPORT_A)

    assert retry_status == 202
    assert len(handler.runs) == 2
    assert (replay_status, replay_body) == (202, retry_body)
    assert headers[b"idempotency-replayed"] == b"true"


async def test_a_stale_guard_is_not_taken_over_by_another_body(fastapi_app, store) -> None:
    handler = HeldHandler()
    handler.hold = asyncio.Event()
    middleware = keyed_middleware(handler)

    original = asyncio.create_task(call_keyed(middleware, _EXPORT_A, b'{"a":1}'))
    await asyncio.sleep(0.05)
    store.age(3600)
    status, body, _ = await call_keyed(middleware, _EXPORT_A, b'{"a":2}')
    handler.hold.set()
    await original

    assert status == 422
    assert b"different request body" in body
    assert handler.runs == [_EXPORT_A]
    fingerprint = hashlib.sha256(b'{"a":1}').hexdigest()
    assert next(iter(store.rows.values())).fingerprint == fingerprint
