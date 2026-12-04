# ====== Code Summary ======
# ingest_document with a SUSPENDED run, the progress guard and the edges of the park:
#   * the job's resume memo keeps what the run paid for, and a quota wait that kept something new
#     resets the stall count; one that kept nothing adds one; a busy-provider or schedule-window wait
#     leaves it as it is;
#   * at the worker's limit the job fails ``provider_quota_no_progress`` (a public category, document
#     re-ingestable) instead of parking, and nothing is queued;
#   * a hard cancel while the memo is written fails the run like any hard cancel; one during the park
#     lets the park commit, then propagates (the quota resumer resumes the WAITING job);
#   * a REPLAY job that suspends is parked too, its memo rides the replay run, and its resume reads
#     the row's ``replay_from`` again, so it stays a replay.

# ====== Standard Library Imports ======
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest
from test_ingest_suspension import _queue, _suspended, _suspending_run
from test_run_memo import MemoryArtifactCache, Text, TextIn, TextOut

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.services.db.postgresql.tables import JobStatus

_RESUME_AT = _suspended().resume_at


def _existing(wait_count: int = 0, wait_stalled: int = 0, replay_from: str | None = None):
    """The job row read at dequeue."""
    status = JobStatus.WAITING if wait_count else JobStatus.PENDING
    return SimpleNamespace(
        status=status, wait_count=wait_count, wait_stalled=wait_stalled, replay_from=replay_from
    )


def _paying_then_suspending(context, reason=QuotaWaitReason.PROVIDER_QUOTA, paid: int = 1):
    """The runner: the engine pays ``paid`` MEMOIZE calls through the run's hook, then suspends."""

    async def run(*args, **kwargs):
        hook = kwargs["cache_hook"]
        for index in range(paid):
            item = TextIn(text=Text(value=f"item-{index}"))
            await hook.remember("describe", item, TextOut(text=Text(value="described")))
        raise RunSuspended(reason, _RESUME_AT)

    context.runner.run = run


def _wire(jobs_core, monkeypatch, existing, **run):
    database, document_id = _suspending_run(jobs_core, monkeypatch)
    database.jobs.get = AsyncMock(return_value=existing)
    database.artifact_cache = MemoryArtifactCache()
    _paying_then_suspending(jobs_core.CONTEXT, **run)
    return database, document_id


async def test_a_wait_that_kept_new_outputs_resets_the_stall_count(jobs_core, monkeypatch) -> None:
    database, document_id = _wire(jobs_core, monkeypatch, _existing(wait_count=2, wait_stalled=3))

    await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    assert database.job_waits.mark_waiting.await_args.kwargs["stalled"] == 0
    # The memo of this wait (the job's third) is stored: the resume will be served it.
    assert len(database.artifact_cache.rows) == 1


async def test_a_wait_that_kept_nothing_new_adds_one(jobs_core, monkeypatch) -> None:
    database, document_id = _wire(
        jobs_core, monkeypatch, _existing(wait_count=2, wait_stalled=3), paid=0
    )

    await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    assert database.job_waits.mark_waiting.await_args.kwargs["stalled"] == 4


async def test_the_limit_fails_the_job_with_a_public_category(jobs_core, monkeypatch) -> None:
    """The fifth quota wait in a row without progress fails the job instead of parking it."""
    database, document_id = _wire(
        jobs_core, monkeypatch, _existing(wait_count=4, wait_stalled=4), paid=0
    )
    redis = await _queue()

    await jobs_core.ingest_document({"redis": redis}, str(document_id), str(uuid.uuid4()))

    database.job_waits.mark_waiting.assert_not_awaited()
    failed = database.jobs.mark_failed.await_args.kwargs
    assert failed["error_type"] == "provider_quota_no_progress"
    assert "http" not in failed["error"]
    database.ingestion.mark_failed.assert_awaited_once_with(document_id)
    assert await redis.zcard("arq:queue") == 0
    # The job ended: its resume memo is dropped (the earlier waits' artefacts included).
    assert len(database.artifact_cache.forgotten) == 5


async def test_a_failed_run_drops_the_memo_of_the_job(jobs_core, monkeypatch) -> None:
    database, document_id = _wire(jobs_core, monkeypatch, _existing(wait_count=1))

    async def fail(*args, **kwargs):
        raise ValueError("boom")

    jobs_core.CONTEXT.runner.run = fail

    with pytest.raises(ValueError):
        await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    assert len(database.artifact_cache.forgotten) == 2


@pytest.mark.parametrize("reason", [QuotaWaitReason.PROVIDER_BUSY, QuotaWaitReason.SCHEDULE_WINDOW])
async def test_a_wait_not_about_the_quota_never_counts(jobs_core, monkeypatch, reason) -> None:
    database, document_id = _wire(
        jobs_core, monkeypatch, _existing(wait_count=4, wait_stalled=4), reason=reason, paid=0
    )

    await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    assert database.job_waits.mark_waiting.await_args.kwargs["stalled"] == 4
    database.jobs.mark_failed.assert_not_awaited()


async def test_a_hard_cancel_while_the_memo_is_written_fails_the_run(
    jobs_core, monkeypatch
) -> None:
    database, document_id = _wire(jobs_core, monkeypatch, _existing())

    async def cancelled_store(row, data) -> None:
        raise asyncio.CancelledError

    database.artifact_cache.store = cancelled_store

    with pytest.raises(asyncio.CancelledError):
        await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    database.job_waits.mark_waiting.assert_not_awaited()
    assert database.jobs.mark_failed.await_args.kwargs["error_type"] == "CancelledError"


async def test_a_hard_cancel_during_the_park_lets_it_commit(jobs_core, monkeypatch) -> None:
    """The park is driven to completion, then the cancel propagates: the job is left WAITING."""
    database, document_id = _wire(jobs_core, monkeypatch, _existing())
    entered, release, committed = asyncio.Event(), asyncio.Event(), []

    async def slow_park(job_id, **kwargs) -> int:
        entered.set()
        await release.wait()
        committed.append(job_id)
        return 1

    database.job_waits.mark_waiting = slow_park
    redis = await _queue()
    job_id = uuid.uuid4()
    task = asyncio.ensure_future(
        jobs_core.ingest_document({"redis": redis}, str(document_id), str(job_id))
    )
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert committed == [job_id]
    database.jobs.mark_failed.assert_not_awaited()
    # The resume task was never queued: the quota resumer queues a due wait whose task is missing.
    assert await redis.zcard("arq:queue") == 0


async def test_a_suspended_replay_is_parked_and_resumes_as_a_replay(jobs_core, monkeypatch) -> None:
    database, document_id = _wire(jobs_core, monkeypatch, _existing(replay_from="chunk"))
    database.replay_source = SimpleNamespace(load_ir=AsyncMock())
    replay = AsyncMock(side_effect=_suspended())
    monkeypatch.setattr(jobs_core.ReplayRun, "execute", replay)
    job_id = uuid.uuid4()

    # 1. The replay run suspends: the job is parked, the document is not failed.
    await jobs_core.ingest_document({}, str(document_id), str(job_id))
    database.job_waits.mark_waiting.assert_awaited_once()
    database.ingestion.mark_failed.assert_not_awaited()
    first = replay.await_args.args[0]
    assert first.stage == "chunk" and first.cache_hook is not None

    # 2. Its resume reads the row again: still a replay of the same stage.
    database.jobs.get = AsyncMock(return_value=_existing(wait_count=1, replay_from="chunk"))
    replay.side_effect = None
    await jobs_core.ingest_document({}, str(document_id), str(job_id))

    assert replay.await_count == 2
    assert replay.await_args.args[0].stage == "chunk"
