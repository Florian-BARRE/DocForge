# ====== Code Summary ======
# The transfer tasks against the races of their tracking row (every tracker write is conditional and
# reports whether it took; the SQL itself is exercised in tests/db):
#
#   * a re-delivered task whose row is no longer PENDING does nothing at all;
#   * an import whose row was reaped under it never reports DONE and deletes nothing (the reaper
#     reported its kept collection); an export reaped before its artifact was stamped drops the
#     bundle no row would ever reclaim;
#   * a DONE import clears the collection's incomplete-import tag; a cancellation after mark_done
#     (during that cleanup) leaves the DONE import as is;
#   * a cancellation or failure before DONE deletes nothing: the row is failed (conditionally, and
#     shielded against a second cancellation) and says whether a collection was kept.

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from transfer_context_fake import fake_transfer_context, import_result, patch_import_run


async def _run_import(jobs_transfer, transfer_id=None):
    return await jobs_transfer.import_collection(
        {}, "col-exports/x.dcexport", str(transfer_id or uuid.uuid4()), None, str(uuid.uuid4())
    )


async def test_a_redelivered_import_that_is_no_longer_pending_does_nothing(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_running.return_value = False  # DONE, RUNNING elsewhere, or reaped

    result = await _run_import(jobs_transfer)

    assert result == {}
    context.database.transfer.download_bundle.assert_not_awaited()
    tracker.mark_failed.assert_not_awaited()
    tracker.mark_done.assert_not_awaited()


async def test_a_redelivered_export_that_is_no_longer_pending_does_nothing(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_running.return_value = False

    result = await jobs_transfer.export_collection({}, str(uuid.uuid4()), str(uuid.uuid4()))

    assert result == {}
    context.database.transfer.publish_bundle.assert_not_awaited()
    tracker.mark_failed.assert_not_awaited()


async def test_an_import_reaped_before_done_deletes_nothing(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.return_value = False  # the reaper failed the row first

    async def _run(_on_created):
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    result = await _run_import(jobs_transfer)

    assert result == {}
    context.database.transfer.rollback_collection.assert_not_awaited()
    context.database.transfer.remove_tag.assert_not_awaited()  # it stays flagged incomplete
    context.database.transfer.delete_bundle.assert_not_awaited()


async def test_a_done_import_clears_the_incomplete_flag(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    new_id = uuid.uuid4()

    async def _run(_on_created):
        return import_result(new_id)

    patch_import_run(jobs_transfer, monkeypatch, _run)

    await _run_import(jobs_transfer)

    context.database.transfer.remove_tag.assert_awaited_once_with(new_id, "incomplete-import")


async def test_an_import_reaped_before_its_collection_was_recorded_stops(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.attach_collection.return_value = False

    async def _run(on_created):
        await on_created(uuid.uuid4())  # raises: the importer then rolls back on its own
        raise AssertionError("the restore must not go on")

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(RuntimeError, match="reaped"):
        await _run_import(jobs_transfer)

    tracker.mark_done.assert_not_awaited()


async def test_an_export_reaped_before_its_artifact_drops_the_bundle(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.set_artifact.return_value = False
    manifest = SimpleNamespace(
        format_version=1,
        dense_dim=4,
        counts=SimpleNamespace(model_dump=lambda: {"documents": 1}),
    )
    exporter = SimpleNamespace(build=AsyncMock(return_value=manifest))
    monkeypatch.setattr(jobs_transfer, "CollectionExporter", lambda *a, **k: exporter)
    monkeypatch.setattr(jobs_transfer.BundleArchive, "pack", staticmethod(lambda *a, **k: None))
    transfer_id = uuid.uuid4()

    result = await jobs_transfer.export_collection({}, str(uuid.uuid4()), str(transfer_id))

    assert result == {}
    context.database.transfer.delete_bundle.assert_awaited_once_with(
        f"col-exports/{transfer_id}.dcexport"
    )
    tracker.mark_done.assert_not_awaited()


async def test_a_cancellation_after_done_leaves_the_import_done(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    context.database.transfer.remove_tag.side_effect = asyncio.CancelledError

    async def _run(_on_created):
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer)

    tracker.mark_done.assert_awaited_once()
    tracker.mark_failed.assert_not_awaited()


async def test_a_cancellation_before_done_keeps_the_collection_and_says_so(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = asyncio.CancelledError  # lands before the DONE commit
    transfer_id = uuid.uuid4()

    async def _run(on_created):
        await on_created(uuid.uuid4())
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer, transfer_id)

    call = tracker.mark_failed.await_args
    assert call.args[:2] == (transfer_id, "import interrupted (cancelled)")
    assert call.kwargs == {"collection_kept": True}
    context.database.transfer.rollback_collection.assert_not_awaited()


async def test_a_cancellation_mid_restore_keeps_the_created_collection(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)

    async def _run(on_created):
        await on_created(uuid.uuid4())
        raise asyncio.CancelledError  # the importer no longer rolls back on it

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer)

    assert tracker.mark_failed.await_args.kwargs == {"collection_kept": True}
    context.database.transfer.rollback_collection.assert_not_awaited()


async def test_a_failure_after_the_restore_keeps_the_complete_collection(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = RuntimeError("db blip")

    async def _run(on_created):
        await on_created(uuid.uuid4())
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(RuntimeError):
        await _run_import(jobs_transfer)

    assert tracker.mark_failed.await_args.kwargs == {"collection_kept": True}
    context.database.transfer.rollback_collection.assert_not_awaited()


async def test_a_failure_inside_the_restore_reports_nothing_kept(jobs_transfer, monkeypatch):
    # The importer rolled its collection back itself (its pre-existing behaviour).
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)

    async def _run(on_created):
        await on_created(uuid.uuid4())
        raise RuntimeError("import failed and was rolled back: boom")

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(RuntimeError):
        await _run_import(jobs_transfer)

    assert tracker.mark_failed.await_args.kwargs == {"collection_kept": False}


async def test_the_close_after_a_cancellation_survives_a_second_cancellation(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = asyncio.CancelledError
    finished = asyncio.Event()

    async def _slow_failed(*_args, **_kwargs):
        await asyncio.sleep(0.05)
        finished.set()
        return True

    tracker.mark_failed.side_effect = _slow_failed

    async def _run(on_created):
        await on_created(uuid.uuid4())
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    task = asyncio.ensure_future(_run_import(jobs_transfer))
    await asyncio.sleep(0.01)  # the close is now awaiting mark_failed
    task.cancel()  # a second cancellation (a shutdown)
    with pytest.raises(asyncio.CancelledError):
        await task

    # The shielded write still completed.
    await asyncio.wait_for(finished.wait(), timeout=1)


async def test_a_cancellation_after_the_done_commit_touches_nothing(jobs_transfer, monkeypatch):
    # mark_done committed, then the cancellation surfaced: the conditional failure is refused.
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = asyncio.CancelledError
    tracker.mark_failed.return_value = False

    async def _run(on_created):
        await on_created(uuid.uuid4())
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer)

    context.database.transfer.rollback_collection.assert_not_awaited()
    context.database.transfer.remove_tag.assert_not_awaited()
