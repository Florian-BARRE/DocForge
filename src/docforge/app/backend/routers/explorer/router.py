# ====== Code Summary ======
# The document explorer router — the single explorer router the app registers: the pure-READ surface
# behind a collection (the admission WRITE path lives in the documents router; this one only browses
# and removes). It uses explicit full paths (no router prefix, so it can own both
# /collections/{id}/documents and /documents/{id}/...). This module owns the catalogue list and
# mounts, in order, the document facts routes (document_routes.py), the content views and chunks
# (view_routes.py) and the writes — chunk toggles and the coherent delete (write_routes.py). Every
# unknown id is an explicit 404.

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException, Query

# ====== Internal Project Imports ======
from config import RUNTIME_CONFIG

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import Capability, require
from ...libs.collection_ref import CollectionRef
from ...utils.error_handling import auto_handle_errors
from .document_routes import router as document_router
from .helpers import ExplorerHelpers
from .models import DocumentListItem
from .view_routes import router as view_router
from .write_routes import router as write_router

catalogue_router = APIRouter(tags=["explorer"])


@catalogue_router.get(
    "/collections/{collection_id}/documents",
    response_model=list[DocumentListItem],
    dependencies=[Depends(require(Capability.READ_TEXT))],
)
@auto_handle_errors
async def list_documents(
    collection_id: CollectionRef,
    limit: int = Query(
        # Read at import, not injected: this default is part of the OpenAPI contract, fixed when the
        # route is declared (before the composition root runs); the per-request clamp is injected.
        default=RUNTIME_CONFIG.CORPUS_MAX_PAGE_SIZE,
        ge=1,
        description="Max documents to return (clamped to the server page ceiling). Returning exactly "
        "this many signals more may exist — page with 'offset' (or use the corpus grid for filtering).",
    ),
    offset: int = Query(
        default=0, ge=0, description="Documents to skip (paging; 0 = the first page)."
    ),
) -> list[DocumentListItem]:
    """
    Return one bounded page of a collection's documents, newest first — the browse catalogue.

    Bounded to avoid loading a 100k-document collection into memory in one call: ``limit`` is clamped
    to the server page ceiling and defaults to it, and ``offset`` pages the id-stabilised order. For
    filtered/sorted access at scale, use the corpus grid (``POST /collections/{id}/documents/query``).

    Returns:
        list[DocumentListItem]: One row per document (at most ``limit``); 404 when the collection is
        unknown.
    """
    # 1. The collection must exist — an empty list would otherwise hide a bad id.
    collection = await CONTEXT.database.collections.get(collection_id)
    if collection is None:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found.")

    # 2. Clamp the page size to the server ceiling, then read one bounded page.
    bounded_limit = min(limit, CONTEXT.route_settings.paging.corpus_max_page_size)
    documents = await CONTEXT.database.documents.list_for_collection(
        collection_id, limit=bounded_limit, offset=offset
    )

    # 3. No title_field → the display title IS the parsed title (no extra reads). Otherwise bulk-load
    #    the page's metadata once (no N+1) and resolve each row's display title.
    if not collection.title_field:
        return [ExplorerHelpers.list_item(document) for document in documents]
    names = ExplorerHelpers.field_names(
        await CONTEXT.database.collections.get_schema(collection_id)
    )
    metadata = await CONTEXT.database.documents.get_metadata_for_documents(
        [document.id for document in documents]
    )
    return [
        ExplorerHelpers.list_item(
            document,
            ExplorerHelpers.display_title(
                document, metadata.get(document.id, []), names, collection.title_field
            ),
        )
        for document in documents
    ]


router = APIRouter()

# The catalogue list goes FIRST, then the document, view and write routes, so the routes (and the
# OpenAPI paths) keep their historical registration order.
router.include_router(catalogue_router)
router.include_router(document_router)
router.include_router(view_router)
router.include_router(write_router)


__all__ = ["router"]
