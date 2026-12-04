# ====== Code Summary ======
# ingest_document drops the job's resume memo once the job ended, on every path: a finished full run,
# a finished replay and a cooperative cancel (the no-progress failure and a failed run are covered in
# test_ingest_suspension_guard.py). The cleanup after a successful run sits outside the run's failure
# handlers: a hard cancel landing during it (an arq timeout, a SIGTERM) propagates, but never turns
# the finished, indexed document or its job FAILED.

# ====== Standard Library Imports ======
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
import pytest
from jobs.cancellation import JobCancelledError
from test_ingest_suspension_guard import _existing, _wire

# A job resumed once: its memo cleanup reaches back to waits 1 and 2.
_KEYS_AFTER_ONE_WAIT = 2


def _finishing(jobs_core, monkeypatch, **existing):
    """One run of a job resumed once whose engine finishes (no chunk: the run still ends DONE)."""
    database, document_id = _wire(jobs_core, monkeypatch, _existing(wait_count=1, **existing))
    jobs_core.CONTEXT.runner.run = AsyncMock(return_value=(MagicMock(), MagicMock()))
    return database, document_id


async def test_a_finished_run_drops_the_memo_of_the_job(jobs_core, monkeypatch) -> None:
    database, document_id = _finishing(jobs_core, monkeypatch)

    await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    database.jobs.mark_done.assert_awaited_once()
    assert len(database.artifact_cache.forgotten) == _KEYS_AFTER_ONE_WAIT


async def test_a_finished_replay_drops_the_memo_of_the_job(jobs_core, monkeypatch) -> None:
    database, document_id = _finishing(jobs_core, monkeypatch, replay_from="chunk")
    database.replay_source = SimpleNamespace(load_ir=AsyncMock())
    replay = AsyncMock()
    monkeypatch.setattr(jobs_core.ReplayRun, "execute", replay)

    await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    replay.assert_awaited_once()
    assert len(database.artifact_cache.forgotten) == _KEYS_AFTER_ONE_WAIT


async def test_a_cooperative_cancel_drops_the_memo_of_the_job(jobs_core, monkeypatch) -> None:
    database, document_id = _finishing(jobs_core, monkeypatch)
    jobs_core.CONTEXT.runner.run = AsyncMock(side_effect=JobCancelledError("cancel requested"))

    await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    database.jobs.force_terminate.assert_awaited_once()
    assert len(database.artifact_cache.forgotten) == _KEYS_AFTER_ONE_WAIT


async def test_a_hard_cancel_during_the_cleanup_never_fails_a_finished_document(
    jobs_core, monkeypatch
) -> None:
    """The review's probe: the DELETE after mark_done is cancelled; the document stays DONE."""
    database, document_id = _finishing(jobs_core, monkeypatch)

    async def cancelled(keys) -> None:
        raise asyncio.CancelledError

    database.artifact_cache.forget = cancelled

    with pytest.raises(asyncio.CancelledError):
        await jobs_core.ingest_document({}, str(document_id), str(uuid.uuid4()))

    database.jobs.mark_done.assert_awaited_once()
    database.jobs.mark_failed.assert_not_awaited()
    database.jobs.force_terminate.assert_not_awaited()
    database.ingestion.mark_failed.assert_not_awaited()
