# ====== Code Summary ======
# The WAITING job state, pinned without a database:
#   * the status sets: ``JobStatus.active()`` (live, holds the lock), ``unclaimed()`` (live, no worker
#     holds it) and ``terminal()`` partition the enum, and ``DocumentStatus.in_flight()`` follows;
#   * a structure guard: the three partial indexes of the ``job`` table (model and migration
#     c4d8e2f6a9b1) list exactly the ``active()`` values, so a live state added to the enum without a
#     migration fails here instead of letting a second active job slip past the lock;
#   * the SQL of the WAITING transitions (mark_waiting parks only a running ingest job and mirrors
#     the document only on a winning transition; the due and expired reads are bounded);
#   * the cancel decision terminates a waiting job at once, and its failure category is public.

# ====== Standard Library Imports ======
import importlib.util
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

# ====== Third-Party Library Imports ======
import pytest
from sqlalchemy.dialects import postgresql

# ====== Internal Project Imports ======
from backend.libs.error_redaction import FailureCategory, FailureCategoryClassifier
from backend.routers.jobs.helpers import CancelAction, JobCancellationHelpers
from shared_libs.services.db.postgresql.apis.job_api import JobApi
from shared_libs.services.db.postgresql.tables import DocumentStatus, Job, JobStatus

_MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "shared"
    / "migrations"
    / "versions"
    / "c4d8e2f6a9b1_add_job_waiting_state.py"
)
_ACTIVE_INDEXES = ("ix_job_status_active", "uq_job_active_per_document")
_REBUILD_INDEX = "uq_job_active_rebuild_per_collection"


def _listed_statuses(predicate: str) -> set[str]:
    """The quoted values of the ``status IN (...)`` part of an index predicate."""
    match = re.search(r"status IN \(([^)]*)\)", predicate)
    assert match is not None, predicate
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


def _compiled(statement: object) -> str:
    return str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


def test_the_job_status_sets_partition_the_enum() -> None:
    assert JobStatus.active() | JobStatus.terminal() == set(JobStatus)
    assert not JobStatus.active() & JobStatus.terminal()
    assert JobStatus.unclaimed() == JobStatus.active() - {JobStatus.RUNNING}
    assert JobStatus.WAITING in JobStatus.unclaimed()


def test_a_waiting_document_is_in_flight() -> None:
    assert DocumentStatus.in_flight() == {
        DocumentStatus.PENDING,
        DocumentStatus.PROCESSING,
        DocumentStatus.WAITING,
    }


@pytest.mark.parametrize("name", (*_ACTIVE_INDEXES, _REBUILD_INDEX))
def test_the_model_partial_indexes_list_exactly_the_active_states(name: str) -> None:
    index = next(index for index in Job.__table__.indexes if index.name == name)
    predicate = str(index.dialect_options["postgresql"]["where"])

    assert _listed_statuses(predicate) == {status.value for status in JobStatus.active()}


def test_the_migration_recreates_the_indexes_with_the_active_states() -> None:
    spec = importlib.util.spec_from_file_location("waiting_migration", _MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert _listed_statuses(migration._NEW_ACTIVE) == {s.value for s in JobStatus.active()}
    assert _listed_statuses(migration._OLD_ACTIVE) == {"pending", "running"}
    assert migration.down_revision == "a3e7c5d9b2f4"


class _RecordingSession:
    """Records each statement; ``first`` answers the RETURNING row of the first one."""

    def __init__(self, first: object) -> None:
        self.statements: list[object] = []
        self._first = first

    async def execute(self, statement: object) -> MagicMock:
        self.statements.append(statement)
        result = MagicMock()
        result.first.return_value = self._first if len(self.statements) == 1 else None
        return result


async def _park(first: object) -> tuple[int | None, list[str]]:
    session = _RecordingSession(first)
    now = datetime.now(UTC)
    wait = await JobApi.mark_waiting(
        session, uuid.uuid4(), reason="quota_exhausted", resume_at=now, now=now, stage="enrich"
    )
    return wait, [_compiled(statement) for statement in session.statements]


async def test_mark_waiting_parks_only_a_running_ingest_job() -> None:
    wait, statements = await _park(SimpleNamespace(document_id=uuid.uuid4(), wait_count=2))

    assert wait == 2
    park, stage, document = statements
    assert "job.status = 'running'" in park and "job.kind = 'ingest'" in park
    # A job whose cooperative cancel was requested is never parked: the worker honours the cancel.
    assert "job.cancel_requested IS false" in park
    assert "status='waiting'" in park and "worker_id=NULL" in park
    # The first wait sets wait_since; a later wait keeps it (the ceiling counts from the first).
    assert "wait_since=coalesce(job.wait_since" in park
    assert "wait_count=(job.wait_count + 1)" in park
    assert "job_stage_event.finished_at IS NULL" in stage and "status='waiting'" in stage
    assert "document.status = 'processing'" in document and "status='waiting'" in document


async def test_mark_waiting_touches_nothing_else_when_the_job_is_no_longer_running() -> None:
    wait, statements = await _park(None)

    assert wait is None
    assert len(statements) == 1


async def test_the_due_and_expired_reads_are_bounded_waiting_only() -> None:
    session = _RecordingSession(None)
    when = datetime.now(UTC)
    await JobApi.list_due_waiting(session, when, 200)
    await JobApi.list_wait_expired(session, when, 200)

    due, expired = (_compiled(statement) for statement in session.statements)
    assert "job.status = 'waiting'" in due and "job.wait_resume_at <=" in due
    assert "job.cancel_requested IS false" in due and "job.force" in due
    assert "LIMIT 200" in due
    assert "job.status = 'waiting'" in expired and "job.wait_since <" in expired
    assert "LIMIT 200" in expired


def test_a_waiting_job_is_cancelled_at_once() -> None:
    assert JobCancellationHelpers.decide(JobStatus.WAITING, force=False) == CancelAction.TERMINATE


def test_an_expired_wait_has_its_own_public_category() -> None:
    category = FailureCategoryClassifier.from_error_type("provider_quota_wait_expired", "failed")

    assert category == FailureCategory.PROVIDER_QUOTA_WAIT_EXPIRED
    assert "provider" in category.label.lower() and "http" not in category.label


def test_a_wait_without_progress_has_its_own_public_category() -> None:
    category = FailureCategoryClassifier.from_error_type("provider_quota_no_progress", "failed")

    assert category == FailureCategory.PROVIDER_QUOTA_NO_PROGRESS
    assert "provider" in category.label.lower() and "http" not in category.label
