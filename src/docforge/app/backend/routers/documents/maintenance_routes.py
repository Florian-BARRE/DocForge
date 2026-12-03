# ====== Code Summary ======
# Per-document maintenance routes of the documents router — the searchability toggle, the re-ingest
# of the stored original, the in-place metadata value edit and the trace-payload purge. The
# collection is never in these paths, so each route loads the document first and enforces the
# caller's collection scope before it mutates anything.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException, Query

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import (
    IndexRebuildActiveError,
    MetadataEditNotFoundError,
    MetadataValidationError,
    ReingestOutcome,
)

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, AuthzGuard, Capability, require
from ...libs.index_rebuild import IndexRebuildGuards
from ...libs.reingest import ReplayGuard
from ...utils.error_handling import auto_handle_errors
from ...utils.ingest_enqueuer import IngestEnqueuer
from ..collections.models_maintenance import TracePurgeResult
from .models import (
    DocumentEnabledResponse,
    EnabledPatch,
    MetadataUpdateResponse,
    MetadataValuesPatch,
    UploadAccepted,
)

router = APIRouter(prefix="/documents", tags=["documents"])


@router.patch(
    "/{document_id}/enabled",
    response_model=DocumentEnabledResponse,
)
@auto_handle_errors
async def set_document_enabled(
    document_id: uuid.UUID,
    patch: EnabledPatch,
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> DocumentEnabledResponse:
    """
    Toggle a document's searchability (reversible, no re-ingest) — a single Postgres flag.

    Search excludes a disabled document's chunks via a bounded exclusion fed from this flag, so no
    Qdrant point is touched here (no per-chunk fan-out).

    Returns:
        DocumentEnabledResponse: The document id and its new state; 404 when the document is unknown.
    """
    # 1. The collection is not in the path, so the path-scope gate cannot see it — load the document
    #    to resolve its collection and enforce the caller's scope (404 unknown, 403 foreign) BEFORE
    #    mutating another tenant's searchability. Full-access keys no-op inside the guard.
    document = await CONTEXT.database.documents.get(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    AuthzGuard.assert_collection_scope(principal, str(document.collection_id))

    # 2. The facade flips documents.enabled; False means the UPDATE matched no row — the document was
    #    deleted in the race window between the scope pre-load and here (a concurrent delete / a
    #    collection-transfer rollback), so surface the 404 rather than a false-positive 200.
    existed = await CONTEXT.database.enablement.set_document_enabled(document_id, patch.enabled)
    if not existed:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")

    # 3. Echo the applied state.
    return DocumentEnabledResponse(document_id=str(document_id), enabled=patch.enabled)


@router.post(
    "/{document_id}/reingest",
    response_model=UploadAccepted,
    status_code=202,
)
@auto_handle_errors
async def reingest_document(
    document_id: uuid.UUID,
    force: bool = Query(
        default=False,
        description="Bypass the stage cache and recompute every stage from scratch (no cache "
        "read/write). Use to rebuild after a code change that did not bump a node's CACHE_VERSION.",
    ),
    replay_from: str | None = Query(
        default=None,
        description="Replay only this post-IR stage and its downstream from the document's persisted "
        "IR (no re-parse) — enrich, chunk, metagen_chunk, metagen_document or embed, as the "
        "collection's pipeline allows (422 lists the allowed stages). Only the downstream layers "
        "(enrichments / chunks / generated metadata / vectors) are replaced. Omit for a full run.",
    ),
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> UploadAccepted:
    """
    Re-run ingestion on an existing document — no delete-and-re-upload.

    The original bytes are already stored (content-addressed) and the worker refetches them, so
    re-uploading the same file is refused as a duplicate; this re-processes the stored original with
    the collection's CURRENT pipeline (and the current engine) instead. The run is idempotent — the
    previous chunks/IR/pages are purged and the vectors overwritten — and the user-declared metadata
    survives. Poll the returned job for progress. ``force=true`` recomputes every stage (no cache).
    ``replay_from=<stage>`` re-runs only that stage and its downstream on the persisted IR.

    Returns:
        UploadAccepted: The document id and the new ingestion job id (202); 404 when unknown.
    """
    # 1. The collection is not in the path — load the document to resolve its collection and enforce
    #    the caller's scope BEFORE minting a paid job, so a scoped key cannot spend another tenant's
    #    provider budget by id (404 unknown, 403 foreign; full-access keys no-op inside the guard).
    document = await CONTEXT.database.documents.get(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    AuthzGuard.assert_collection_scope(principal, str(document.collection_id))

    # 1b. Refuse (409 rebuild_index_required) before minting a paid run whose chunk points the store
    #     would reject — a reingest cannot add a missing chunk-scope semantic/lexical vector.
    await IndexRebuildGuards.assert_chunk_vectors_declared(CONTEXT.database, document.collection_id)

    # 1c. A replay must be honourable by THIS pipeline (422 names why + the allowed stages).
    if replay_from is not None:
        collection = await CONTEXT.database.collections.get(document.collection_id)
        ReplayGuard.assert_replayable(collection, replay_from)

    # 2. Admit a fresh run. NOT_FOUND = unknown document (404); ALREADY_ACTIVE = a run is already
    #    queued/executing (409) — minting a second concurrent job would interleave the two runs'
    #    Qdrant upsert + stale-point purge and strand orphan points, so refuse rather than duplicate.
    try:
        result = await CONTEXT.database.ingestion.reingest(document_id, replay_from=replay_from)
    except IndexRebuildActiveError as exc:
        raise IndexRebuildGuards.active_conflict(exc)
    if result.outcome is ReingestOutcome.NOT_FOUND:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    if result.outcome is ReingestOutcome.NOT_REPLAYABLE:
        raise ReplayGuard.not_replayable(document_id)
    if result.outcome is ReingestOutcome.ALREADY_ACTIVE:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Document {document_id} already has an active ingestion job "
                f"({result.active_job_id}); wait for it to finish or cancel it before re-ingesting."
            ),
        )

    # 3. Hand over to the worker — it refetches the original by source_hash and re-runs the pipeline,
    #    reading the collection's per-collection job timeout itself for the engine's run timeout. A
    #    queue failure marks the fresh job FAILED (never an orphan PENDING) and surfaces as a 503.
    document, job = result.document, result.job
    enqueued = await IngestEnqueuer.enqueue(
        CONTEXT.queue, CONTEXT.database.jobs, str(document.id), str(job.id), force=force
    )
    if not enqueued:
        raise HTTPException(
            status_code=503,
            detail=(
                f"Re-ingestion of document {document.id} could not be queued; the job is marked "
                f"failed. Retry once the queue is reachable."
            ),
        )
    CONTEXT.logger.info(
        f"Re-ingest enqueued for {document.id} (job {job.id}, force={force}, "
        f"replay_from={replay_from})"
    )
    return UploadAccepted(document_id=str(document.id), job_id=str(job.id))


@router.patch(
    "/{document_id}/metadata",
    response_model=MetadataUpdateResponse,
)
@auto_handle_errors
async def update_document_metadata(
    document_id: uuid.UUID,
    patch: MetadataValuesPatch,
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> MetadataUpdateResponse:
    """
    Edit a document's metadata VALUES in place — no re-ingest, chunk content untouched.

    The cheap per-document value edit: the new values are validated against the collection's schema,
    written to Postgres, and the filterable Qdrant payloads are repainted synchronously (instant, no
    embed). When a CHANGED field feeds a named vector (semantic/lexical), a lightweight worker job is
    enqueued to re-embed ONLY the short metadata values onto the document's points — the index
    signature is unchanged, so this never triggers a reindex. Accepts DOCUMENT-scope USER and
    GENERATED fields (a GENERATED override is overwritten again on the next reingest/metagen);
    chunk-scope and unknown fields are rejected with 422.

    Returns:
        MetadataUpdateResponse: The fields that actually changed, whether a re-embed was queued, and
            the reconciliation job id (set when a semantic/lexical field changed or a filterable
            repaint needs repair; null otherwise); 404 when the document is unknown.
    """
    # 1. The collection is not in the path — load the document to resolve its collection and enforce
    #    the caller's scope (404 unknown, 403 foreign) BEFORE mutating another tenant's metadata.
    document = await CONTEXT.database.documents.get(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    AuthzGuard.assert_collection_scope(principal, str(document.collection_id))

    # 2. Validate + write the values and repaint the filterable payloads synchronously. A bad field
    #    is a 422 (naming each offending field); a document that vanished in the race window is a 404.
    try:
        result = await CONTEXT.database.metadata_edit.update_document_metadata(
            document_id, patch.values
        )
    except MetadataEditNotFoundError:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    except MetadataValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)

    # 3. Schedule the per-document reconciliation job when a changed semantic/lexical field needs its
    #    named vectors re-embedded (a provider/spend call, never in the request) OR when the inline
    #    filterable repaint failed (the job re-runs it as the durable repair). A TRACKED job row is
    #    pre-created first (kind=metadata_sync) and its id handed to the worker as a task argument —
    #    so the returned job_id is pollable via GET /jobs/{id} and the UI can watch it complete, unlike
    #    arq's own internal id. Best-effort: the value edit is already committed (the source of truth),
    #    so a job-row/Redis hiccup here must NOT surface it as a 500 — log and report no job.
    job_id: str | None = None
    if result.reembed_fields or result.filter_repaint_failed:
        tracked_job_id: uuid.UUID | None = None
        try:
            tracked_job_id = await CONTEXT.database.jobs.create_metadata_sync(
                document_id, document.collection_id
            )
            job_id = await CONTEXT.queue.enqueue_document_metadata_sync(
                str(document_id), str(tracked_job_id)
            )
        except Exception:
            CONTEXT.logger.error(
                f"Failed to create/enqueue the metadata reconciliation job for {document_id} after "
                f"the edit committed — Qdrant may stay stale until a retry or a collection backfill",
                exc_info=True,
            )
            # If the tracked row was minted but the enqueue failed, abandon it: a PENDING metadata_sync
            # row holds the uq_job_active_per_document lock (wedging the next edit/reingest) and is never
            # reaped (reap queries are RUNNING-only), so it must be failed here to free the document.
            # The cleanup is itself best-effort — the value edit is committed, so a cleanup hiccup must
            # not surface as a 500 either (the row then stays until a manual retry frees it).
            if tracked_job_id is not None and job_id is None:
                try:
                    await CONTEXT.database.jobs.abandon(
                        tracked_job_id,
                        "enqueue failed: the metadata re-sync task could not be scheduled",
                    )
                except Exception:
                    CONTEXT.logger.error(
                        f"Failed to abandon the orphaned metadata_sync job {tracked_job_id} for "
                        f"{document_id} — it may hold the active-job lock until a manual retry",
                        exc_info=True,
                    )

    CONTEXT.logger.info(
        f"Updated metadata on {document_id}: {result.updated_fields} (reembed job {job_id or 'none'})"
    )
    return MetadataUpdateResponse(
        updated_fields=result.updated_fields,
        reembedding=bool(result.reembed_fields),
        reembed_fields=result.reembed_fields,
        job_id=job_id,
    )


@router.post(
    "/{document_id}/trace-payloads/purge",
    response_model=TracePurgeResult,
)
@auto_handle_errors
async def purge_document_trace_payloads(
    document_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> TracePurgeResult:
    """
    Reclaim every stored full execution-trace payload of a single document's jobs (the heavy bytes).

    The document-scoped analogue of the collection purge: frees the object-store space the opt-in
    ``trace_verbosity='full'`` tier accumulates under each of the document's jobs
    (``trace/{job_id}/``) and clears the stage-event refs. Only TERMINAL jobs are reclaimed — an
    in-flight (pending/running) job is skipped and reclaimed once it terminates. Idempotent — a
    document that stored nothing returns zeros, NOT a 404 — and best-effort, so a storage error is
    swallowed rather than surfaced.

    Returns:
        TracePurgeResult: jobs considered + object-store objects deleted; 404 only when the document
            itself does not exist.
    """
    # 1. The collection is not in the path — load the document to resolve its collection and enforce
    #    the caller's scope (404 unknown, 403 foreign) BEFORE reclaiming another tenant's payloads.
    document = await CONTEXT.database.documents.get(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    AuthzGuard.assert_collection_scope(principal, str(document.collection_id))

    # 2. Best-effort purge across the document's jobs (façade owns postgres+s3; never raises).
    purged_jobs, deleted_objects = await CONTEXT.database.trace_payloads.purge_for_document(
        document_id
    )
    CONTEXT.logger.info(
        f"Purged trace payloads for document {document_id}: "
        f"{purged_jobs} job(s), {deleted_objects} object(s)"
    )
    return TracePurgeResult(purged_jobs=purged_jobs, deleted_objects=deleted_objects)


__all__ = ["router"]
