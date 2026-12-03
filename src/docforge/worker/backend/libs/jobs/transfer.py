# ====== Code Summary ======
# The collection export/import arq tasks — the async, no-recompute movement of a whole collection
# between DocForge servers. export_collection streams the collection into a `.dcexport` bundle
# (blobs + vectors + Postgres rows), tars it (optionally zstd), and publishes it to S3 ATOMICALLY
# (a crash mid-export leaves only a throwaway temp dir, never a partial published object); it stamps
# the tracking row with the durable artifact reference the download endpoint reads. import_collection
# downloads a bundle, VALIDATES it (manifest + per-file checksums) before any write, then restores it
# as a BRAND-NEW collection with ids preserved (chunk id == Qdrant point id) — rolling the whole new
# collection back on any failure. Both drive their `collection_transfer` row RUNNING → DONE/FAILED.
# Each task claims its row first (PENDING → RUNNING) and does nothing when the claim fails: an arq
# re-delivery of a transfer already running, finished or reaped never re-runs it. Every later write is
# conditional on RUNNING, so a row the reaper failed meanwhile is never turned back into DONE. An
# import records its new collection on the row as soon as it exists (for the reaper, should the
# worker be hard-killed); an import that does not reach DONE — failed, cancelled, timed out, or reaped
# under it — is marked FAILED and its collection rolled back, unless someone wrote to it meanwhile
# (then it is kept and the row says so). The counts list (``secrets_to_reenter``) the provider keys
# the bundle carried masked and that were imported blank.

# ====== Standard Library Imports ======
import asyncio
import pathlib
import shutil
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

# ====== Internal Project Imports ======
from collection_transfer import (
    BundleArchive,
    BundleReader,
    CollectionExporter,
    get_importer,
)

# ====== Internal Project Imports (worker) ======
from backend.context import CONTEXT

_BUNDLE_CONTENT_TYPE = "application/x-dcexport"


def _log_progress(stage: str, percent: int) -> None:
    """Engine progress callback — coarse tracing (the task writes milestone progress to the row)."""
    CONTEXT.logger.debug(f"transfer progress: {stage} {percent}%")


async def _grant_imported_collection(granting_key_id: str, collection_id: uuid.UUID) -> None:
    """
    Grant the creating key ownership of the just-imported collection (best-effort).

    Delegates to the shared auth façade (which no-ops on a wildcard / full-access key); a failure is
    swallowed with a warning because the collection already exists and the transfer is already DONE —
    aborting here would fail an otherwise-successful import over a repairable scope issue.

    Args:
        granting_key_id (str): The creating key's id (UUID as string).
        collection_id (uuid.UUID): The imported collection's new id.
    """
    try:
        granted = await CONTEXT.database.auth.grant_collection_to_key(
            uuid.UUID(granting_key_id), str(collection_id)
        )
        if granted:
            CONTEXT.logger.info(
                f"Granted imported collection {collection_id} to key {granting_key_id}"
            )
    except Exception as grant_exc:  # noqa: BLE001 — a grant failure must not fail a done import
        CONTEXT.logger.warning(
            f"Could not grant imported collection {collection_id} to key {granting_key_id}: "
            f"{grant_exc}"
        )


def _interruption_message(exc: BaseException) -> str:
    """The fixed public message of an import stopped by a cancellation (arq timeout, shutdown)."""
    reason = "cancelled" if isinstance(exc, asyncio.CancelledError) else type(exc).__name__
    return f"import interrupted ({reason}); nothing was kept"


async def _discard_import(tid: uuid.UUID, collection_id: uuid.UUID, started_at: datetime) -> None:
    """Roll back the collection of an import that did not reach DONE, unless it was written to.

    Best-effort, never raises: a collection left behind stays recorded on the row and is reported.
    """
    database = CONTEXT.database
    try:
        if not await database.transfer.discard_import(collection_id, started_at):
            await database.transfer_tracker.mark_collection_kept(tid)
    except Exception as exc:  # noqa: BLE001 — the import's own outcome must still propagate
        CONTEXT.logger.error(
            f"Could not roll back collection {collection_id} of import {tid}: {exc}"
        )


async def _close_failed_import(
    tid: uuid.UUID, error: str, built: uuid.UUID | None, started_at: datetime
) -> None:
    """
    Mark an import that did not reach DONE as FAILED, then undo the collection it finished building.

    Best-effort, never raises. The row is failed FIRST and conditionally: only an import that still
    owns its RUNNING row rolls back. When the row is already DONE (``mark_done`` committed and the
    cancellation landed after it), nothing is touched; when it was reaped, the reaper owns the
    collection. ``built`` is None while the importer had not returned: it rolls back on its own.

    Args:
        tid (uuid.UUID): The transfer row.
        error (str): The failure message to store.
        built (uuid.UUID | None): The complete collection the importer returned, if it had.
        started_at (datetime): When the import was claimed (writes after it are someone else's).
    """
    try:
        failed = await CONTEXT.database.transfer_tracker.mark_failed(tid, error, datetime.now(UTC))
    except Exception as exc:  # noqa: BLE001 — the row stays RUNNING: the reaper settles it
        CONTEXT.logger.warning(f"Could not mark import {tid} failed: {exc}")
        return
    if failed and built is not None:
        await _discard_import(tid, built, started_at)


async def export_collection(
    ctx: dict[str, Any], collection_id: str, transfer_id: str
) -> dict[str, Any]:
    """
    Export a whole collection into a portable `.dcexport` bundle published to S3.

    Args:
        ctx (dict): arq's context dict (unused — services live on CONTEXT).
        collection_id (str): The collection to export (UUID as string; the queue carries strings).
        transfer_id (str): The pre-created ``collection_transfer`` row driving status + the artifact.

    Returns:
        dict: ``{s3_key, size_bytes, format_version, dense_dim, counts}`` — also stamped on the row.
    """
    database, settings = CONTEXT.database, CONTEXT.jobs_settings.transfer
    cid, tid = uuid.UUID(collection_id), uuid.UUID(transfer_id)
    if not await database.transfer_tracker.mark_running(tid, datetime.now(UTC)):
        CONTEXT.logger.warning(f"Export {tid} is no longer pending (re-delivered?): not run again")
        return {}

    workspace = pathlib.Path(tempfile.mkdtemp(prefix="dcexport-"))
    work_dir, archive_path = workspace / "bundle", workspace / f"{tid}.dcexport"
    try:
        # 1. Stream the collection into the bundle tree, then archive it (temp only — nothing public).
        exporter = CollectionExporter(
            database.transfer,
            docforge_version=settings.docforge_version,
            created_at=datetime.now(UTC).isoformat(),
            compression=settings.export_compression,
            progress=_log_progress,
        )
        manifest = await exporter.build(cid, work_dir)
        await database.transfer_tracker.report_progress(tid, "archive", 90)
        BundleArchive.pack(work_dir, archive_path, settings.export_compression)

        # 2. Publish the finished object ATOMICALLY — the key becomes valid only once the PUT lands.
        key = f"{settings.export_bundle_prefix}/{tid}.dcexport"
        size = await database.transfer.publish_bundle(key, archive_path, _BUNDLE_CONTENT_TYPE)

        # 3. Stamp the durable artifact reference + counts, then close the tracking row.
        counts = manifest.counts.model_dump()
        expires_at = (
            datetime.now(UTC) + timedelta(seconds=settings.export_ttl_seconds)
            if settings.export_ttl_seconds > 0
            else None
        )
        stamped = await database.transfer_tracker.set_artifact(
            tid,
            s3_key=key,
            size_bytes=size,
            format_version=manifest.format_version,
            dense_dim=manifest.dense_dim,
            counts=counts,
            expires_at=expires_at,
        )
        if not stamped:
            # Reaped meanwhile: no row references the object, so no GC would ever reclaim it.
            CONTEXT.logger.warning(f"Export {tid} was reaped before it finished; dropping {key}")
            await database.transfer.delete_bundle(key)
            return {}
        await database.transfer_tracker.mark_done(
            tid, datetime.now(UTC), collection_id=cid, counts=counts
        )
        CONTEXT.logger.info(
            f"Exported collection {collection_id} → {key} "
            f"({size} bytes, {counts.get('documents', 0)} docs, {counts.get('points', 0)} points)"
        )
        return {
            "s3_key": key,
            "size_bytes": size,
            "format_version": manifest.format_version,
            "dense_dim": manifest.dense_dim,
            "counts": counts,
        }
    except Exception as exc:
        CONTEXT.logger.exception(f"Export failed for collection {collection_id}: {exc}")
        await database.transfer_tracker.mark_failed(
            tid, f"{type(exc).__name__}: {exc}", datetime.now(UTC)
        )
        raise
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


async def import_collection(
    ctx: dict[str, Any],
    s3_key: str,
    transfer_id: str,
    target_name: str | None = None,
    granting_key_id: str | None = None,
) -> dict[str, Any]:
    """
    Import a `.dcexport` bundle from S3 as a BRAND-NEW collection (no recompute, id-preserving).

    Args:
        ctx (dict): arq's context dict (unused — services live on CONTEXT).
        s3_key (str): The bundle object's key in S3.
        transfer_id (str): The pre-created ``collection_transfer`` row driving status.
        target_name (str | None): Optional name for the new collection (collision → renamed).
        granting_key_id (str | None): The creating key's id (UUID as string) to grant ownership of
            the imported collection, or None for a full-access / keyless caller. Applied once the
            collection exists (best-effort) so a list-scoped CREATE key can reach what it imported.

    Returns:
        dict: ``{collection_id, collection_name, counts}`` — also stamped on the tracking row.
    """
    database = CONTEXT.database
    tid, started_at = uuid.UUID(transfer_id), datetime.now(UTC)
    if not await database.transfer_tracker.mark_running(tid, started_at):
        CONTEXT.logger.warning(f"Import {tid} is no longer pending (re-delivered?): not run again")
        return {}

    workspace = pathlib.Path(tempfile.mkdtemp(prefix="dcimport-"))
    archive_path, extract_dir = workspace / "bundle.dcexport", workspace / "extracted"
    # The complete collection once the importer returns, and whether the row reached DONE: together
    # they say what an interruption at any point must undo.
    built: uuid.UUID | None = None
    done = False
    try:
        # 1. Download + extract, then VALIDATE (manifest + per-file checksums) BEFORE any write.
        await database.transfer.download_bundle(s3_key, archive_path)
        extract_dir.mkdir(parents=True, exist_ok=True)
        # Decompression-bomb guard: bound the extracted size to a multiple of the (already
        # upload-capped) compressed size, and cap the member count — a hostile high-ratio bundle is
        # refused mid-extraction instead of filling the worker's disk.
        settings = CONTEXT.jobs_settings.transfer
        max_uncompressed = archive_path.stat().st_size * settings.import_max_decompression_ratio
        BundleArchive.unpack(
            archive_path,
            extract_dir,
            max_uncompressed_bytes=max_uncompressed,
            max_members=settings.import_max_members,
        )
        reader = BundleReader(extract_dir)
        manifest = reader.validate()
        await database.transfer_tracker.report_progress(tid, "restore", 10)

        # 2. Version-dispatched, transactional restore (rolls the new collection back on any failure).
        #    The new collection's id is recorded on the row the moment it exists (reaper rollback).
        #    A row reaped meanwhile refuses it, and the importer then rolls its collection back.
        async def _record_created(collection_id: uuid.UUID) -> None:
            if not await database.transfer_tracker.attach_collection(tid, collection_id):
                raise RuntimeError("the transfer was reaped while the import was running")

        importer = get_importer(
            manifest.format_version,
            database.transfer,
            reader,
            progress=_log_progress,
            on_created=_record_created,
        )
        result = await importer.run(target_name)
        built = result.collection_id

        # The counts snapshot also names the provider keys imported blank (only when there are any).
        counts: dict[str, Any] = dict(result.counts)
        if result.secrets_to_reenter:
            counts["secrets_to_reenter"] = result.secrets_to_reenter
        done = await database.transfer_tracker.mark_done(
            tid,
            datetime.now(UTC),
            collection_id=result.collection_id,
            collection_name=result.collection_name,
            counts=counts,
        )
        if not done:
            # Reaped while restoring: the row is FAILED, so the collection must not stay as if done.
            CONTEXT.logger.error(f"Import {tid} was reaped before it finished; undoing it")
            await _discard_import(tid, result.collection_id, started_at)
            return {}

        # 3. Grant the creating key ownership of the imported collection (list-scoped CREATE keys;
        #    the façade no-ops on a wildcard / full-access key). Best-effort AFTER the transfer is
        #    DONE: the collection already exists, so a grant failure must NOT fail an otherwise
        #    successful import — it is logged and root can repair the scope.
        if granting_key_id is not None:
            await _grant_imported_collection(granting_key_id, result.collection_id)

        # 4. The staged bundle is fully consumed — reclaim it so it does not leak in S3 forever (the
        #    transfer GC sweeps only EXPORT artifacts). Best-effort: a failed cleanup must never fail
        #    an import that already succeeded. Only done on success, where no arq retry can re-run and
        #    need to re-download it (a failed import keeps its staging object for a possible retry).
        try:
            await database.transfer.delete_bundle(s3_key)
        except Exception as cleanup_exc:  # noqa: BLE001 — cleanup must not break a successful import
            CONTEXT.logger.warning(f"Could not delete staged import bundle {s3_key}: {cleanup_exc}")

        CONTEXT.logger.info(
            f"Imported bundle {s3_key} → collection {result.collection_id} "
            f"('{result.collection_name}')"
        )
        return {
            "collection_id": str(result.collection_id),
            "collection_name": result.collection_name,
            "counts": counts,
        }
    except Exception as exc:
        CONTEXT.logger.exception(f"Import failed for bundle {s3_key}: {exc}")
        if not done:
            await _close_failed_import(tid, f"{type(exc).__name__}: {exc}", built, started_at)
        raise
    except BaseException as exc:
        # A cancellation after DONE (during the grant or the cleanup) leaves the import as it is.
        CONTEXT.logger.warning(f"Import of bundle {s3_key} interrupted: {type(exc).__name__}")
        if not done:
            await _close_failed_import(tid, _interruption_message(exc), built, started_at)
        raise
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


__all__ = ["export_collection", "import_collection"]
