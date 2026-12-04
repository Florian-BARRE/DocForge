# ====== Code Summary ======
# reap_stuck_jobs — the reaper CRON coroutine: it honours WORKER_REAP_ENABLED, forwards the thresholds
# to the dead-worker and over-job-timeout passes, prunes stale heartbeats, and runs the LOST-QUEUED
# pass: old PENDING rows the arq queue no longer carries (Redis restarted, or an expired message) are
# failed, a row the queue still carries is left alone, the queue is not read when no row is old
# enough, and a queue that cannot be read skips only that pass. Every façade is mocked; the queue is a
# fakeredis queue holding real arq job payloads.

# ====== Standard Library Imports ======
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
import fakeredis
from arq.connections import ArqRedis
from arq.constants import default_queue_name, job_key_prefix
from arq.jobs import serialize_job
from jobs_settings_fake import reaper_settings


async def _queue_redis(payloads: dict[str, bytes | None]) -> ArqRedis:
    """An arq Redis over fakeredis whose queue holds ``payloads`` (None: the definition expired)."""
    redis = ArqRedis(connection_pool=fakeredis.FakeAsyncRedis().connection_pool)
    for member, payload in payloads.items():
        await redis.zadd(default_queue_name, {member: 0})
        if payload is not None:
            await redis.set(job_key_prefix + member, payload)
    return redis


def _queued(function: str, *args: str) -> bytes:
    """A real arq job payload, as the API enqueues it."""
    return serialize_job(function, args, {}, 1, 0)


# --------------------------------------------------------------------------- #
# reap_stuck_jobs — the cron coroutine
# --------------------------------------------------------------------------- #


def _reaper_module(worker_jobs_modules):
    """The jobs.reaper module (imported as a side effect of the worker_jobs_modules fixture)."""
    _ = worker_jobs_modules  # forces the one-time fake-backend import of the jobs package
    return sys.modules["jobs.reaper"]


def _fake_context(
    *,
    enabled: bool,
    reap_stale: AsyncMock,
    reap_over_job_timeout: AsyncMock | None = None,
    prune: AsyncMock | None = None,
    pending: list[uuid.UUID] | None = None,
    fail_lost: AsyncMock | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        jobs_settings=SimpleNamespace(reaper=reaper_settings(enabled=enabled)),
        database=SimpleNamespace(
            jobs=SimpleNamespace(
                reap_stale=reap_stale,
                reap_over_job_timeout=reap_over_job_timeout or AsyncMock(return_value=[]),
                prune_stale_heartbeats=prune or AsyncMock(return_value=[]),
                list_pending_older_than=AsyncMock(return_value=pending or []),
                fail_lost_queued=fail_lost or AsyncMock(side_effect=lambda ids: list(ids)),
            ),
            job_waits=SimpleNamespace(
                expire=AsyncMock(return_value=[]),
                cancel_requested=AsyncMock(return_value=[]),
                list_due=AsyncMock(return_value=[]),
            ),
        ),
        logger=MagicMock(),
    )


async def test_reap_stuck_jobs_reaps_and_returns_ids_when_enabled(
    worker_jobs_modules, monkeypatch
) -> None:
    reaper = _reaper_module(worker_jobs_modules)
    killed_ids = [uuid.uuid4(), uuid.uuid4()]
    over_job_timeout_ids = [uuid.uuid4()]
    reap_stale = AsyncMock(return_value=killed_ids)
    reap_over_job_timeout = AsyncMock(return_value=over_job_timeout_ids)
    prune = AsyncMock(return_value=["worker-dead-1"])
    monkeypatch.setattr(
        reaper,
        "CONTEXT",
        _fake_context(
            enabled=True,
            reap_stale=reap_stale,
            reap_over_job_timeout=reap_over_job_timeout,
            prune=prune,
        ),
    )

    result = await reaper.reap_stuck_jobs({})

    # Dead-worker path: BOTH cutoffs — the silence threshold AND the heartbeat-veto cutoff (a fresh
    # heartbeat vetoes the reap), so it is called with (WORKER_REAP_STALE_SECONDS, WORKER_PRUNE_STALE_SECONDS).
    reap_stale.assert_awaited_once_with(1200, 180)
    # Job-level watchdog path: the default job timeout, the over-job timeout grace, and the SAME heartbeat cutoff
    # reap_stale uses (WORKER_PRUNE_STALE_SECONDS) so the fresh/stale boundary is shared — the two paths
    # stay disjoint (a job is a dead-worker orphan OR a live-worker wedge, never both).
    reap_over_job_timeout.assert_awaited_once_with(
        1800.0, 300.0, 180, rebuild_job_timeout_seconds=7200.0
    )
    # The reaper cron ALSO prunes crashed workers' stale heartbeats (moved off GET /workers/live).
    prune.assert_awaited_once_with(180)
    # The returned ids are the UNION of both reap paths (killed-worker first, over-job timeout appended).
    assert result == [str(job_id) for job_id in killed_ids + over_job_timeout_ids]


async def test_reap_stuck_jobs_is_a_noop_when_disabled(worker_jobs_modules, monkeypatch) -> None:
    reaper = _reaper_module(worker_jobs_modules)
    reap_stale = AsyncMock(return_value=[uuid.uuid4()])
    reap_over_job_timeout = AsyncMock(return_value=[uuid.uuid4()])
    prune = AsyncMock(return_value=[uuid.uuid4()])
    monkeypatch.setattr(
        reaper,
        "CONTEXT",
        _fake_context(
            enabled=False,
            reap_stale=reap_stale,
            reap_over_job_timeout=reap_over_job_timeout,
            prune=prune,
        ),
    )

    result = await reaper.reap_stuck_jobs({})

    assert result == []
    reap_stale.assert_not_awaited()
    # Neither reap condition nor the prune runs when disabled (the cron isn't registered; a direct
    # call is a full no-op).
    reap_over_job_timeout.assert_not_awaited()
    prune.assert_not_awaited()


async def test_lost_queued_job_is_failed_and_a_carried_one_kept(
    worker_jobs_modules, monkeypatch
) -> None:
    reaper = _reaper_module(worker_jobs_modules)
    lost, carried, rebuild = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fail_lost = AsyncMock(side_effect=lambda ids: list(ids))
    context = _fake_context(
        enabled=True,
        reap_stale=AsyncMock(return_value=[]),
        pending=[lost, carried, rebuild],
        fail_lost=fail_lost,
    )
    monkeypatch.setattr(reaper, "CONTEXT", context)
    redis = await _queue_redis(
        {
            "m1": _queued("ingest_document", "doc-1", str(carried)),
            "m2": _queued("rebuild_collection_index", "coll-1", str(rebuild)),
            # An expired message: the member is still queued, its definition is gone.
            "m3": None,
        }
    )

    result = await reaper.reap_stuck_jobs({"redis": redis})

    # Only the row no queued message carries is failed; both carried rows (ingest + rebuild) stay.
    context.database.jobs.list_pending_older_than.assert_awaited_once_with(1200, 500)
    fail_lost.assert_awaited_once_with([lost])
    assert result == [str(lost)]


async def test_lost_queued_pass_skips_the_queue_without_old_pending_rows(
    worker_jobs_modules, monkeypatch
) -> None:
    reaper = _reaper_module(worker_jobs_modules)
    context = _fake_context(enabled=True, reap_stale=AsyncMock(return_value=[]))
    monkeypatch.setattr(reaper, "CONTEXT", context)
    redis = MagicMock()

    assert await reaper.reap_stuck_jobs({"redis": redis}) == []
    # No candidate: Redis is never read and nothing is failed.
    redis.zcard.assert_not_called()
    context.database.jobs.fail_lost_queued.assert_not_awaited()


async def test_lost_queued_pass_skips_an_unreadable_or_oversized_queue(
    worker_jobs_modules, monkeypatch
) -> None:
    reaper = _reaper_module(worker_jobs_modules)
    killed = [uuid.uuid4()]
    context = _fake_context(
        enabled=True, reap_stale=AsyncMock(return_value=killed), pending=[uuid.uuid4()]
    )
    monkeypatch.setattr(reaper, "CONTEXT", context)
    down = MagicMock(zcard=AsyncMock(side_effect=ConnectionError("redis down")))
    oversized = MagicMock(zcard=AsyncMock(return_value=10**9))

    # Redis down, then a queue past the scan cap: the pass is skipped, the other passes still count.
    assert await reaper.reap_stuck_jobs({"redis": down}) == [str(job_id) for job_id in killed]
    assert await reaper.reap_stuck_jobs({"redis": oversized}) == [str(job_id) for job_id in killed]
    oversized.zrange.assert_not_called()
    context.database.jobs.fail_lost_queued.assert_not_awaited()


async def test_lost_queued_pass_ignores_untracked_and_undecodable_messages(
    worker_jobs_modules, monkeypatch
) -> None:
    reaper = _reaper_module(worker_jobs_modules)
    row = uuid.uuid4()
    fail_lost = AsyncMock(return_value=[])
    context = _fake_context(
        enabled=True, reap_stale=AsyncMock(return_value=[]), pending=[row], fail_lost=fail_lost
    )
    monkeypatch.setattr(reaper, "CONTEXT", context)
    redis = await _queue_redis(
        {
            # An untracked task whose 2nd argument happens to be the row id, and garbage bytes.
            "m1": _queued("export_collection", "coll-1", str(row)),
            "m2": b"not a pickle",
        }
    )

    result = await reaper.reap_stuck_jobs({"redis": redis})

    # Neither carries the row; it is offered to the conditional fail (which here won nothing).
    fail_lost.assert_awaited_once_with([row])
    assert result == []
