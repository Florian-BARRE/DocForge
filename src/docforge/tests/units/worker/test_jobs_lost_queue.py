# ====== Code Summary ======
# The data side of the lost-queued reaper pass. Two surfaces:
#   * JobApi.list_pending_older_than — the PREDICATE: PENDING-only, DB-clock cutoff on created_at,
#     oldest first, bounded by a LIMIT. Proven by compiling the real statement.
#   * JobsFacade.fail_lost_queued — the ORCHESTRATION: each job goes through the shared terminate,
#     restricted to a still-PENDING row (a job a worker claimed meanwhile is never failed), FAILED with
#     the lost_from_queue code and a fixed message; an ingest's document is FAILED (re-ingestable).
# Postgres is fully mocked; the real-Postgres proof is tests/db/test_lost_queued_execution.py.

# ====== Standard Library Imports ======
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
from sqlalchemy.dialects import postgresql

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import JobsFacade
from shared_libs.services.db.postgresql import apis as facade_module
from shared_libs.services.db.postgresql.apis import JobApi
from shared_libs.services.db.postgresql.tables import DocumentStatus, JobKind, JobStatus


def _postgres_yielding(session: MagicMock) -> MagicMock:
    """A postgres mock whose session() is an async context manager yielding ``session``."""

    @asynccontextmanager
    async def _session():
        yield session

    postgres = MagicMock()
    postgres.session = _session
    return postgres


async def test_list_pending_older_than_is_pending_only_bounded_and_on_the_db_clock() -> None:
    captured: dict[str, object] = {}

    class _CapturingSession:
        async def execute(self, statement):
            captured["statement"] = statement
            result = MagicMock()
            result.scalars.return_value.all.return_value = []
            return result

    await JobApi.list_pending_older_than(_CapturingSession(), older_than_seconds=1200, limit=500)

    sql = str(
        captured["statement"].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "job.status = 'pending'" in sql
    assert "job.created_at < now() -" in sql
    assert "ORDER BY job.created_at ASC" in sql
    assert "LIMIT 500" in sql


async def test_fail_lost_queued_fails_only_still_pending_rows(monkeypatch) -> None:
    won, claimed = uuid.uuid4(), uuid.uuid4()
    document_id = uuid.uuid4()

    async def _mark_terminal(session, job_id, **kwargs):
        # The claimed row is RUNNING by now: the PENDING-only transition matches nothing.
        if job_id == claimed:
            return None
        return SimpleNamespace(id=job_id, document_id=document_id, kind=JobKind.INGEST)

    mark_terminal = AsyncMock(side_effect=_mark_terminal)
    set_status = AsyncMock()
    monkeypatch.setattr(facade_module.JobApi, "mark_terminal", mark_terminal)
    monkeypatch.setattr(
        facade_module.JobApi,
        "get_latest_for_document",
        AsyncMock(return_value=SimpleNamespace(id=won)),
    )
    monkeypatch.setattr(facade_module.DocumentApi, "set_status", set_status)

    facade = JobsFacade(_postgres_yielding(MagicMock()))
    failed = await facade.fail_lost_queued([won, claimed])

    assert failed == [won]
    for call in mark_terminal.await_args_list:
        assert call.kwargs["status"] == JobStatus.FAILED
        assert call.kwargs["from_statuses"] == (JobStatus.PENDING,)
        assert call.kwargs["error_type"] == "lost_from_queue"
        # A fixed message: no internal name, URL or exception text.
        assert call.kwargs["reason"].startswith("lost from the queue")
    # The won ingest job releases its document as FAILED (re-ingestable); the claimed one is untouched.
    set_status.assert_awaited_once()
    assert set_status.await_args.args[1:] == (document_id, DocumentStatus.FAILED)


async def test_list_pending_older_than_delegates_with_its_bounds(monkeypatch) -> None:
    ids = [uuid.uuid4()]
    listed = AsyncMock(return_value=ids)
    monkeypatch.setattr(facade_module.JobApi, "list_pending_older_than", listed)

    facade = JobsFacade(_postgres_yielding(MagicMock()))

    assert await facade.list_pending_older_than(1200, 500) == ids
    assert listed.await_args.args[1:] == (1200, 500)
