# ====== Code Summary ======
# The transfer tasks against the races of their tracking row (every tracker write is conditional and
# reports whether it took; the SQL itself is exercised in tests/db):
#
#   * a re-delivered task whose row is no longer PENDING does nothing at all;
#   * an import whose row was reaped under it never reports DONE: its collection is undone, and an
#     export reaped before its artifact was stamped drops the bundle no row would ever reclaim;
#   * a cancellation AFTER mark_done (during the grant or the cleanup) leaves the DONE import as is;
#   * a cancellation between the end of the restore and mark_done fails the row first, then undoes
#     the complete collection — and only when the failure took (a row already DONE is left alone);
#   * a collection written to meanwhile is kept, and the row says so.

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


async def test_an_import_reaped_before_done_undoes_its_collection(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.return_value = False  # the reaper failed the row first
    new_id = uuid.uuid4()

    async def _run(_on_created):
        return import_result(new_id)

    patch_import_run(jobs_transfer, monkeypatch, _run)

    result = await _run_import(jobs_transfer)

    assert result == {}
    discard = context.database.transfer.discard_import
    assert discard.await_args.args[0] == new_id
    context.database.auth.grant_collection_to_key.assert_not_awaited()
    context.database.transfer.delete_bundle.assert_not_awaited()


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
    context.database.auth.grant_collection_to_key.side_effect = asyncio.CancelledError

    async def _run(_on_created):
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer)

    tracker.mark_done.assert_awaited_once()
    tracker.mark_failed.assert_not_awaited()
    context.database.transfer.discard_import.assert_not_awaited()


async def test_a_cancellation_before_done_fails_the_row_then_undoes_the_collection(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = asyncio.CancelledError  # lands before the DONE commit
    order: list[str] = []
    tracker.mark_failed.side_effect = lambda *a: order.append("failed") or True
    context.database.transfer.discard_import.side_effect = lambda *a: (
        order.append("discard") or True
    )
    new_id, transfer_id = uuid.uuid4(), uuid.uuid4()

    async def _run(_on_created):
        return import_result(new_id)

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer, transfer_id)

    assert order == ["failed", "discard"]
    assert (
        tracker.mark_failed.await_args.args[1] == "import interrupted (cancelled); nothing was kept"
    )
    assert context.database.transfer.discard_import.await_args.args[0] == new_id


async def test_a_cancellation_after_the_done_commit_touches_nothing(jobs_transfer, monkeypatch):
    # mark_done committed, then the cancellation surfaced: the conditional failure is refused.
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = asyncio.CancelledError
    tracker.mark_failed.return_value = False

    async def _run(_on_created):
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer)

    context.database.transfer.discard_import.assert_not_awaited()


async def test_a_collection_written_to_meanwhile_is_kept_and_reported(jobs_transfer, monkeypatch):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)
    tracker.mark_done.side_effect = asyncio.CancelledError
    context.database.transfer.discard_import.return_value = False
    transfer_id = uuid.uuid4()

    async def _run(_on_created):
        return import_result(uuid.uuid4())

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer, transfer_id)

    tracker.mark_collection_kept.assert_awaited_once_with(transfer_id)


async def test_a_cancellation_during_the_restore_leaves_the_rollback_to_the_importer(
    jobs_transfer, monkeypatch
):
    context, tracker = fake_transfer_context(monkeypatch, jobs_transfer)

    async def _run(_on_created):
        raise asyncio.CancelledError  # the importer rolled back before re-raising

    patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await _run_import(jobs_transfer)

    tracker.mark_failed.assert_awaited_once()
    context.database.transfer.discard_import.assert_not_awaited()
