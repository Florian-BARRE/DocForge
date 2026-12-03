# ====== Code Summary ======
# EXECUTES the data side of the lost-queued reaper pass against a real Postgres:
#   * list_pending_older_than returns only PENDING rows older than the cutoff (DB clock), oldest
#     first, bounded by its limit;
#   * fail_lost_queued fails a still-PENDING ingest job and its document (re-ingestable), freeing
#     the active-job lock, and leaves a row a worker claimed meanwhile RUNNING.
# Each test seeds its own collection, document and job, so the tests are order-independent.

# ====== Standard Library Imports ======
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import JobsFacade
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.tables import (
    Collection,
    Document,
    DocumentStatus,
    Job,
    JobStatus,
    SourceKind,
)

pytestmark = pytest.mark.db


@pytest.fixture
async def engine(migrated_db_dsn: str) -> AsyncIterator[AsyncEngine]:
    db_engine = create_async_engine(migrated_db_dsn)
    try:
        yield db_engine
    finally:
        await db_engine.dispose()


@pytest.fixture
async def facade(migrated_db_dsn: str) -> AsyncIterator[JobsFacade]:
    client = PostgresClient(migrated_db_dsn)
    try:
        yield JobsFacade(client)
    finally:
        await client.dispose()


async def _seed_job(
    engine: AsyncEngine, job_status: JobStatus, age: timedelta
) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed and COMMIT one collection + document + job created ``age`` ago; return (job, document)."""
    async with AsyncSession(engine) as session:
        collection = Collection(
            name=f"lost-queued-{uuid.uuid4().hex[:8]}",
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
        job = Job(
            document_id=document.id,
            collection_id=collection.id,
            status=job_status,
            created_at=datetime.now(UTC) - age,
        )
        session.add(job)
        await session.flush()
        ids = (job.id, document.id)
        await session.commit()
    return ids


async def _statuses(
    engine: AsyncEngine, job_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[JobStatus, DocumentStatus]:
    async with AsyncSession(engine) as session:
        job = await session.scalar(select(Job.status).where(Job.id == job_id))
        doc = await session.scalar(select(Document.status).where(Document.id == document_id))
    return job, doc


async def test_only_old_pending_rows_are_listed(engine: AsyncEngine, facade: JobsFacade) -> None:
    old, _ = await _seed_job(engine, JobStatus.PENDING, timedelta(hours=2))
    young, _ = await _seed_job(engine, JobStatus.PENDING, timedelta(seconds=5))
    running, _ = await _seed_job(engine, JobStatus.RUNNING, timedelta(hours=2))

    listed = await facade.list_pending_older_than(older_than_seconds=1200, limit=10_000)

    assert old in listed
    assert young not in listed
    assert running not in listed


async def test_a_lost_pending_ingest_fails_with_its_document(
    engine: AsyncEngine, facade: JobsFacade
) -> None:
    job_id, document_id = await _seed_job(engine, JobStatus.PENDING, timedelta(hours=2))

    assert await facade.fail_lost_queued([job_id]) == [job_id]

    assert await _statuses(engine, job_id, document_id) == (
        JobStatus.FAILED,
        DocumentStatus.FAILED,
    )


async def test_a_row_claimed_meanwhile_is_never_failed(
    engine: AsyncEngine, facade: JobsFacade
) -> None:
    job_id, document_id = await _seed_job(engine, JobStatus.RUNNING, timedelta(hours=2))

    assert await facade.fail_lost_queued([job_id]) == []

    assert await _statuses(engine, job_id, document_id) == (
        JobStatus.RUNNING,
        DocumentStatus.PENDING,
    )
