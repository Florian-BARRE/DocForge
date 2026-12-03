# ====== Code Summary ======
# The fake worker CONTEXT of the transfer job tests: AsyncMock transfer + tracker façades whose
# conditional transitions take by default (a test flips one to False to play a race), the transfer
# settings, and a stub of the download/unpack/reader/importer chain whose ``run`` a test supplies.

# ====== Standard Library Imports ======
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock


async def _fake_download(_key, archive_path) -> None:
    """download_bundle writes the bundle to the target path; the import task stats it to derive the
    decompression-bomb ceiling, so the mock must actually create the file."""
    archive_path.write_bytes(b"bundle-bytes")


def fake_transfer_context(monkeypatch, jobs_transfer) -> tuple[SimpleNamespace, SimpleNamespace]:
    """Install a fake CONTEXT on the transfer jobs module; return it and its tracker."""
    transfer = SimpleNamespace(
        publish_bundle=AsyncMock(return_value=4242),
        download_bundle=AsyncMock(side_effect=_fake_download),
        delete_bundle=AsyncMock(),
        remove_tag=AsyncMock(),
        rollback_collection=AsyncMock(),
    )
    tracker = SimpleNamespace(
        mark_running=AsyncMock(return_value=True),
        report_progress=AsyncMock(),
        attach_collection=AsyncMock(return_value=True),
        set_artifact=AsyncMock(return_value=True),
        mark_done=AsyncMock(return_value=True),
        mark_failed=AsyncMock(return_value=True),
        mark_collection_kept=AsyncMock(),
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
        logger=MagicMock(),
    )
    monkeypatch.setattr(jobs_transfer, "CONTEXT", context)
    return context, tracker


def patch_import_run(jobs_transfer, monkeypatch, run: Callable[[Any], Awaitable[Any]]) -> None:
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


def import_result(collection_id, *, secrets_to_reenter=()) -> SimpleNamespace:
    """What the importer returns for a finished restore."""
    return SimpleNamespace(
        collection_id=collection_id,
        collection_name="Imported",
        counts={"documents": 1},
        secrets_to_reenter=list(secrets_to_reenter),
    )
