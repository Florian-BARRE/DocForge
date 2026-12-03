# ====== Code Summary ======
# ExplorerGuards — the request guards every explorer route group shares: the document existence +
# collection-scope gate (404 unknown, 403 foreign), the chunk collection-scope gate for the chunk
# toggles, and the validation of a view's ``pages`` selector (422). The collection is never in a
# document- or chunk-keyed path, so the path-scope gate cannot see it: these guards close that gap.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from fastapi import HTTPException

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import Document

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, AuthzGuard
from ...libs.reading import PageRangeError, PageRangeParser


class ExplorerGuards:
    """Static request guards shared by the explorer's route modules."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ExplorerGuards is a static-only class and cannot be instantiated.")

    @staticmethod
    async def require_document(document_id: uuid.UUID, principal: AuthPrincipal) -> Document:
        """Fetch a document (404 unknown) then enforce the caller's collection scope (403 foreign).

        The collection is not in the path here, so the path-scope gate cannot see it — every
        document-keyed route funnels through this guard to close the cross-tenant read gap. Full-access
        keys no-op inside the helper, so root and AUTH_ENABLED=false are unaffected.
        """
        # 1. Existence first — an unknown id is a 404 regardless of scope.
        document = await CONTEXT.database.documents.get(document_id)
        if document is None:
            raise HTTPException(status_code=404, detail=f"Document {document_id} not found.")

        # 2. Scope the read/write by the document's own collection.
        AuthzGuard.assert_collection_scope(principal, str(document.collection_id))
        return document

    @staticmethod
    async def assert_chunk_scope(chunk_ids: list[uuid.UUID], principal: AuthPrincipal) -> None:
        """Enforce that the caller owns every collection the target chunks belong to (no-op for root).

        A scoped key may mutate a chunk only through a collection it owns; a chunk in any foreign
        collection fails the whole request with 403. Unknown ids resolve to no collection and are left
        for the handler's own not-found reporting.
        """
        # 1. Full access bypasses scoping (skip the lookup entirely).
        if principal.is_full_access:
            return

        # 2. Every distinct owning collection of the targeted chunks must be in the key's scope.
        collections = await CONTEXT.database.documents.collections_for_chunks(chunk_ids)
        for collection_id in collections:
            AuthzGuard.assert_collection_scope(principal, collection_id)

    @staticmethod
    def selected_pages(pages: str | None, document: Document) -> list[int] | None:
        """Validate a view's ``pages`` selector against the document (422 naming its page count)."""
        # 1. No selector → the whole document (the pre-selector default, unchanged).
        if pages is None:
            return None

        # 2. Parse + bound-check; a malformed or out-of-range selector is the caller's error.
        try:
            return PageRangeParser.parse(pages, document.page_count or 0)
        except PageRangeError as exc:
            raise HTTPException(status_code=422, detail=str(exc))


__all__ = ["ExplorerGuards"]
