# ====== Code Summary ======
# Explorer write routes — the reversible chunk searchability toggles (one chunk, or several in one
# call) and the coherent cross-store delete of a document. Each mutation is scope-gated by the
# owning collection before the façade is called.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, Capability, require
from ...utils.error_handling import auto_handle_errors
from .guards import ExplorerGuards
from .helpers import ExplorerHelpers
from .models import (
    BulkChunkEnabledPatch,
    BulkChunkEnabledResponse,
    ChunkEnabledPatch,
    ChunkEnabledResult,
)

router = APIRouter(tags=["explorer"])


@router.patch("/chunks/{chunk_id}/enabled", response_model=ChunkEnabledResult)
@auto_handle_errors
async def set_chunk_enabled(
    chunk_id: uuid.UUID,
    patch: ChunkEnabledPatch,
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> ChunkEnabledResult:
    """
    Toggle one chunk's searchability (reversible, no re-embed).

    Sets the chunk's enabled_override; the facade recomputes the effective state and flips the
    chunk's Qdrant point payload. A chunk that was never embedded has no point to flip and comes
    back with reindex_required=True (it stays non-searchable until a later on-demand embed).

    Returns:
        ChunkEnabledResult: The recomputed state + reindex flag; 404 when the chunk is unknown.
    """
    # 1. Scope the mutation by the chunk's owning collection (403 for a foreign scoped key).
    await ExplorerGuards.assert_chunk_scope([chunk_id], principal)

    # 2. The facade toggles the (single) chunk; an empty result means the id never existed.
    result = await CONTEXT.database.enablement.set_chunks_enabled([chunk_id], patch.enabled)
    if not result.outcomes:
        raise HTTPException(status_code=404, detail=f"Chunk {chunk_id} not found.")

    # 3. Shape the single outcome, carrying the Postgres-committed-but-Qdrant-pending signal (Postgres
    #    is the truth; a pending Qdrant sync heals on a re-run/backfill — never reported as a clean OK).
    return ExplorerHelpers.chunk_toggle(
        result.outcomes[0],
        search_sync_pending=result.search_sync_pending,
        search_sync_error=ExplorerHelpers.served_sync_error(result.search_sync_error, principal),
    )


@router.patch("/chunks/enabled", response_model=BulkChunkEnabledResponse)
@auto_handle_errors
async def set_chunks_enabled(
    patch: BulkChunkEnabledPatch,
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> BulkChunkEnabledResponse:
    """
    Toggle several chunks' searchability to the same state in one call (the UI multi-select).

    Unknown ids are reported in ``not_found`` rather than failing the whole request; each known
    chunk carries its own reindex_required flag (a never-embedded chunk being enabled).

    Returns:
        BulkChunkEnabledResponse: The per-chunk outcomes plus the ids that matched no chunk.
    """
    # 1. Scope the mutation — a scoped key may not touch a chunk in a collection it does not own.
    await ExplorerGuards.assert_chunk_scope(patch.chunk_ids, principal)

    # 2. Toggle all requested chunks in one facade call.
    result = await CONTEXT.database.enablement.set_chunks_enabled(patch.chunk_ids, patch.enabled)

    # 3. The ids that resolved to no chunk (requested minus returned).
    found = {outcome.chunk_id for outcome in result.outcomes}
    not_found = [str(chunk_id) for chunk_id in patch.chunk_ids if chunk_id not in found]

    # 4. Shape the per-chunk outcomes and the gap, plus the request-level search-store sync signal
    #    (Postgres committed; a pending Qdrant sync heals on a re-run/backfill — never a false OK).
    return BulkChunkEnabledResponse(
        results=[ExplorerHelpers.chunk_toggle(outcome) for outcome in result.outcomes],
        not_found=not_found,
        search_sync_pending=result.search_sync_pending,
        search_sync_error=ExplorerHelpers.served_sync_error(result.search_sync_error, principal),
    )


@router.delete("/documents/{document_id}", status_code=204)
@auto_handle_errors
async def delete_document(
    document_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> None:
    """
    Delete a document everywhere (Qdrant points, PG cascade, orphan-only blob purge); 404 unknown.
    """
    # 1. Load + scope-gate the document first (404 unknown, 403 for a foreign scoped key) so a
    #    scoped key can never delete across tenants.
    await ExplorerGuards.require_document(document_id, principal)

    # 2. The facade runs the coherent cross-store deletion; False means the id never existed.
    deleted = await CONTEXT.database.documents.delete(document_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")
    CONTEXT.logger.info(f"Document {document_id} deleted")


__all__ = ["router"]
