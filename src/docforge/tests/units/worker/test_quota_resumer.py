# ====== Code Summary ======
# QuotaResumer — the safety net of the WAITING state, run by the reaper's cron. Proven against a fake
# data façade and a REAL arq queue encoding (fakeredis): the waits past the 14-day ceiling are expired
# every tick (even with no queue to read), a due wait whose resume task the queue lost is queued again
# under its deterministic id with the task arguments its claim recorded (force, correlation id), a
# wait the queue still carries is left to its own task, a wait whose cancel was requested is
# cancelled, and an unreadable or oversized queue skips the resume step without failing the pass.
# The reaper cron runs it as its fourth pass and reports the expired and cancelled jobs.

# ====== Standard Library Imports ======
import sys
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
import fakeredis
import pytest
from arq.connections import ArqRedis
from arq.jobs import Job as ArqJob
from jobs_settings_fake import reaper_settings

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.apis.job_api import WaitingJob

_NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
def resumer_module(worker_jobs_modules):
    """The jobs.quota_resumer module (imported with the worker's jobs package under a fake backend)."""
    _ = worker_jobs_modules
    return sys.modules["jobs.quota_resumer"]


def _database(
    due: list[WaitingJob],
    expired: list[uuid.UUID] | None = None,
    cancelled: list[uuid.UUID] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        job_waits=SimpleNamespace(
            expire=AsyncMock(return_value=expired or []),
            cancel_requested=AsyncMock(return_value=cancelled or []),
            list_due=AsyncMock(return_value=due),
        )
    )


async def _queue() -> ArqRedis:
    return ArqRedis(connection_pool=fakeredis.FakeAsyncRedis().connection_pool)


def _waiting(
    wait_count: int = 1, force: bool = False, correlation_id: str | None = None
) -> WaitingJob:
    return WaitingJob(
        job_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        wait_count=wait_count,
        force=force,
        correlation_id=correlation_id,
    )


async def test_the_ceiling_is_fourteen_days_and_expiry_runs_without_a_queue(resumer_module) -> None:
    gone = uuid.uuid4()
    database = _database(due=[_waiting()], expired=[gone])

    outcome = await resumer_module.QuotaResumer(database, None, 50_000).run(_NOW)

    database.job_waits.expire.assert_awaited_once_with(_NOW - timedelta(days=14), 200)
    assert outcome.expired == [gone] and outcome.resumed == []


async def test_a_due_wait_is_listed_after_its_grace(resumer_module) -> None:
    database = _database(due=[])

    await resumer_module.QuotaResumer(database, await _queue(), 50_000).run(_NOW)

    # The job's own deferred task gets two minutes to fire before the net steps in.
    database.job_waits.list_due.assert_awaited_once_with(_NOW - timedelta(minutes=2), 200)


async def test_a_lost_resume_task_is_queued_again_under_its_deterministic_id(
    resumer_module,
) -> None:
    job = _waiting(wait_count=3)
    redis = await _queue()

    outcome = await resumer_module.QuotaResumer(_database(due=[job]), redis, 50_000).run(_NOW)

    assert outcome.resumed == [job.job_id]
    task_id = f"docforge:resume:{job.job_id}:3"
    assert resumer_module.QuotaResumer.resume_task_id(job.job_id, 3) == task_id
    queued = await redis.zrange("arq:queue", 0, -1)
    assert queued == [task_id.encode()]
    # The task is the ordinary ingest task with the row ids: the worker's claim takes WAITING back.
    info = await ArqJob(task_id, redis).info()
    assert info is not None
    assert (info.function, info.args) == (
        "ingest_document",
        (str(job.document_id), str(job.job_id)),
    )
    assert info.kwargs == {"force": False}


async def test_a_forced_run_is_resumed_forced_with_its_correlation_id(resumer_module) -> None:
    job = _waiting(force=True, correlation_id="req-42")
    redis = await _queue()

    await resumer_module.QuotaResumer(_database(due=[job]), redis, 50_000).run(_NOW)

    info = await ArqJob(resumer_module.QuotaResumer.resume_task_id(job.job_id, 1), redis).info()
    assert info is not None
    # The worker's with_correlation wrapper pops correlation_id; force reaches ingest_document.
    assert info.kwargs == {"force": True, "correlation_id": "req-42"}


async def test_a_wait_whose_cancel_was_requested_is_cancelled_every_tick(resumer_module) -> None:
    stopped = uuid.uuid4()
    database = _database(due=[], cancelled=[stopped])

    outcome = await resumer_module.QuotaResumer(database, None, 50_000).run(_NOW)

    database.job_waits.cancel_requested.assert_awaited_once_with(200)
    assert outcome.cancelled == [stopped]


async def test_a_wait_the_queue_still_carries_is_left_to_its_own_task(resumer_module) -> None:
    job = _waiting()
    redis = await _queue()
    task_id = resumer_module.QuotaResumer.resume_task_id(job.job_id, 1)
    await redis.enqueue_job(
        "ingest_document", str(job.document_id), str(job.job_id), _job_id=task_id
    )

    outcome = await resumer_module.QuotaResumer(_database(due=[job]), redis, 50_000).run(_NOW)

    assert outcome.resumed == []
    assert await redis.zcard("arq:queue") == 1


async def test_an_unreadable_queue_skips_the_resume_but_keeps_the_expiry(resumer_module) -> None:
    gone = uuid.uuid4()
    down = MagicMock(zcard=AsyncMock(side_effect=ConnectionError("redis down")))
    down.enqueue_job = AsyncMock()

    outcome = await resumer_module.QuotaResumer(
        _database(due=[_waiting()], expired=[gone]), down, 50_000
    ).run(_NOW)

    assert outcome.expired == [gone] and outcome.resumed == []
    down.enqueue_job.assert_not_awaited()


async def test_an_oversized_queue_is_not_read(resumer_module) -> None:
    redis = await _queue()
    await redis.enqueue_job("ingest_document", "doc", "other-job")

    outcome = await resumer_module.QuotaResumer(_database(due=[_waiting()]), redis, 0).run(_NOW)

    assert outcome.resumed == []
    assert await redis.zcard("arq:queue") == 1


async def test_a_failed_enqueue_is_logged_and_the_next_job_still_resumed(resumer_module) -> None:
    first, second = _waiting(), _waiting()
    redis = await _queue()
    real_enqueue = redis.enqueue_job
    calls = {"n": 0}

    async def _flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("write refused")
        return await real_enqueue(*args, **kwargs)

    redis.enqueue_job = _flaky

    outcome = await resumer_module.QuotaResumer(_database(due=[first, second]), redis, 50_000).run(
        _NOW
    )

    assert outcome.resumed == [second.job_id]


async def test_the_reaper_cron_runs_the_resumer_and_reports_the_expired_jobs(
    worker_jobs_modules, monkeypatch
) -> None:
    _ = worker_jobs_modules
    reaper = sys.modules["jobs.reaper"]
    expired, cancelled = uuid.uuid4(), uuid.uuid4()
    context = SimpleNamespace(
        jobs_settings=SimpleNamespace(reaper=reaper_settings(enabled=True)),
        database=SimpleNamespace(
            jobs=SimpleNamespace(
                reap_stale=AsyncMock(return_value=[]),
                reap_over_job_timeout=AsyncMock(return_value=[]),
                prune_stale_heartbeats=AsyncMock(return_value=[]),
                list_pending_older_than=AsyncMock(return_value=[]),
                fail_lost_queued=AsyncMock(return_value=[]),
            ),
            job_waits=SimpleNamespace(
                expire=AsyncMock(return_value=[expired]),
                cancel_requested=AsyncMock(return_value=[cancelled]),
                list_due=AsyncMock(return_value=[]),
            ),
        ),
        logger=MagicMock(),
    )
    monkeypatch.setattr(reaper, "CONTEXT", context)

    reaped = await reaper.reap_stuck_jobs({"redis": await _queue()})
    assert reaped == [str(expired), str(cancelled)]
    context.database.job_waits.expire.assert_awaited_once()
