# ====== Code Summary ======
# JobApi.mark_running — the claim of a queued job, as a conditional update.
#
# The claim is ``UPDATE job SET status = 'running', ... WHERE id = :id AND status = 'pending'
# RETURNING job.id``: only a PENDING row is claimed, so a job a cancel (or the reaper) already made
# terminal is never re-opened, and a RUNNING row is never claimed twice. The same statement wipes the
# residue a previous attempt may have left on the row (error, finish state, failure breadcrumb, fan-out
# counter, backstop cancel flag), so a running job never shows a stale error or failed-node trace.
#
# These tests lock the statement and the returned verdict without a database. That the WHERE actually
# loses against a committed cancel is proven against a real Postgres, two sessions racing, in
# tests/db/test_job_claim_race_execution.py.

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from shared_libs.services.db.postgresql.apis import JobApi


class _ClaimSession:
    """Records the executed statement and answers the RETURNING row (a job id, or None)."""

    def __init__(self, returned_id: uuid.UUID | None) -> None:
        self._returned_id = returned_id
        self.statements: list[object] = []

    async def execute(self, statement: object) -> SimpleNamespace:
        self.statements.append(statement)
        return SimpleNamespace(scalar_one_or_none=lambda: self._returned_id)


def _compiled(statement: object) -> str:
    """The statement compiled to literal Postgres SQL (lowercased) for substring assertions."""
    return str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    ).lower()


async def _claim(returned_id: uuid.UUID | None) -> tuple[bool, str]:
    """Run one claim on a recording session; return its verdict and its single compiled statement."""
    session = _ClaimSession(returned_id)
    claimed = await JobApi.mark_running(
        session, uuid.uuid4(), worker_id="new-worker", attempt=2, started_at=datetime.now(UTC)
    )
    assert len(session.statements) == 1
    return claimed, _compiled(session.statements[0])


async def test_mark_running_is_a_conditional_update_on_unclaimed_rows_only() -> None:
    _claimed, sql = await _claim(uuid.uuid4())

    # One guarded UPDATE, never a load-then-mutate: only a row no worker holds (queued, or parked
    # waiting for a provider quota with no cancel requested) can be claimed, so a terminal
    # (cancelled, reaped, done), already-running or cancel-flagged waiting row is left as it is.
    assert sql.startswith("update job set")
    assert (
        "(job.status = 'pending' or job.status = 'waiting' and job.cancel_requested is false)"
    ) in sql
    assert "'running'" in sql.split(" where ")[0]
    assert sql.endswith("returning job.id")


async def test_mark_running_wipes_the_previous_attempt_residue() -> None:
    _claimed, sql = await _claim(uuid.uuid4())
    set_clause = sql.split(" where ")[0]

    assert "worker_id='new-worker'" in set_clause and "attempt=2" in set_clause
    assert "progress=0" in set_clause and "cancel_requested=false" in set_clause
    for column in (
        "error",
        "finished_at",
        "current_stage",
        "failed_node_id",
        "failed_node_kind",
        "failed_item_index",
        "error_type",
        "items_done",
        "items_total",
        "wait_reason",
        "wait_resume_at",
        "wait_scope",
        "wait_stage",
    ):
        assert f" {column}=null" in set_clause, column


async def test_mark_running_keeps_the_wait_history_for_the_wait_ceiling() -> None:
    _claimed, sql = await _claim(uuid.uuid4())
    set_clause = sql.split(" where ")[0]

    # The ceiling of a job that waits again counts from its FIRST wait: a claim never resets it.
    assert "wait_since" not in set_clause
    assert "wait_count" not in set_clause


async def test_mark_running_reports_a_claim_that_took() -> None:
    claimed, _sql = await _claim(uuid.uuid4())

    assert claimed is True


async def test_mark_running_reports_a_refused_claim() -> None:
    # No row came back: the job was no longer pending (or is unknown). The worker must not run it.
    claimed, _sql = await _claim(None)

    assert claimed is False


async def test_mark_running_records_the_task_arguments_a_resume_replays() -> None:
    session = _ClaimSession(uuid.uuid4())
    await JobApi.mark_running(
        session,
        uuid.uuid4(),
        worker_id="w",
        attempt=1,
        started_at=datetime.now(UTC),
        force=True,
        correlation_id="req-7",
    )
    set_clause = _compiled(session.statements[0]).split(" where ")[0]

    assert "force=true" in set_clause
    assert "correlation_id='req-7'" in set_clause
