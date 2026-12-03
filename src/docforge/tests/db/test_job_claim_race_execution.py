# ====== Code Summary ======
# EXECUTES the race between a worker's claim of a queued job (``JobApi.mark_running``) and a cancel
# of the same job (``JobApi.mark_terminal`` → CANCELLED) against a real Postgres, two sessions racing.
#
# The worker reads the job at dequeue (still PENDING), then claims it. A cancel of the queued job can
# commit in between. The claim is a conditional ``UPDATE ... WHERE status = 'pending' RETURNING``: it
# blocks on the row lock the cancel holds, Postgres re-evaluates the WHERE on the committed row, and the
# claim matches nothing. A load-then-mutate claim would instead write RUNNING over the committed
# CANCELLED and clear the stop flag, and the cancelled job would run to DONE. Only a real database
# exercises the lock wait and the re-evaluation: a mock cannot catch this class of defect.
#
# Covered:
#   * the cancel holds the row lock when the claim arrives: the claim waits, the cancel commits, the
#     claim is refused, and the job stays CANCELLED with its stop flag raised;
#   * the claim commits first: the cancel that follows still wins (CANCELLED, flag raised);
#   * a terminal or already-running row is never claimed, and a fresh PENDING row is;
#   * the cancel of a QUEUED job (``from_statuses=(PENDING,)``) leaves a row claimed after its read
#     RUNNING, untouched, and still cancels a row that is really queued.
#
# Each test seeds its own collection, document and job, so the tests are order-independent.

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
from shared_libs.services.db.postgresql.apis import JobApi
from shared_libs.services.db.postgresql.tables import (
    Collection,
    Document,
    DocumentStatus,
    Job,
    JobStatus,
    SourceKind,
)

pytestmark = pytest.mark.db

#: How long the test waits for the claim to queue behind the cancel's row lock (bounded polling).
_LOCK_WAIT_TIMEOUT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.05


@pytest.fixture
async def engine(migrated_db_dsn: str) -> AsyncIterator[AsyncEngine]:
    """One engine per test; each session below takes its own connection from it."""
    db_engine = create_async_engine(migrated_db_dsn)
    try:
        yield db_engine
    finally:
        await db_engine.dispose()


async def _seed_job(engine: AsyncEngine, job_status: JobStatus) -> uuid.UUID:
    """Seed and COMMIT one collection + document + job at ``job_status``; return the job id."""
    async with AsyncSession(engine) as session:
        collection = Collection(
            name=f"claim-race-{uuid.uuid4().hex[:8]}",
            supported_formats=["pdf"],
            max_file_size_bytes=10_000_000,
        )
        session.add(collection)
        await session.flush()
        document = Document(
            collection_id=collection.id,
            source_hash=f"hash-{uuid.uuid4().hex}",
            filename="doc.pdf",
            format="pdf",
            mime_type="application/pdf",
            file_size=1024,
            source_kind=SourceKind.DIGITAL_BORN,
            status=DocumentStatus.PENDING,
            pipeline_version="v1",
        )
        session.add(document)
        await session.flush()
        job = Job(document_id=document.id, collection_id=collection.id, status=job_status)
        session.add(job)
        await session.flush()
        job_id = job.id
        await session.commit()
    return job_id


async def _row(engine: AsyncEngine, job_id: uuid.UUID) -> tuple[JobStatus, bool, str | None]:
    """The job's committed (status, cancel_requested, worker_id), read on a fresh session."""
    async with AsyncSession(engine) as session:
        row = (
            await session.execute(
                select(Job.status, Job.cancel_requested, Job.worker_id).where(Job.id == job_id)
            )
        ).one()
    return row.status, row.cancel_requested, row.worker_id


async def _claim(session: AsyncSession, job_id: uuid.UUID) -> bool:
    """The worker side: claim the job and commit, as the facade does."""
    claimed = await JobApi.mark_running(
        session, job_id, worker_id="worker-1", attempt=1, started_at=datetime.now(UTC)
    )
    await session.commit()
    return claimed


async def _cancel(session: AsyncSession, job_id: uuid.UUID) -> Job | None:
    """The API side: force-cancel the queued job (the shared terminal primitive), NOT committed."""
    return await JobApi.mark_terminal(
        session,
        job_id,
        status=JobStatus.CANCELLED,
        reason="cancelled while queued (before it ran)",
        finished_at=datetime.now(UTC),
    )


async def _wait_until_blocked_on_a_lock(engine: AsyncEngine, pid: int) -> None:
    """Poll until backend ``pid`` waits on a lock (the claim queued behind the cancel), bounded.

    Each poll runs in its own transaction: Postgres snapshots ``pg_stat_activity`` once per
    transaction, so polling inside a single one would keep reading the first answer.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _LOCK_WAIT_TIMEOUT_SECONDS
    while loop.time() < deadline:
        async with engine.connect() as probe:
            wait_type = await probe.scalar(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}
            )
        if wait_type == "Lock":
            return
        await asyncio.sleep(_LOCK_POLL_SECONDS)
    pytest.fail(
        f"the claim never waited on the cancel's row lock within {_LOCK_WAIT_TIMEOUT_SECONDS}s"
    )


async def test_a_cancel_holding_the_row_wins_over_a_concurrent_claim(engine: AsyncEngine) -> None:
    """The race of the defect: the cancel has updated the row but not committed yet when the worker
    claims. The claim must wait on the row lock, then find the committed CANCELLED and do nothing."""
    job_id = await _seed_job(engine, JobStatus.PENDING)

    async with AsyncSession(engine) as cancel_session, AsyncSession(engine) as worker_session:
        # 1. The worker's dequeue read: the job is still PENDING (the cancel has not happened yet).
        seen = await worker_session.scalar(select(Job.status).where(Job.id == job_id))
        assert seen == JobStatus.PENDING
        worker_pid = await worker_session.scalar(text("SELECT pg_backend_pid()"))

        # 2. The cancel updates the row and holds its lock (its transaction is still open).
        assert await _cancel(cancel_session, job_id) is not None

        # 3. The worker claims: it must queue behind the cancel's row lock.
        claim = asyncio.create_task(_claim(worker_session, job_id))
        await _wait_until_blocked_on_a_lock(engine, worker_pid)
        assert not claim.done()

        # 4. The cancel commits; the claim wakes up, re-evaluates its WHERE and matches nothing.
        await cancel_session.commit()
        claimed = await asyncio.wait_for(claim, timeout=_LOCK_WAIT_TIMEOUT_SECONDS)

    assert claimed is False
    status, cancel_requested, worker_id = await _row(engine, job_id)
    assert status == JobStatus.CANCELLED
    assert cancel_requested is True
    assert worker_id is None


async def test_a_cancel_after_the_claim_still_wins(engine: AsyncEngine) -> None:
    """The other order: the claim commits first, then the cancel. The cancel still finds a live row,
    makes it CANCELLED and raises the stop flag the running worker honours at its next stage."""
    job_id = await _seed_job(engine, JobStatus.PENDING)

    async with AsyncSession(engine) as worker_session:
        assert await _claim(worker_session, job_id) is True
    async with AsyncSession(engine) as cancel_session:
        assert await _cancel(cancel_session, job_id) is not None
        await cancel_session.commit()

    status, cancel_requested, _worker_id = await _row(engine, job_id)
    assert status == JobStatus.CANCELLED
    assert cancel_requested is True


@pytest.mark.parametrize(
    "job_status",
    [JobStatus.CANCELLED, JobStatus.FAILED, JobStatus.DONE, JobStatus.RUNNING],
)
async def test_a_row_that_is_not_pending_is_never_claimed(
    engine: AsyncEngine, job_status: JobStatus
) -> None:
    """A terminal row (a zombie re-delivery) or a row another worker runs is left exactly as it is."""
    job_id = await _seed_job(engine, job_status)

    async with AsyncSession(engine) as worker_session:
        claimed = await _claim(worker_session, job_id)

    assert claimed is False
    status, _cancel_requested, worker_id = await _row(engine, job_id)
    assert status == job_status
    assert worker_id is None


async def test_a_pending_row_is_claimed(engine: AsyncEngine) -> None:
    """Control: with no cancel in sight, the queued job is claimed for the worker."""
    job_id = await _seed_job(engine, JobStatus.PENDING)

    async with AsyncSession(engine) as worker_session:
        claimed = await _claim(worker_session, job_id)

    assert claimed is True
    status, cancel_requested, worker_id = await _row(engine, job_id)
    assert status == JobStatus.RUNNING
    assert cancel_requested is False
    assert worker_id == "worker-1"


async def _cancel_queued(session: AsyncSession, job_id: uuid.UUID) -> Job | None:
    """The API side of a cancel decided on a PENDING read: it admits only a still-PENDING row."""
    return await JobApi.mark_terminal(
        session,
        job_id,
        status=JobStatus.CANCELLED,
        reason="cancelled while queued (before it ran)",
        finished_at=datetime.now(UTC),
        from_statuses=(JobStatus.PENDING,),
    )


async def test_a_queued_cancel_never_flips_a_row_claimed_after_its_read(
    engine: AsyncEngine,
) -> None:
    """The route read PENDING, the worker claimed, then the queued-only cancel arrives: no-op."""
    job_id = await _seed_job(engine, JobStatus.PENDING)

    async with AsyncSession(engine) as worker_session:
        assert await _claim(worker_session, job_id) is True
    async with AsyncSession(engine) as cancel_session:
        assert await _cancel_queued(cancel_session, job_id) is None
        await cancel_session.commit()

    status, cancel_requested, worker_id = await _row(engine, job_id)
    assert status == JobStatus.RUNNING
    assert cancel_requested is False
    assert worker_id == "worker-1"


async def test_a_queued_cancel_cancels_a_row_still_queued(engine: AsyncEngine) -> None:
    """Control: a row that is really queued is cancelled by the queued-only transition."""
    job_id = await _seed_job(engine, JobStatus.PENDING)

    async with AsyncSession(engine) as cancel_session:
        assert await _cancel_queued(cancel_session, job_id) is not None
        await cancel_session.commit()

    status, cancel_requested, _worker_id = await _row(engine, job_id)
    assert status == JobStatus.CANCELLED
    assert cancel_requested is True
