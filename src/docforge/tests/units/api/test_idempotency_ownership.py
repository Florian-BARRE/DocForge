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
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.libs.idempotency import IdempotencyMiddleware, IdempotencySettings
from shared_libs.services.db.facades import IdempotencyBegin, IdempotencyRecord
from shared_libs.services.db.postgresql.tables import IdempotencyState

_KEY = "export-nightly-2026-12-03"
_EXPORT_A = "/api/v1/collections/11111111-1111-1111-1111-111111111111/export"
_EXPORT_B = "/api/v1/collections/22222222-2222-2222-2222-222222222222/export"


# ── an in-memory store with the SQL's conditions ──────────────────────────────────────────────────


@dataclass(frozen=True)
class _Row:
    state: IdempotencyState
    fingerprint: str
    created_at: datetime
    status: int | None = None
    body: bytes | None = None


class _MemoryIdempotencyStore:
    """The IdempotencyFacade's contract, in memory: every write matches the SQL's WHERE clause."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str, str], _Row] = {}

    @staticmethod
    def _id(actor_scope, method, path, idempotency_key) -> tuple[str, str, str, str]:
        return (actor_scope, method, path, idempotency_key)

    @staticmethod
    def _record(row: _Row) -> IdempotencyRecord:
        return IdempotencyRecord(
            state=row.state,
            request_fingerprint=row.fingerprint,
            response_status=row.status,
            response_body=row.body,
            response_media_type="application/json" if row.body is not None else None,
            created_at=row.created_at,
        )

    def _owned(self, record_id, claimed_at) -> bool:
        row = self.rows.get(record_id)
        return (
            row is not None
            and row.state == IdempotencyState.in_progress
            and row.created_at == claimed_at
        )

    async def begin(self, *, request_fingerprint, expires_at, claimed_at, **scope):
        record_id = self._id(**scope)
        if record_id in self.rows:
            return IdempotencyBegin(created=False, record=self._record(self.rows[record_id]))
        row = _Row(IdempotencyState.in_progress, request_fingerprint, claimed_at)
        self.rows[record_id] = row
        return IdempotencyBegin(created=True, record=self._record(row))

    async def reclaim_stale(
        self, *, request_fingerprint, expires_at, claimed_at, stale_before, **scope
    ):
        record_id = self._id(**scope)
        row = self.rows.get(record_id)
        if row is None or row.state != IdempotencyState.in_progress:
            return False
        if row.created_at >= stale_before:
            return False
        self.rows[record_id] = _Row(IdempotencyState.in_progress, request_fingerprint, claimed_at)
        return True

    async def get(self, **scope):
        row = self.rows.get(self._id(**scope))
        return self._record(row) if row is not None else None

    async def renew(self, *, claimed_at, renewed_at, **scope):
        record_id = self._id(**scope)
        if not self._owned(record_id, claimed_at):
            return False
        self.rows[record_id] = replace(self.rows[record_id], created_at=renewed_at)
        return True

    async def complete(
        self,
        *,
        response_status,
        response_body,
        response_media_type,
        completed_at,
        claimed_at,
        **scope,
    ):
        record_id = self._id(**scope)
        if not self._owned(record_id, claimed_at):
            return False
        self.rows[record_id] = replace(
            self.rows[record_id],
            state=IdempotencyState.completed,
            status=response_status,
            body=response_body,
        )
        return True

    async def delete(self, *, claimed_at, **scope):
        record_id = self._id(**scope)
        if self._owned(record_id, claimed_at):
            del self.rows[record_id]

    def age(self, seconds: float) -> None:
        """Push every claim clock into the past, as if the owners had stopped renewing them."""
        for record_id, row in self.rows.items():
            self.rows[record_id] = replace(
                row, created_at=row.created_at - timedelta(seconds=seconds)
            )


# ── ASGI driver ─────────────────────────────────────────────────────────────────────────────────


def _principal() -> AuthPrincipal:
    key = SimpleNamespace(id=uuid.UUID(int=1), name="ci", permissions=None)
    user = SimpleNamespace(id=uuid.UUID(int=2), username="ci")
    return AuthPrincipal(user=user, key=key, is_full_access=False)


class _Handler:
    """A downstream app recording each run; a run can be held until released, or answer a status."""

    def __init__(self) -> None:
        self.runs: list[str] = []
        self.hold: asyncio.Event | None = None
        self.statuses: list[int] = []

    async def __call__(self, scope, receive, send) -> None:
        run = len(self.runs)
        self.runs.append(scope["path"])
        if run == 0 and self.hold is not None:
            await self.hold.wait()
        status = self.statuses[run] if run < len(self.statuses) else 202
        body = f'{{"run":{run},"path":"{scope["path"]}"}}'.encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})


def _middleware(handler: _Handler, *, inprogress_ttl_seconds: int = 300) -> IdempotencyMiddleware:
    settings = IdempotencySettings(
        enabled=True,
        ttl_hours=24,
        inprogress_ttl_seconds=inprogress_ttl_seconds,
        max_body_bytes=1024 * 1024,
    )
    return IdempotencyMiddleware(handler, settings)


async def _call(middleware, path: str, body: bytes = b"") -> tuple[int, bytes, dict]:
    """Send one keyed POST through the middleware; return (status, body, headers)."""
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(b"idempotency-key", _KEY.encode())],
        "state": {"principal": _principal()},
    }
    sent: list[dict] = []

    async def _receive() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    async def _send(message) -> None:
        sent.append(message)

    await middleware(scope, _receive, _send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], payload, dict(start.get("headers", []))


@pytest.fixture
def store(monkeypatch) -> _MemoryIdempotencyStore:
    memory = _MemoryIdempotencyStore()
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(idempotency=memory))
    return memory


# ── one key, two resources ───────────────────────────────────────────────────────────────────────


async def test_same_key_on_two_collections_runs_both_exports(fastapi_app, store) -> None:
    """A deterministic key reused on another collection is another operation: it runs, never replays
    the first collection's response."""
    handler = _Handler()
    middleware = _middleware(handler)

    _, first, _ = await _call(middleware, _EXPORT_A)
    status, second, headers = await _call(middleware, _EXPORT_B)

    assert handler.runs == [_EXPORT_A, _EXPORT_B]
    assert status == 202
    assert b"2222" in second and second != first
    assert b"idempotency-replayed" not in headers


async def test_same_key_on_the_same_collection_still_replays(fastapi_app, store) -> None:
    handler = _Handler()
    middleware = _middleware(handler)

    _, first, _ = await _call(middleware, _EXPORT_A)
    status, again, headers = await _call(middleware, _EXPORT_A)

    assert handler.runs == [_EXPORT_A]
    assert (status, again) == (202, first)
    assert headers[b"idempotency-replayed"] == b"true"


async def test_a_path_too_long_for_the_store_streams_through(fastapi_app, store) -> None:
    handler = _Handler()
    path = f"/api/v1/collections/{'x' * 600}/export"

    status, _, _ = await _call(_middleware(handler), path)

    assert status == 202
    assert handler.runs == [path]
    assert store.rows == {}


# ── a slow owner keeps its record; a stale one loses it ─────────────────────────────────────────


async def test_a_handler_slower_than_the_inprogress_ttl_is_not_run_twice(
    fastapi_app, store
) -> None:
    """The heartbeat renews the running request's claim, so a retry past the in-progress TTL gets 409
    instead of reclaiming the record and running the operation a second time."""
    handler = _Handler()
    handler.hold = asyncio.Event()
    middleware = _middleware(handler, inprogress_ttl_seconds=1)

    original = asyncio.create_task(_call(middleware, _EXPORT_A))
    await asyncio.sleep(1.5)
    retry_status, _, _ = await _call(middleware, _EXPORT_A)
    handler.hold.set()
    original_status, original_body, _ = await original
    replay_status, replay_body, _ = await _call(middleware, _EXPORT_A)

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
    handler = _Handler()
    handler.hold = asyncio.Event()
    handler.statuses = [late_status, 202]
    middleware = _middleware(handler)

    original = asyncio.create_task(_call(middleware, _EXPORT_A))
    await asyncio.sleep(0.05)
    store.age(3600)  # the original stopped renewing: its record is stale
    retry_status, retry_body, _ = await _call(middleware, _EXPORT_A)
    handler.hold.set()
    await original
    replay_status, replay_body, headers = await _call(middleware, _EXPORT_A)

    assert retry_status == 202
    assert len(handler.runs) == 2
    assert (replay_status, replay_body) == (202, retry_body)
    assert headers[b"idempotency-replayed"] == b"true"


async def test_a_stale_guard_is_not_taken_over_by_another_body(fastapi_app, store) -> None:
    handler = _Handler()
    handler.hold = asyncio.Event()
    middleware = _middleware(handler)

    original = asyncio.create_task(_call(middleware, _EXPORT_A, b'{"a":1}'))
    await asyncio.sleep(0.05)
    store.age(3600)
    status, body, _ = await _call(middleware, _EXPORT_A, b'{"a":2}')
    handler.hold.set()
    await original

    assert status == 422
    assert b"different request body" in body
    assert handler.runs == [_EXPORT_A]
    fingerprint = hashlib.sha256(b'{"a":1}').hexdigest()
    assert next(iter(store.rows.values())).fingerprint == fingerprint
