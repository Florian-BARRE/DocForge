# ====== Code Summary ======
# Stuck-transfer reaper cron — fail collection_transfer rows a worker crash left RUNNING forever.
#
#   * reap_stuck_transfers — the CRON coroutine: honours WORKER_REAP_ENABLED, forwards the configured
#     staleness horizon to the tracker facade, returns the reaped ids as strings, and never
#     deletes the incomplete collection a reaped import left: it reports it as kept on the
#     transfer (one failure never stops the others).
#
# The facade's reap_stale is stubbed (it has its own tests); this pins the cron's flag-gate + wiring.

import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from shared_libs.services.db.facades.transfer_tracker_facade import ReapedTransfer


def _reaper_module(worker_jobs_modules):
    """The jobs.transfer_reaper module (imported as a side effect of worker_jobs_modules)."""
    _ = worker_jobs_modules  # forces the one-time fake-backend import of the jobs package
    return sys.modules["jobs.transfer_reaper"]


def _fake_context(
    *, enabled: bool, reap: AsyncMock, horizon: int = 10800, kept: AsyncMock | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        jobs_settings=SimpleNamespace(
            reaper=SimpleNamespace(enabled=enabled, transfer_stale_seconds=horizon)
        ),
        database=SimpleNamespace(
            transfer_tracker=SimpleNamespace(
                reap_stale=reap, mark_collection_kept=kept or AsyncMock()
            ),
            # Any deletion would go through here: the reaper must never call it.
            transfer=SimpleNamespace(rollback_collection=AsyncMock()),
        ),
        logger=MagicMock(),
    )


async def test_reaper_cron_reaps_and_returns_ids_when_enabled(
    worker_jobs_modules, monkeypatch
) -> None:
    module = _reaper_module(worker_jobs_modules)
    reaped = [ReapedTransfer(uuid.uuid4(), None), ReapedTransfer(uuid.uuid4(), None)]
    reap = AsyncMock(return_value=reaped)
    monkeypatch.setattr(module, "CONTEXT", _fake_context(enabled=True, reap=reap, horizon=10800))

    result = await module.reap_stuck_transfers({})

    # The configured horizon is forwarded, and the reaped ids come back as strings.
    reap.assert_awaited_once_with(10800)
    assert result == [str(transfer.transfer_id) for transfer in reaped]


async def test_reaper_cron_keeps_and_reports_each_incomplete_collection(
    worker_jobs_modules, monkeypatch
) -> None:
    module = _reaper_module(worker_jobs_modules)
    reaped = [
        ReapedTransfer(uuid.uuid4(), uuid.uuid4()),
        ReapedTransfer(uuid.uuid4(), None),
        ReapedTransfer(uuid.uuid4(), uuid.uuid4()),
    ]
    # The first report fails: the second must still be written.
    kept = AsyncMock(side_effect=[RuntimeError("db blip"), None])
    context = _fake_context(enabled=True, reap=AsyncMock(return_value=reaped), kept=kept)
    monkeypatch.setattr(module, "CONTEXT", context)

    result = await module.reap_stuck_transfers({})

    assert [call.args[0] for call in kept.await_args_list] == [
        reaped[0].transfer_id,
        reaped[2].transfer_id,
    ]
    context.database.transfer.rollback_collection.assert_not_awaited()
    assert result == [str(transfer.transfer_id) for transfer in reaped]
    context.logger.error.assert_called_once()


async def test_reaper_cron_is_a_noop_when_disabled(worker_jobs_modules, monkeypatch) -> None:
    module = _reaper_module(worker_jobs_modules)
    reap = AsyncMock(return_value=[ReapedTransfer(uuid.uuid4(), uuid.uuid4())])
    monkeypatch.setattr(module, "CONTEXT", _fake_context(enabled=False, reap=reap))

    result = await module.reap_stuck_transfers({})

    assert result == []
    reap.assert_not_awaited()
