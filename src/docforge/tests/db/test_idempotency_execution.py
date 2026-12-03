# ====== Code Summary ======
# EXECUTES the idempotency data layer (IdempotencyApi + IdempotencyFacade) against a real Postgres —
# the UNIQUE guard (uq_idempotency_key_scope) that a shape-only unit test never triggers, plus the
# complete/renew/delete/prune SQL. Covers: a fresh guard insert; a concurrent/duplicate insert raising
# the UniqueViolation that the façade translates into a conflict (created=False + the incumbent row);
# complete caching the response for replay; delete dropping a row so a retry can re-run; complete,
# renew and delete acting only for the holder of the claim clock (a reclaimed record is left to its
# new owner); and prune deleting strictly-expired rows.
#
# Each test opens its own engine/session against the session-scoped migrated throwaway db; the
# idempotency table is emptied at the top of each test so the suite is order-independent.

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from shared_libs.services.db.facades import IdempotencyFacade
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis import IdempotencyApi
from shared_libs.services.db.postgresql.tables import IdempotencyKey, IdempotencyState

pytestmark = pytest.mark.db

_NOW = datetime(2026, 6, 1, tzinfo=UTC)
_SCOPE = "key:11111111-1111-1111-1111-111111111111"
_METHOD = "POST"
_PATH = "/api/v1/collections"
_KEY = "idem-key-1"
_FP = "a" * 64
# A claim clock with microseconds: the owner's later conditional writes must match it exactly.
_CLAIM = datetime(2026, 6, 1, 12, 0, 0, 123456, tzinfo=UTC)


@pytest.fixture
async def session(migrated_db_dsn: str) -> AsyncIterator[AsyncSession]:
    """A fresh engine + session per test, with the idempotency table emptied first."""
    engine = create_async_engine(migrated_db_dsn)
    try:
        async with AsyncSession(engine) as db_session:
            await db_session.execute(delete(IdempotencyKey))
            await db_session.commit()
            yield db_session
    finally:
        await engine.dispose()


@pytest.fixture
async def facade(migrated_db_dsn: str, session: AsyncSession) -> AsyncIterator[IdempotencyFacade]:
    """An IdempotencyFacade over a real PostgresClient. Depends on ``session`` so the table is emptied
    first (order-independent), then runs on its own engine (disposed on teardown)."""
    client = PostgresClient(migrated_db_dsn)
    try:
        yield IdempotencyFacade(client)
    finally:
        await client.dispose()


# ── the UNIQUE guard (raw API) ────────────────────────────────────────────────────────────────


async def test_insert_then_duplicate_raises_unique_violation(session) -> None:
    """A second insert on the same (scope, method, path, key) raises the UNIQUE guard violation."""
    await IdempotencyApi.insert_in_progress(
        session,
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=_CLAIM,
    )
    await session.commit()

    with pytest.raises(IntegrityError) as exc:
        await IdempotencyApi.insert_in_progress(
            session,
            actor_scope=_SCOPE,
            method=_METHOD,
            path=_PATH,
            idempotency_key=_KEY,
            request_fingerprint=_FP,
            expires_at=_NOW + timedelta(hours=24),
            claimed_at=_CLAIM,
        )
    # The violated constraint is the named scope guard — the SQLAlchemy asyncpg adapter nests the
    # native asyncpg error (which carries constraint_name) under the wrapper's __cause__.
    native = exc.value.orig.__cause__
    assert getattr(native, "constraint_name", None) == "uq_idempotency_key_scope"
    await session.rollback()


# ── the façade (begin conflict signalling, complete, delete, prune) ─────────────────────────────


async def test_begin_creates_then_conflicts(facade) -> None:
    """First begin wins (created=True); a second returns the incumbent in-progress row (created=False)."""
    first = await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=_CLAIM,
    )
    assert first.created is True
    assert first.record.state == IdempotencyState.in_progress

    second = await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        request_fingerprint="b" * 64,  # a different body — the façade still returns the incumbent
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=_CLAIM,
    )
    # 1. The lost race is signalled, and the incumbent row (its ORIGINAL fingerprint) is returned.
    assert second.created is False
    assert second.record is not None
    assert second.record.request_fingerprint == _FP
    assert second.record.state == IdempotencyState.in_progress


async def test_complete_caches_response_for_replay(facade) -> None:
    """complete flips the record to completed and stores the response bytes for verbatim replay."""
    await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=_CLAIM,
    )
    owned = await facade.complete(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        response_status=201,
        response_body=b'{"id":"x"}',
        response_media_type="application/json",
        completed_at=_NOW,
        claimed_at=_CLAIM,
    )
    assert owned is True

    record = await facade.get(actor_scope=_SCOPE, method=_METHOD, path=_PATH, idempotency_key=_KEY)
    assert record.state == IdempotencyState.completed
    assert record.response_status == 201
    assert record.response_body == b'{"id":"x"}'
    assert record.response_media_type == "application/json"


async def test_delete_lets_a_retry_reinsert(facade) -> None:
    """delete drops the in-progress row so a subsequent begin wins the insert afresh."""
    await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=_CLAIM,
    )
    await facade.delete(
        actor_scope=_SCOPE, method=_METHOD, path=_PATH, idempotency_key=_KEY, claimed_at=_CLAIM
    )

    # The row is gone → a retry wins the insert again (created=True), not a 409-conflict.
    retry = await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key=_KEY,
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=_CLAIM,
    )
    assert retry.created is True


async def test_prune_deletes_strictly_expired(facade, session) -> None:
    """prune removes rows whose expires_at is before the cutoff, keeping the rest."""
    # Two rows: one already expired, one still live (distinct keys → distinct guard rows).
    await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key="expired",
        request_fingerprint=_FP,
        expires_at=_NOW - timedelta(hours=1),
        claimed_at=_CLAIM,
    )
    await facade.begin(
        actor_scope=_SCOPE,
        method=_METHOD,
        path=_PATH,
        idempotency_key="live",
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=1),
        claimed_at=_CLAIM,
    )

    deleted = await facade.prune(_NOW)
    assert deleted == 1

    live = await facade.get(actor_scope=_SCOPE, method=_METHOD, path=_PATH, idempotency_key="live")
    gone = await facade.get(
        actor_scope=_SCOPE, method=_METHOD, path=_PATH, idempotency_key="expired"
    )
    assert live is not None and gone is None


# ── ownership: only the holder of the claim clock completes, renews or drops the record ─────────

_ID = {"actor_scope": _SCOPE, "method": _METHOD, "path": _PATH, "idempotency_key": _KEY}


async def test_a_reclaimed_record_ignores_its_former_owner(facade) -> None:
    """After a retry reclaimed the record, the former owner can neither complete nor drop it."""
    await facade.begin(
        **_ID, request_fingerprint=_FP, expires_at=_NOW + timedelta(hours=24), claimed_at=_CLAIM
    )
    reclaimed_at = _CLAIM + timedelta(minutes=10)
    assert await facade.reclaim_stale(
        **_ID,
        request_fingerprint=_FP,
        expires_at=reclaimed_at + timedelta(hours=24),
        claimed_at=reclaimed_at,
        stale_before=_CLAIM + timedelta(minutes=5),
    )

    # 1. The former owner's writes match nothing: the record stays the new owner's, in progress.
    late = await facade.complete(
        **_ID,
        response_status=202,
        response_body=b"late",
        response_media_type="application/json",
        completed_at=_NOW,
        claimed_at=_CLAIM,
    )
    await facade.delete(**_ID, claimed_at=_CLAIM)
    record = await facade.get(**_ID)
    assert late is False
    assert record is not None and record.state == IdempotencyState.in_progress

    # 2. The new owner completes it.
    assert await facade.complete(
        **_ID,
        response_status=202,
        response_body=b"new",
        response_media_type="application/json",
        completed_at=_NOW,
        claimed_at=reclaimed_at,
    )
    record = await facade.get(**_ID)
    assert record.state == IdempotencyState.completed and record.response_body == b"new"


async def test_renew_moves_only_the_owners_clock(facade) -> None:
    """A renewal by the owner keeps the record fresh (not reclaimable); a stranger's renewal fails."""
    await facade.begin(
        **_ID, request_fingerprint=_FP, expires_at=_NOW + timedelta(hours=24), claimed_at=_CLAIM
    )
    renewed_at = _CLAIM + timedelta(minutes=10)

    assert not await facade.renew(**_ID, claimed_at=_NOW, renewed_at=renewed_at)
    assert await facade.renew(**_ID, claimed_at=_CLAIM, renewed_at=renewed_at)
    record = await facade.get(**_ID)
    assert record.created_at == renewed_at

    # The renewed record is not stale for a retry whose cutoff predates the renewal.
    assert not await facade.reclaim_stale(
        **_ID,
        request_fingerprint=_FP,
        expires_at=_NOW + timedelta(hours=24),
        claimed_at=renewed_at + timedelta(minutes=1),
        stale_before=_CLAIM + timedelta(minutes=5),
    )
