# ====== Code Summary ======
# EXECUTES the data path of migration c4d8e2f6a9b1's DOWNGRADE against a real Postgres (the
# round-trip test runs it on an empty schema only): a waiting ingest job and its waiting document are
# failed (``schema_downgraded``, not the quota-expiry code), the three active-job indexes get their
# previous predicates back, and the document can then take a fresh pending job again.
#
# Sync test on purpose: Alembic's env.py calls asyncio.run() itself (see test_alembic_roundtrip.py).
# The rows are seeded through the ORM while the schema is at head (it matches the models), then the
# schema is downgraded through every later revision and this one (d7a2c5e9f1b3's downgrade included),
# and read back with plain SQL (the models no longer match).

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import (
    Collection,
    Document,
    DocumentStatus,
    Job,
    JobStatus,
    SourceKind,
)

# ====== Local Project Imports ======
from .conftest import alembic_config, sqlalchemy_dsn

pytestmark = pytest.mark.db

_PREVIOUS = "a3e7c5d9b2f4"
_INDEXES = (
    "ix_job_status_active",
    "uq_job_active_per_document",
    "uq_job_active_rebuild_per_collection",
)


def _sync_engine(dbname: str) -> Engine:
    """A psycopg2 engine on the throwaway database (asyncpg has no sync driver)."""
    return create_engine(
        sqlalchemy_dsn(dbname).replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    )


def _seed_waiting(engine: Engine) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed one collection, one WAITING document and its WAITING ingest job; return (job, document)."""
    with Session(engine) as session:
        collection = Collection(
            name=f"downgrade-{uuid.uuid4().hex[:8]}",
            supported_formats=["pdf"],
            max_file_size_bytes=10_000_000,
        )
        session.add(collection)
        session.flush()
        document = Document(
            collection_id=collection.id,
            source_hash=f"hash-{uuid.uuid4().hex}",
            filename="doc.pdf",
            format="pdf",
            mime_type="application/pdf",
            file_size=1024,
            source_kind=SourceKind.DIGITAL_BORN,
            status=DocumentStatus.WAITING,
            pipeline_version="v1",
        )
        session.add(document)
        session.flush()
        job = Job(
            document_id=document.id,
            collection_id=collection.id,
            status=JobStatus.WAITING,
            wait_reason="quota_exhausted",
            wait_count=1,
            force=True,
        )
        session.add(job)
        session.flush()
        ids = (job.id, document.id)
        session.commit()
    return ids


def test_the_downgrade_fails_waiting_jobs_and_restores_the_previous_indexes(
    alembic_roundtrip_db: str,
) -> None:
    cfg = alembic_config(alembic_roundtrip_db)
    command.upgrade(cfg, "head")
    engine = _sync_engine(alembic_roundtrip_db)
    try:
        job_id, document_id = _seed_waiting(engine)

        command.downgrade(cfg, _PREVIOUS)

        with engine.begin() as connection:
            # 1. The waiting job and its document are failed, with the downgrade's own code.
            job = connection.execute(
                text("SELECT status, error_type, finished_at FROM job WHERE id = :id"),
                {"id": job_id},
            ).one()
            assert (job.status, job.error_type) == ("failed", "schema_downgraded")
            assert job.finished_at is not None
            document_status = connection.execute(
                text("SELECT status FROM document WHERE id = :id"), {"id": document_id}
            ).scalar_one()
            assert document_status == "failed"
            # 2. The previous predicates, and the wait columns are gone.
            definitions = dict(
                connection.execute(
                    text(
                        "SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE tablename = 'job' AND indexname = ANY(:names)"
                    ),
                    {"names": list(_INDEXES)},
                ).all()
            )
            assert set(definitions) == set(_INDEXES)
            for definition in definitions.values():
                assert "'waiting'" not in definition and "'running'" in definition
            columns = set(
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns WHERE table_name = 'job'"
                    )
                ).scalars()
            )
            assert not {"wait_since", "wait_count", "force", "correlation_id"} & columns
            # 3. The document takes a fresh pending job again (a copy of the failed row).
            copied = sorted(columns - {"id", "status"})
            column_list = ", ".join(copied)
            connection.execute(
                text(
                    f"INSERT INTO job (id, status, {column_list}) "
                    f"SELECT :new_id, 'pending', {column_list} FROM job WHERE id = :id"
                ),
                {"new_id": uuid.uuid4(), "id": job_id},
            )
            pending = connection.execute(
                text("SELECT count(*) FROM job WHERE document_id = :doc AND status = 'pending'"),
                {"doc": document_id},
            ).scalar_one()
            assert pending == 1
    finally:
        engine.dispose()
