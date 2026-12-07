# ====== Code Summary ======
# ingest_document with a SUSPENDED run (the engine let a RunSuspended out): the job is parked WAITING
# with the signal's reason, resume time, scope and stage, never failed, and its resume task is queued
# in a REAL arq queue encoding (fakeredis) deferred to the resume time, under the deterministic id the
# quota resumer uses, replaying the run's force and correlation id. A park refused because a cancel
# was requested honours the cancel; a park refused for a job someone else ended changes nothing; a
# queue that is down or missing is logged and left to the quota resumer, never raised to arq.

# ====== Standard Library Imports ======
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import fakeredis
import pytest
from arq.connections import ArqRedis
from arq.jobs import Job as ArqJob
from test_jobs_core import _fake_database, _wire

# ====== Internal Project Imports ======
from shared_libs.observability import CorrelationContext
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason

# Ahead of the real clock: arq stamps a deferred task's expiry from its defer time on the wall clock
# (fakeredis honours it), so a fixed past date would make the queued task expire on arrival.
_RESUME_AT = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)


def _suspended() -> RunSuspended:
    return RunSuspended(
        QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT, {"profile": "p", "model": "m"}, "enrich"
    )


def _suspending_run(jobs_core, monkeypatch, wait_count: int | None = 1):
    """Wire one run whose engine suspends; ``wait_count`` is what the conditional park returns."""
    database = _fake_database()
    database.job_waits = type("JobWaits", (), {})()
    database.job_waits.mark_waiting = AsyncMock(return_value=wait_count)
    document_id, context = _wire(jobs_core, monkeypatch, database, points=[])
    context.runner.run = AsyncMock(side_effect=_suspended())
    return database, document_id


async def _queue() -> ArqRedis:
    return ArqRedis(connection_pool=fakeredis.FakeAsyncRedis().connection_pool)


async def test_a_suspended_run_parks_the_job_and_defers_its_resume_task(
    jobs_core, monkeypatch
) -> None:
    database, document_id = _suspending_run(jobs_core, monkeypatch, wait_count=2)
    job_id = uuid.uuid4()
    redis = await _queue()
    token = CorrelationContext.set("req-7")
    try:
        await jobs_core.ingest_document({"redis": redis}, str(document_id), str(job_id), True)
    finally:
        CorrelationContext.reset(token)

    # 1. Parked with the signal's fields; never failed, never cancelled.
    call = database.job_waits.mark_waiting.await_args
    assert call.args == (job_id,)
    assert call.kwargs["reason"] == "provider_quota"
    assert call.kwargs["resume_at"] == _RESUME_AT
    assert call.kwargs["scope"] == {"profile": "p", "model": "m"}
    assert call.kwargs["stage"] == "enrich"
    # A first run that kept nothing new: its first stalled quota wait.
    assert call.kwargs["stalled"] == 1
    database.jobs.mark_failed.assert_not_awaited()
    database.ingestion.mark_failed.assert_not_awaited()
    database.jobs.force_terminate.assert_not_awaited()
    database.jobs.mark_done.assert_not_awaited()

    # 2. One resume task, deferred to the resume time, under the net's deterministic id.
    task_id = f"docforge:resume:{job_id}:2"
    queued = await redis.zrange("arq:queue", 0, -1, withscores=True)
    assert queued == [(task_id.encode(), _RESUME_AT.timestamp() * 1000)]
    info = await ArqJob(task_id, redis).info()
    assert info is not None
    assert (info.function, info.args) == ("ingest_document", (str(document_id), str(job_id)))
    assert info.kwargs == {"force": True, "correlation_id": "req-7"}


async def test_a_park_refused_by_a_requested_cancel_cancels_the_job(jobs_core, monkeypatch) -> None:
    database, document_id = _suspending_run(jobs_core, monkeypatch, wait_count=None)
    database.jobs.is_cancel_requested = AsyncMock(return_value=True)
    redis = await _queue()

    await jobs_core.ingest_document({"redis": redis}, str(document_id), str(uuid.uuid4()))

    database.jobs.force_terminate.assert_awaited_once()
    database.jobs.mark_failed.assert_not_awaited()
    assert await redis.zcard("arq:queue") == 0


async def test_a_park_refused_for_a_job_already_ended_changes_nothing(
    jobs_core, monkeypatch
) -> None:
    database, document_id = _suspending_run(jobs_core, monkeypatch, wait_count=None)
    redis = await _queue()

    await jobs_core.ingest_document({"redis": redis}, str(document_id), str(uuid.uuid4()))

    database.jobs.force_terminate.assert_not_awaited()
    database.jobs.mark_failed.assert_not_awaited()
    assert await redis.zcard("arq:queue") == 0


@pytest.mark.parametrize("queue_state", ["down", "missing"])
async def test_a_queue_that_cannot_take_the_resume_task_is_left_to_the_net(
    jobs_core, monkeypatch, queue_state
) -> None:
    database, document_id = _suspending_run(jobs_core, monkeypatch)
    ctx: dict = {}
    if queue_state == "down":
        ctx["redis"] = type("Down", (), {"enqueue_job": AsyncMock(side_effect=ConnectionError())})()

    # Neither raises to arq (it must not retry) nor fails the parked job.
    await jobs_core.ingest_document(ctx, str(document_id), str(uuid.uuid4()))

    database.job_waits.mark_waiting.assert_awaited_once()
    database.jobs.mark_failed.assert_not_awaited()
