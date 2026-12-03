# ====== Code Summary ======
# Stuck-transfer reaper cron — fail collection_transfer rows a worker crash left RUNNING forever.
#
#   * reap_stuck_transfers — the CRON coroutine: honours WORKER_REAP_ENABLED, forwards the configured
#     staleness horizon to the tracker facade, returns the reaped ids as strings, and rolls back
#     the collection each reaped import left half-built (one failure never stops the others) —
#     unless it was written to meanwhile: then it is kept and the transfer's error says so.
#
# The facade's reap_stale is stubbed (it has its own tests); this pins the cron's flag-gate + wiring.

import sys
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from shared_libs.services.db.facades.transfer_tracker_facade import ReapedTransfer


def _reaper_module(worker_jobs_modules):
    """The jobs.transfer_reaper module (imported as a side effect of worker_jobs_modules)."""
    _ = worker_jobs_modules  # forces the one-time fake-backend import of the jobs package
    return sys.modules["jobs.transfer_reaper"]


def _fake_context(
    *, enabled: bool, reap: AsyncMock, horizon: int = 10800, discard: AsyncMock | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        jobs_settings=SimpleNamespace(
            reaper=SimpleNamespace(enabled=enabled, transfer_stale_seconds=horizon)
        ),
        database=SimpleNamespace(
            transfer_tracker=SimpleNamespace(reap_stale=reap, mark_collection_kept=AsyncMock()),
            transfer=SimpleNamespace(discard_import=discard or AsyncMock(return_value=True)),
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
    first, second, claimed = uuid.uuid4(), uuid.uuid4(), datetime.now(UTC)
    reaped = [
        ReapedTransfer(uuid.uuid4(), first, claimed),
        ReapedTransfer(uuid.uuid4(), None, claimed),
        ReapedTransfer(uuid.uuid4(), second, claimed),
    ]
    # The first rollback fails: the second orphan must still be rolled back.
    discard = AsyncMock(side_effect=[RuntimeError("qdrant down"), True])
    context = _fake_context(enabled=True, reap=AsyncMock(return_value=reaped), discard=discard)
    monkeypatch.setattr(module, "CONTEXT", context)

    result = await module.reap_stuck_transfers({})

    # Each orphan is judged against the moment its import was claimed.
    assert [call.args for call in discard.await_args_list] == [(first, claimed), (second, claimed)]
    assert result == [str(transfer.transfer_id) for transfer in reaped]
    context.logger.error.assert_called_once()
    context.database.transfer_tracker.mark_collection_kept.assert_not_awaited()


async def test_reaper_cron_keeps_and_reports_a_collection_written_to_meanwhile(
    worker_jobs_modules, monkeypatch
) -> None:
    module = _reaper_module(worker_jobs_modules)
    transfer = ReapedTransfer(uuid.uuid4(), uuid.uuid4(), datetime.now(UTC))
    discard = AsyncMock(return_value=False)  # written to since the claim: kept
    context = _fake_context(enabled=True, reap=AsyncMock(return_value=[transfer]), discard=discard)
    monkeypatch.setattr(module, "CONTEXT", context)

    await module.reap_stuck_transfers({})

    context.database.transfer_tracker.mark_collection_kept.assert_awaited_once_with(
        transfer.transfer_id
    )


async def test_reaper_cron_is_a_noop_when_disabled(worker_jobs_modules, monkeypatch) -> None:
    module = _reaper_module(worker_jobs_modules)
    reap = AsyncMock(return_value=[ReapedTransfer(uuid.uuid4(), uuid.uuid4())])
    monkeypatch.setattr(module, "CONTEXT", _fake_context(enabled=False, reap=reap))

    result = await module.reap_stuck_transfers({})

    assert result == []
    reap.assert_not_awaited()
