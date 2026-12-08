# ====== Code Summary ======
# EXECUTES the job's item-failure write against a real Postgres (migration e2f7a4c9b8d1): persisting a
# run's execution tree stores, in the same transaction, the ForEach items its fail-soft terminals
# absorbed (per root stage, by error class name) on ``job.item_failures``; a later clean run clears
# them back to NULL.

# ====== Standard Library Imports ======
import uuid
from collections.abc import AsyncIterator

# ====== Third-Party Library Imports ======
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ItemFailureSummary, NodeExecutionRecord, NodeStatus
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
async def jobs(migrated_db_dsn: str) -> AsyncIterator[JobsFacade]:
    client = PostgresClient(migrated_db_dsn)
    try:
        yield JobsFacade(client)
    finally:
        await client.dispose()


async def _seed_running_job(engine: AsyncEngine) -> uuid.UUID:
    async with AsyncSession(engine) as session:
        collection = Collection(
            name=f"itemfail-{uuid.uuid4().hex[:8]}",
            supported_formats=["pdf"],
            max_file_size_bytes=1,
        )
        session.add(collection)
        await session.flush()
        document = Document(
            collection_id=collection.id,
            source_hash=f"h-{uuid.uuid4().hex}",
            filename="d.pdf",
            format="pdf",
            mime_type="application/pdf",
            file_size=1,
            source_kind=SourceKind.DIGITAL_BORN,
            status=DocumentStatus.PROCESSING,
            pipeline_version="v1",
        )
        session.add(document)
        await session.flush()
        job = Job(document_id=document.id, collection_id=collection.id, status=JobStatus.RUNNING)
        session.add(job)
        await session.flush()
        job_id = job.id
        await session.commit()
    return job_id


def _run(summary: ItemFailureSummary | None) -> NodeExecutionRecord:
    loop = NodeExecutionRecord(
        node_id="meta_chunk_loop",
        kind="foreach",
        status=NodeStatus.SUCCESS,
        duration_ms=1.0,
        item_failures=summary,
    )
    return NodeExecutionRecord(
        node_id="root", kind="group", status=NodeStatus.SUCCESS, duration_ms=2.0, children=[loop]
    )


async def _stored(engine: AsyncEngine, job_id: uuid.UUID) -> dict | None:
    async with AsyncSession(engine) as session:
        return (await session.execute(select(Job.item_failures).where(Job.id == job_id))).scalar()


async def test_the_tree_persist_stores_then_clears_the_item_failures(engine, jobs) -> None:
    job_id = await _seed_running_job(engine)
    summary = ItemFailureSummary.of(
        104, ["LengthFinishReasonError"] * 30 + ["APITimeoutError"] * 35
    )

    await jobs.persist_execution_tree(job_id, _run(summary))
    stored = await _stored(engine, job_id)
    await jobs.persist_execution_tree(job_id, _run(None))
    cleared = await _stored(engine, job_id)

    assert stored == {
        "meta_chunk_loop": {
            "items": 104,
            "failed": 65,
            "by_error_type": {"APITimeoutError": 35, "LengthFinishReasonError": 30},
        }
    }
    assert cleared is None
