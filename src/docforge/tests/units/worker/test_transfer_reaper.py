# ====== Code Summary ======
# Stuck-transfer reaper cron — fail collection_transfer rows a worker crash left RUNNING forever.
#
#   * reap_stuck_transfers — the CRON coroutine: honours WORKER_REAP_ENABLED, forwards the configured
#     staleness horizon to the tracker facade, returns the reaped ids as strings, and rolls back
#     the collection each reaped import left half-built (one failure never stops the others).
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
    *, enabled: bool, reap: AsyncMock, horizon: int = 10800, rollback: AsyncMock | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        jobs_settings=SimpleNamespace(
            reaper=SimpleNamespace(enabled=enabled, transfer_stale_seconds=horizon)
        ),
        database=SimpleNamespace(
            transfer_tracker=SimpleNamespace(reap_stale=reap),
            transfer=SimpleNamespace(rollback_collection=rollback or AsyncMock()),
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


async def test_reaper_cron_rolls_back_each_half_imported_collection(
    worker_jobs_modules, monkeypatch
) -> None:
    module = _reaper_module(worker_jobs_modules)
    first, second = uuid.uuid4(), uuid.uuid4()
    reaped = [
        ReapedTransfer(uuid.uuid4(), first),
        ReapedTransfer(uuid.uuid4(), None),
        ReapedTransfer(uuid.uuid4(), second),
    ]
    # The first rollback fails: the second orphan must still be rolled back.
    rollback = AsyncMock(side_effect=[RuntimeError("qdrant down"), None])
    context = _fake_context(enabled=True, reap=AsyncMock(return_value=reaped), rollback=rollback)
    monkeypatch.setattr(module, "CONTEXT", context)

    result = await module.reap_stuck_transfers({})

    assert [call.args[0] for call in rollback.await_args_list] == [first, second]
    assert result == [str(transfer.transfer_id) for transfer in reaped]
    context.logger.error.assert_called_once()


async def test_reaper_cron_is_a_noop_when_disabled(worker_jobs_modules, monkeypatch) -> None:
    module = _reaper_module(worker_jobs_modules)
    reap = AsyncMock(return_value=[ReapedTransfer(uuid.uuid4(), uuid.uuid4())])
    monkeypatch.setattr(module, "CONTEXT", _fake_context(enabled=False, reap=reap))

    result = await module.reap_stuck_transfers({})

    assert result == []
    reap.assert_not_awaited()
