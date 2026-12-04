# ====== Code Summary ======
# EXECUTES the WAITING job state against a real Postgres (migration c4d8e2f6a9b1):
#   * mark_waiting parks a RUNNING ingest job (document WAITING, open stage row closed, wait counted)
#     and is a no-op on a row that is no longer RUNNING;
#   * a WAITING job whose resume task is gone survives every reaper pass (dead worker, over-timeout,
#     lost-queued), is listed as due by the resumer and is claimed back to RUNNING by mark_running,
#     which clears the current wait but keeps the wait history;
#   * a wait past its ceiling fails (job and document FAILED, provider_quota_wait_expired);
#   * a WAITING job keeps the document's active-job lock (a second active job is refused) and is
#     cancelled at once by the queued-only cancel;
#   * a cooperative cancel is never lost across a wait, in either order (flag then park: the job is
#     not parked; park then flag: the claim refuses it and the resumer cancels it);
#   * the claim records ``force`` and the correlation id, and the due read hands them back.
# Each test seeds its own collection, document and job, so the tests are order-independent.

# ====== Standard Library Imports ======
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import WAIT_EXPIRED, JobsFacade, JobWaitFacade
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.tables import (
    Collection,
    Document,
    DocumentStatus,
    Job,
    JobStageEvent,
    JobStatus,
    SourceKind,
)

pytestmark = pytest.mark.db

_LONG_AGO = datetime.now(UTC) - timedelta(days=3)


@pytest.fixture
async def engine(migrated_db_dsn: str) -> AsyncIterator[AsyncEngine]:
    db_engine = create_async_engine(migrated_db_dsn)
    try:
        yield db_engine
    finally:
        await db_engine.dispose()


@pytest.fixture
async def facades(migrated_db_dsn: str) -> AsyncIterator[tuple[JobsFacade, JobWaitFacade]]:
    client = PostgresClient(migrated_db_dsn)
    try:
        yield JobsFacade(client), JobWaitFacade(client)
    finally:
        await client.dispose()


async def _seed(
    engine: AsyncEngine,
    job_status: JobStatus,
    doc_status: DocumentStatus,
    **job_fields: object,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed and COMMIT one collection + document + ingest job (old, silent); return (job, document)."""
    async with AsyncSession(engine) as session:
        collection = Collection(
            name=f"waiting-{uuid.uuid4().hex[:8]}",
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
            status=doc_status,
            pipeline_version="v1",
        )
        session.add(document)
        await session.flush()
        job = Job(
            document_id=document.id,
            collection_id=collection.id,
            status=job_status,
            worker_id="worker-gone",
            created_at=_LONG_AGO,
            updated_at=_LONG_AGO,
            started_at=_LONG_AGO,
            **job_fields,
        )
        session.add(job)
        await session.flush()
        ids = (job.id, document.id)
        await session.commit()
    return ids


async def _seed_waiting(engine: AsyncEngine, since: datetime) -> tuple[uuid.UUID, uuid.UUID]:
    """A WAITING job whose resume time passed an hour ago and whose first wait began at ``since``."""
    return await _seed(
        engine,
        JobStatus.WAITING,
        DocumentStatus.WAITING,
        wait_reason="quota_exhausted",
        wait_resume_at=datetime.now(UTC) - timedelta(hours=1),
        wait_since=since,
        wait_count=1,
        wait_scope={"window": "day"},
        wait_stage="enrich",
    )


async def _job(engine: AsyncEngine, job_id: uuid.UUID) -> Job:
    async with AsyncSession(engine) as session:
        job = await session.scalar(select(Job).where(Job.id == job_id))
    assert job is not None
    return job


async def _doc_status(engine: AsyncEngine, document_id: uuid.UUID) -> DocumentStatus | None:
    async with AsyncSession(engine) as session:
        return await session.scalar(select(Document.status).where(Document.id == document_id))


async def test_mark_waiting_parks_a_running_ingest_job(engine: AsyncEngine, facades) -> None:
    _jobs, waits = facades
    job_id, document_id = await _seed(engine, JobStatus.RUNNING, DocumentStatus.PROCESSING)
    async with AsyncSession(engine) as session:
        session.add(JobStageEvent(job_id=job_id, stage="enrich", status="running"))
        await session.commit()
    now = datetime.now(UTC)

    wait = await waits.mark_waiting(
        job_id,
        reason="quota_exhausted",
        resume_at=now + timedelta(hours=1),
        now=now,
        stage="enrich",
    )

    assert wait == 1
    job = await _job(engine, job_id)
    assert (job.status, job.worker_id, job.wait_count, job.wait_stage) == (
        JobStatus.WAITING,
        None,
        1,
        "enrich",
    )
    assert job.wait_since is not None
    assert await _doc_status(engine, document_id) == DocumentStatus.WAITING
    async with AsyncSession(engine) as session:
        event = await session.scalar(select(JobStageEvent).where(JobStageEvent.job_id == job_id))
    assert event is not None and event.status == "waiting" and event.finished_at is not None


async def test_mark_waiting_never_parks_a_job_that_is_no_longer_running(
    engine: AsyncEngine, facades
) -> None:
    _jobs, waits = facades
    job_id, document_id = await _seed(engine, JobStatus.CANCELLED, DocumentStatus.CANCELLED)
    now = datetime.now(UTC)

    assert await waits.mark_waiting(job_id, reason="q", resume_at=now, now=now) is None

    assert (await _job(engine, job_id)).status == JobStatus.CANCELLED
    assert await _doc_status(engine, document_id) == DocumentStatus.CANCELLED


async def test_a_waiting_job_survives_every_reaper_pass_and_is_resumed(
    engine: AsyncEngine, facades
) -> None:
    jobs, waits = facades
    job_id, document_id = await _seed_waiting(engine, since=_LONG_AGO)

    # 1. Silent for days on a gone worker, past every timeout: no reaper pass touches it.
    assert job_id not in await jobs.reap_stale(1.0, 1.0)
    assert job_id not in await jobs.reap_over_job_timeout(1.0, 0.0, 1.0)
    assert job_id not in await jobs.list_pending_older_than(1.0, 10_000)
    assert await jobs.fail_lost_queued([job_id]) == []
    assert (await _job(engine, job_id)).status == JobStatus.WAITING

    # 2. The resumer sees it due, and the ordinary claim takes it back.
    due = await waits.list_due(datetime.now(UTC), 10_000)
    assert job_id in {entry.job_id for entry in due}
    assert await jobs.mark_running(job_id, "worker-2", 1, datetime.now(UTC)) is True

    job = await _job(engine, job_id)
    assert (job.status, job.wait_reason, job.wait_resume_at, job.wait_scope) == (
        JobStatus.RUNNING,
        None,
        None,
        None,
    )
    assert job.wait_since is not None and job.wait_count == 1
    assert await _doc_status(engine, document_id) == DocumentStatus.WAITING


async def test_a_wait_past_its_ceiling_fails_with_its_document(
    engine: AsyncEngine, facades
) -> None:
    _jobs, waits = facades
    expired, expired_doc = await _seed_waiting(engine, since=datetime.now(UTC) - timedelta(days=15))
    recent, _ = await _seed_waiting(engine, since=datetime.now(UTC) - timedelta(days=1))

    failed = await waits.expire(datetime.now(UTC) - timedelta(days=14), 10_000)

    assert expired in failed and recent not in failed
    job = await _job(engine, expired)
    assert (job.status, job.error_type) == (JobStatus.FAILED, WAIT_EXPIRED)
    assert await _doc_status(engine, expired_doc) == DocumentStatus.FAILED
    assert (await _job(engine, recent)).status == JobStatus.WAITING


async def test_a_waiting_job_keeps_the_document_lock(engine: AsyncEngine) -> None:
    job_id, document_id = await _seed_waiting(engine, since=_LONG_AGO)
    collection_id = (await _job(engine, job_id)).collection_id

    with pytest.raises(IntegrityError):
        async with AsyncSession(engine) as session:
            session.add(Job(document_id=document_id, collection_id=collection_id))
            await session.commit()


async def test_a_waiting_job_is_cancelled_at_once(engine: AsyncEngine, facades) -> None:
    jobs, _waits = facades
    job_id, document_id = await _seed_waiting(engine, since=_LONG_AGO)

    cancelled = await jobs.force_terminate(job_id, "cancelled", queued_only=True)

    assert cancelled is not None
    assert (await _job(engine, job_id)).status == JobStatus.CANCELLED
    assert await _doc_status(engine, document_id) == DocumentStatus.CANCELLED


async def test_a_job_asked_to_stop_is_never_parked(engine: AsyncEngine, facades) -> None:
    _jobs, waits = facades
    # Cancel flag first, then the worker tries to park: the worker must honour the cancel instead.
    job_id, _doc = await _seed(
        engine, JobStatus.RUNNING, DocumentStatus.PROCESSING, cancel_requested=True
    )
    now = datetime.now(UTC)

    assert await waits.mark_waiting(job_id, reason="q", resume_at=now, now=now) is None
    assert (await _job(engine, job_id)).status == JobStatus.RUNNING


async def test_a_cancel_raised_on_a_parked_job_is_never_wiped_by_its_resume(
    engine: AsyncEngine, facades
) -> None:
    jobs, waits = facades
    # The job parked first, then the cancel flag landed: no claim may run it again.
    job_id, document_id = await _seed_waiting(engine, since=_LONG_AGO)
    async with AsyncSession(engine) as session:
        job = await session.get(Job, job_id)
        assert job is not None
        job.cancel_requested = True
        await session.commit()

    assert await jobs.mark_running(job_id, "worker-2", 1, datetime.now(UTC)) is False
    due = await waits.list_due(datetime.now(UTC), 10_000)
    assert job_id not in {entry.job_id for entry in due}

    assert job_id in await waits.cancel_requested(10_000)
    assert (await _job(engine, job_id)).status == JobStatus.CANCELLED
    assert await _doc_status(engine, document_id) == DocumentStatus.CANCELLED


async def test_the_claim_records_the_arguments_the_resume_replays(
    engine: AsyncEngine, facades
) -> None:
    jobs, waits = facades
    job_id, _doc = await _seed(engine, JobStatus.PENDING, DocumentStatus.PENDING)

    assert await jobs.mark_running(
        job_id, "worker-1", 1, datetime.now(UTC), force=True, correlation_id="req-9"
    )
    now = datetime.now(UTC)
    assert await waits.mark_waiting(job_id, reason="q", resume_at=now, now=now) == 1

    due = {entry.job_id: entry for entry in await waits.list_due(now, 10_000)}
    assert (due[job_id].force, due[job_id].correlation_id) == (True, "req-9")


async def test_the_stall_count_is_written_by_the_park_and_kept_by_the_claim(
    engine: AsyncEngine, facades
) -> None:
    """``wait_stalled`` (migration d7a2c5e9f1b3) survives the resume's claim, like ``wait_count``."""
    jobs, waits = facades
    job_id, _doc = await _seed(engine, JobStatus.RUNNING, DocumentStatus.PROCESSING)
    now = datetime.now(UTC)

    assert await waits.mark_waiting(job_id, reason="q", resume_at=now, now=now, stalled=3) == 1
    assert (await _job(engine, job_id)).wait_stalled == 3
    assert await jobs.mark_running(job_id, "worker-1", 1, datetime.now(UTC))

    job = await _job(engine, job_id)
    assert (job.status, job.wait_count, job.wait_stalled) == (JobStatus.RUNNING, 1, 3)
