# ====== Code Summary ======
# export_collection / import_collection arq tasks: the contract around the engine — string ids
# coerced, the tracking row driven RUNNING → DONE (FAILED on error), the artifact reference stamped
# for export, and the new collection id surfaced for import. The heavy engine is stubbed (it has its
# own tests); this pins the task's orchestration + return shape: the new collection recorded on the
# row as soon as it exists, the keys to re-enter listed in the counts, and a cancellation marked FAILED.

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


async def _fake_download(_key, archive_path):
    """download_bundle writes the bundle to the target path; the import task stats it to derive the
    decompression-bomb ceiling, so the mock must actually create the file."""
    archive_path.write_bytes(b"bundle-bytes")


def _context(monkeypatch, jobs_transfer):
    """A fake worker CONTEXT with AsyncMock transfer + tracker façades and config."""
    transfer = SimpleNamespace(
        publish_bundle=AsyncMock(return_value=4242),
        download_bundle=AsyncMock(side_effect=_fake_download),
        delete_bundle=AsyncMock(),
    )
    tracker = SimpleNamespace(
        mark_running=AsyncMock(),
        report_progress=AsyncMock(),
        set_artifact=AsyncMock(),
        mark_done=AsyncMock(),
        mark_failed=AsyncMock(),
    )

    auth = SimpleNamespace(grant_collection_to_key=AsyncMock(return_value=True))
    context = SimpleNamespace(
        database=SimpleNamespace(transfer=transfer, transfer_tracker=tracker, auth=auth),
        jobs_settings=SimpleNamespace(
            transfer=SimpleNamespace(
                docforge_version="test",
                export_compression="none",
                export_bundle_prefix="col-exports",
                export_ttl_seconds=3600,
                import_max_decompression_ratio=100,
                import_max_members=500_000,
            )
        ),
        logger=SimpleNamespace(
            debug=lambda *a, **k: None,
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            exception=lambda *a, **k: None,
        ),
    )
    monkeypatch.setattr(jobs_transfer, "CONTEXT", context)
    return context, tracker


async def test_export_collection_returns_reference_and_marks_done(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    manifest = SimpleNamespace(
        format_version=1,
        dense_dim=1024,
        counts=SimpleNamespace(model_dump=lambda: {"documents": 2, "points": 5}),
    )
    fake_exporter = SimpleNamespace(build=AsyncMock(return_value=manifest))
    monkeypatch.setattr(jobs_transfer, "CollectionExporter", lambda *a, **k: fake_exporter)
    monkeypatch.setattr(jobs_transfer.BundleArchive, "pack", staticmethod(lambda *a, **k: None))
    collection_id, transfer_id = str(uuid.uuid4()), str(uuid.uuid4())

    result = await jobs_transfer.export_collection({}, collection_id, transfer_id)

    assert result["s3_key"] == f"col-exports/{transfer_id}.dcexport"
    assert result["size_bytes"] == 4242
    publish_args = context.database.transfer.publish_bundle.await_args.args
    assert publish_args[0] == f"col-exports/{transfer_id}.dcexport"
    assert publish_args[2] == "application/x-dcexport"
    assert result["counts"] == {"documents": 2, "points": 5}
    tracker.mark_running.assert_awaited_once()
    tracker.set_artifact.assert_awaited_once()
    tracker.mark_done.assert_awaited_once()
    tracker.mark_failed.assert_not_awaited()


async def test_export_collection_marks_failed_and_reraises(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    failing = SimpleNamespace(build=AsyncMock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr(jobs_transfer, "CollectionExporter", lambda *a, **k: failing)

    with pytest.raises(RuntimeError):
        await jobs_transfer.export_collection({}, str(uuid.uuid4()), str(uuid.uuid4()))

    tracker.mark_failed.assert_awaited_once()
    tracker.mark_done.assert_not_awaited()


async def test_import_collection_returns_new_collection_and_marks_done(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    new_id = uuid.uuid4()
    manifest = SimpleNamespace(format_version=1)
    fake_reader = SimpleNamespace(validate=lambda: manifest)
    monkeypatch.setattr(jobs_transfer, "BundleReader", lambda _root: fake_reader)

    delete_staged = context.database.transfer.delete_bundle
    monkeypatch.setattr(jobs_transfer.BundleArchive, "unpack", staticmethod(lambda *a, **k: None))
    import_result = SimpleNamespace(
        collection_id=new_id,
        collection_name="DemoCollection (imported)",
        counts={"documents": 2},
        secrets_to_reenter=[],
    )
    fake_importer = SimpleNamespace(run=AsyncMock(return_value=import_result))
    monkeypatch.setattr(jobs_transfer, "get_importer", lambda *a, **k: fake_importer)

    result = await jobs_transfer.import_collection({}, "col-exports/x.dcexport", str(uuid.uuid4()))

    assert result["collection_id"] == str(new_id)
    assert result["collection_name"] == "DemoCollection (imported)"
    tracker.mark_done.assert_awaited_once()
    # The staged bundle is reclaimed on success so it does not leak in S3 (GC sweeps exports only).
    delete_staged.assert_awaited_once()
    assert delete_staged.await_args.args[0] == "col-exports/x.dcexport"
    # The new collection's NAME (not just its id) is stamped on the tracking row, so a polled
    # transfer surfaces the real name instead of a null the UI falls back to generic text for.
    done_kwargs = tracker.mark_done.await_args.kwargs
    assert done_kwargs["collection_id"] == new_id
    assert done_kwargs["collection_name"] == "DemoCollection (imported)"
    tracker.mark_failed.assert_not_awaited()


def _patch_import_engine(jobs_transfer, monkeypatch, new_id):
    """Stub the download/unpack/reader/importer chain so import_collection reaches its grant step."""
    monkeypatch.setattr(
        jobs_transfer,
        "BundleReader",
        lambda _root: SimpleNamespace(validate=lambda: SimpleNamespace(format_version=1)),
    )

    monkeypatch.setattr(jobs_transfer.BundleArchive, "unpack", staticmethod(lambda *a, **k: None))
    import_result = SimpleNamespace(
        collection_id=new_id,
        collection_name="Imported",
        counts={"documents": 1},
        secrets_to_reenter=[],
    )
    monkeypatch.setattr(
        jobs_transfer,
        "get_importer",
        lambda *a, **k: SimpleNamespace(run=AsyncMock(return_value=import_result)),
    )


async def test_import_grants_ownership_when_key_provided(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    new_id = uuid.uuid4()
    _patch_import_engine(jobs_transfer, monkeypatch, new_id)
    key_id = str(uuid.uuid4())

    await jobs_transfer.import_collection(
        {}, "col-exports/x.dcexport", str(uuid.uuid4()), None, key_id
    )

    # The creating key is granted ownership of the imported collection (id as string).
    context.database.auth.grant_collection_to_key.assert_awaited_once_with(
        uuid.UUID(key_id), str(new_id)
    )
    tracker.mark_done.assert_awaited_once()
    tracker.mark_failed.assert_not_awaited()


async def test_import_grant_failure_does_not_fail_a_done_import(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    new_id = uuid.uuid4()
    _patch_import_engine(jobs_transfer, monkeypatch, new_id)
    # The ownership grant blows up — a best-effort step that must NOT fail a DONE import.
    context.database.auth.grant_collection_to_key = AsyncMock(side_effect=RuntimeError("boom"))

    result = await jobs_transfer.import_collection(
        {}, "col-exports/x.dcexport", str(uuid.uuid4()), None, str(uuid.uuid4())
    )

    # The import still succeeded: the row is DONE, never FAILED, and the result surfaces the id.
    assert result["collection_id"] == str(new_id)
    tracker.mark_done.assert_awaited_once()
    tracker.mark_failed.assert_not_awaited()


async def test_import_without_key_skips_grant(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    _patch_import_engine(jobs_transfer, monkeypatch, uuid.uuid4())

    await jobs_transfer.import_collection(
        {}, "col-exports/x.dcexport", str(uuid.uuid4()), None, None
    )

    # A full-access / keyless caller threads no key id → no grant attempted.
    context.database.auth.grant_collection_to_key.assert_not_awaited()


def _patch_import_run(jobs_transfer, monkeypatch, run):
    """Stub the download/unpack/reader chain; ``run(on_created)`` plays the importer's run."""
    monkeypatch.setattr(
        jobs_transfer,
        "BundleReader",
        lambda _root: SimpleNamespace(validate=lambda: SimpleNamespace(format_version=1)),
    )
    monkeypatch.setattr(jobs_transfer.BundleArchive, "unpack", staticmethod(lambda *a, **k: None))

    def _get_importer(*_args, on_created=None, **_kwargs):
        return SimpleNamespace(run=lambda _name: run(on_created))

    monkeypatch.setattr(jobs_transfer, "get_importer", _get_importer)


async def test_import_records_the_new_collection_and_lists_keys_to_reenter(
    jobs_transfer, monkeypatch
):
    context, tracker = _context(monkeypatch, jobs_transfer)
    tracker.attach_collection = AsyncMock()
    new_id, transfer_id = uuid.uuid4(), uuid.uuid4()

    async def _run(on_created):
        await on_created(new_id)
        return SimpleNamespace(
            collection_id=new_id,
            collection_name="Imported",
            counts={"documents": 1},
            secrets_to_reenter=["pipeline.ctx.api_key"],
        )

    _patch_import_run(jobs_transfer, monkeypatch, _run)

    result = await jobs_transfer.import_collection({}, "col-exports/x.dcexport", str(transfer_id))

    # The id lands on the row as soon as the collection exists (the reaper can roll it back).
    tracker.attach_collection.assert_awaited_once_with(transfer_id, new_id)
    # The keys imported blank are named in the counts snapshot and in the task result.
    expected = {"documents": 1, "secrets_to_reenter": ["pipeline.ctx.api_key"]}
    assert tracker.mark_done.await_args.kwargs["counts"] == expected
    assert result["counts"] == expected


async def test_import_without_masked_keys_keeps_plain_counts(jobs_transfer, monkeypatch):
    context, tracker = _context(monkeypatch, jobs_transfer)
    _patch_import_engine(jobs_transfer, monkeypatch, uuid.uuid4())

    await jobs_transfer.import_collection({}, "col-exports/x.dcexport", str(uuid.uuid4()))

    assert tracker.mark_done.await_args.kwargs["counts"] == {"documents": 1}


async def test_cancelled_import_is_marked_failed_and_the_cancellation_propagates(
    jobs_transfer, monkeypatch
):
    context, tracker = _context(monkeypatch, jobs_transfer)
    transfer_id = uuid.uuid4()

    async def _run(_on_created):
        raise asyncio.CancelledError  # an arq timeout or a shutdown

    _patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await jobs_transfer.import_collection({}, "col-exports/x.dcexport", str(transfer_id))

    # Not left RUNNING for the reaper: FAILED at once, with a fixed public reason.
    tracker.mark_failed.assert_awaited_once()
    assert tracker.mark_failed.await_args.args[0] == transfer_id
    assert (
        tracker.mark_failed.await_args.args[1] == "import interrupted (cancelled); nothing was kept"
    )
    tracker.mark_done.assert_not_awaited()


async def test_cancelled_import_propagates_even_when_marking_failed_fails(
    jobs_transfer, monkeypatch
):
    context, tracker = _context(monkeypatch, jobs_transfer)
    tracker.mark_failed = AsyncMock(side_effect=RuntimeError("db down"))

    async def _run(_on_created):
        raise asyncio.CancelledError

    _patch_import_run(jobs_transfer, monkeypatch, _run)

    with pytest.raises(asyncio.CancelledError):
        await jobs_transfer.import_collection({}, "col-exports/x.dcexport", str(uuid.uuid4()))
