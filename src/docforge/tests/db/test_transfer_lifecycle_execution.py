# ====== Code Summary ======
# EXECUTES the conditional lifecycle of a `collection_transfer` row (TransferLifecycleApi) against a
# real Postgres. The worker, an arq re-delivery of the same task and the stuck-transfer reaper can all
# write the same row; each write is ``UPDATE ... WHERE status IN (...) RETURNING``, so whichever commits
# first wins and the others are refused instead of overwriting a committed outcome.
#
# Covered:
#   * a DONE row is never claimed again (a re-delivery after a crash past mark_done does nothing);
#   * the reap fails only stale RUNNING rows, in one statement: a row marked DONE is not reaped, a
#     fresh RUNNING one is not reaped, and two concurrent reapers never both return the same row;
#   * mark_done on a reaped row is refused and the row stays FAILED;
#   * the reap returns the collection an IMPORT recorded (kept for the user, never deleted).

# ====== Standard Library Imports ======
import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.apis import TransferLifecycleApi
from shared_libs.services.db.postgresql.tables import (
    Collection,
    CollectionTransfer,
    TransferKind,
    TransferStatus,
)

pytestmark = pytest.mark.db

_HORIZON_SECONDS = 3600.0


@pytest.fixture
async def engine(migrated_db_dsn: str) -> AsyncIterator[AsyncEngine]:
    """One engine per test; each session below takes its own connection from it."""
    db_engine = create_async_engine(migrated_db_dsn)
    try:
        yield db_engine
    finally:
        await db_engine.dispose()


async def _seed_collection(engine: AsyncEngine) -> uuid.UUID:
    """Seed and commit one collection (an import's freshly created one)."""
    async with AsyncSession(engine) as session:
        collection = Collection(
            name=f"transfer-{uuid.uuid4().hex[:8]}",
            supported_formats=["pdf"],
            max_file_size_bytes=10_000_000,
        )
        session.add(collection)
        await session.flush()
        collection_id = collection.id
        await session.commit()
    return collection_id


async def _seed_transfer(
    engine: AsyncEngine,
    status: TransferStatus,
    *,
    idle_seconds: float = 0.0,
    collection_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Seed and commit one IMPORT row at ``status``, last touched ``idle_seconds`` ago."""
    async with AsyncSession(engine) as session:
        row = CollectionTransfer(
            kind=TransferKind.IMPORT,
            status=status,
            collection_id=collection_id,
            started_at=datetime.now(UTC),
        )
        session.add(row)
        await session.flush()
        transfer_id = row.id
        await session.execute(
            text(
                "UPDATE collection_transfer SET updated_at = now() - make_interval(secs => :idle) "
                "WHERE id = :id"
            ),
            {"idle": idle_seconds, "id": transfer_id},
        )
        await session.commit()
    return transfer_id


async def _status(engine: AsyncEngine, transfer_id: uuid.UUID) -> TransferStatus:
    """The row's committed status, read on a fresh session."""
    async with AsyncSession(engine) as session:
        return (
            await session.execute(
                select(CollectionTransfer.status).where(CollectionTransfer.id == transfer_id)
            )
        ).scalar_one()


async def _reap(engine: AsyncEngine) -> list[uuid.UUID]:
    """Run one reap in its own session and commit it; return the reaped ids."""
    async with AsyncSession(engine) as session:
        rows = await TransferLifecycleApi.reap_stale(
            session, _HORIZON_SECONDS, "reaped", datetime.now(UTC)
        )
        await session.commit()
    return [row.id for row in rows]


async def _transition(engine: AsyncEngine, transfer_id: uuid.UUID, allowed, **values) -> bool:
    """Run one conditional transition in its own session and commit it."""
    async with AsyncSession(engine) as session:
        took = await TransferLifecycleApi.transition(session, transfer_id, allowed, **values)
        await session.commit()
    return took


# ── Transitions ───────────────────────────────────────────────────────────────────────────────


async def test_a_done_row_is_not_claimed_again(engine: AsyncEngine) -> None:
    transfer_id = await _seed_transfer(engine, TransferStatus.DONE)

    took = await _transition(
        engine, transfer_id, (TransferStatus.PENDING,), status=TransferStatus.RUNNING
    )

    assert took is False
    assert await _status(engine, transfer_id) == TransferStatus.DONE


async def test_a_pending_row_is_claimed_once(engine: AsyncEngine) -> None:
    transfer_id = await _seed_transfer(engine, TransferStatus.PENDING)
    claim = {"allowed": (TransferStatus.PENDING,), "status": TransferStatus.RUNNING}

    first = await _transition(engine, transfer_id, **claim)
    second = await _transition(engine, transfer_id, **claim)

    assert (first, second) == (True, False)
    assert await _status(engine, transfer_id) == TransferStatus.RUNNING


async def test_mark_done_on_a_reaped_row_is_refused(engine: AsyncEngine) -> None:
    transfer_id = await _seed_transfer(
        engine, TransferStatus.RUNNING, idle_seconds=_HORIZON_SECONDS * 2
    )
    assert await _reap(engine) == [transfer_id]

    took = await _transition(
        engine, transfer_id, (TransferStatus.RUNNING,), status=TransferStatus.DONE
    )

    assert took is False
    assert await _status(engine, transfer_id) == TransferStatus.FAILED


# ── Reap ──────────────────────────────────────────────────────────────────────────────────────


async def test_reap_takes_only_stale_running_rows(engine: AsyncEngine) -> None:
    stale = await _seed_transfer(engine, TransferStatus.RUNNING, idle_seconds=_HORIZON_SECONDS * 2)
    done = await _seed_transfer(engine, TransferStatus.DONE, idle_seconds=_HORIZON_SECONDS * 2)
    fresh = await _seed_transfer(engine, TransferStatus.RUNNING)

    reaped = await _reap(engine)

    assert stale in reaped
    assert done not in reaped and fresh not in reaped
    assert await _status(engine, done) == TransferStatus.DONE
    assert await _status(engine, fresh) == TransferStatus.RUNNING


async def test_reap_returns_the_recorded_collection(engine: AsyncEngine) -> None:
    collection_id = await _seed_collection(engine)
    transfer_id = await _seed_transfer(
        engine,
        TransferStatus.RUNNING,
        idle_seconds=_HORIZON_SECONDS * 2,
        collection_id=collection_id,
    )

    async with AsyncSession(engine) as session:
        rows = await TransferLifecycleApi.reap_stale(
            session, _HORIZON_SECONDS, "reaped", datetime.now(UTC)
        )
        await session.commit()

    reaped = {row.id: row for row in rows}
    assert reaped[transfer_id].collection_id == collection_id
    assert reaped[transfer_id].kind == TransferKind.IMPORT


async def test_two_concurrent_reapers_never_take_the_same_row(engine: AsyncEngine) -> None:
    transfer_id = await _seed_transfer(
        engine, TransferStatus.RUNNING, idle_seconds=_HORIZON_SECONDS * 2
    )

    first, second = await asyncio.gather(_reap(engine), _reap(engine))

    assert (first + second).count(transfer_id) == 1
