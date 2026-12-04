# ====== Code Summary ======
# Explorer routes for one document's facts and structure — its detail (facts, resolved metadata,
# display title, the failure reason of a non-successful run and the wait of a parked one), its pages,
# its full IR and its ingestion provenance. Every route goes through the document existence + scope guard first.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import Document, DocumentStatus

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, Capability, require
from ...libs.error_redaction import JobErrorDisclosure
from ...utils.error_handling import auto_handle_errors
from ..jobs.models import JobWait
from ..jobs.models_trace import JobEvent
from .guards import ExplorerGuards
from .helpers import ExplorerHelpers
from .models import DocumentDetail, PageInfo
from .models_ir import DocumentIRModel, DocumentProvenance

router = APIRouter(tags=["explorer"])


async def _failure_reason(document: Document, principal: AuthPrincipal) -> str | None:
    """Return the failing job's error for a non-successful document, else None.

    The failure reason lives on the ingestion ``job.error``, never on the document row. Only a
    terminal-unsuccessful document (failed/cancelled) carries one; a done or in-flight document has
    nothing to explain and returns None without a job lookup.
    """
    # 1. Only failed/cancelled documents have a reason to surface — skip the query otherwise.
    if document.status not in (DocumentStatus.FAILED, DocumentStatus.CANCELLED):
        return None

    # 2. The reason is the latest job's error message (may be absent for a bare cancel), served as
    #    its public category to a caller without read_technical (same rule as GET /jobs/{id}).
    job = await CONTEXT.database.jobs.get_latest_for_document(document.id)
    if job is None:
        return None
    return JobErrorDisclosure.for_principal(
        job.error,
        error_type=job.error_type,
        job_id=str(job.id),
        status=str(getattr(job.status, "value", job.status)),
        principal=principal,
    )


async def _wait(document: Document) -> JobWait | None:
    """Return the wait of a WAITING document's parked job, else None.

    Like the failure reason, the wait lives on the ingestion job; only a waiting document has one,
    so any other status returns None without a job lookup.
    """
    # 1. Only a waiting document is parked — skip the query otherwise.
    if document.status != DocumentStatus.WAITING:
        return None
    # 2. Its latest job is the parked one (a document has one live job); None if it moved on.
    job = await CONTEXT.database.jobs.get_latest_for_document(document.id)
    return JobWait.from_row(job) if job is not None else None


@router.get("/documents/{document_id}", response_model=DocumentDetail)
@auto_handle_errors
async def get_document(
    document_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.READ_TEXT)),
) -> DocumentDetail:
    """
    Return one document's full facts and its resolved document-level metadata.

    Returns:
        DocumentDetail: Facts + metadata (field names joined from the schema), plus the failure
        reason for a non-successful run and the wait of a parked one; 404 when unknown.
    """
    # 1. The document (404 guard + collection-scope gate) — its collection scopes the schema lookup.
    document = await ExplorerGuards.require_document(document_id, principal)

    # 2. Resolve field ids to names via the collection schema, then map the values.
    schema = await CONTEXT.database.collections.get_schema(document.collection_id)
    rows = await CONTEXT.database.documents.get_metadata(document_id)
    names = ExplorerHelpers.field_names(schema)

    # 3. For a non-successful document, surface WHY from its latest job (the reason lives on the job,
    #    not the document) so the detail page can explain the failure instead of a bare status.
    failure_reason = await _failure_reason(document, principal)
    wait = await _wait(document)

    # 4. The display title follows the collection's title_field (read-time, no re-ingest).
    collection = await CONTEXT.database.collections.get(document.collection_id)
    title_field = collection.title_field if collection is not None else None
    return ExplorerHelpers.detail(
        document,
        ExplorerHelpers.metadata_values(rows, names),
        failure_reason=failure_reason,
        wait=wait,
        display_title=ExplorerHelpers.display_title(document, rows, names, title_field),
    )


@router.get("/documents/{document_id}/pages", response_model=list[PageInfo])
@auto_handle_errors
async def get_document_pages(
    document_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> list[PageInfo]:
    """
    Return a document's pages, in order — geometry, routing and the render blob reference.

    Returns:
        list[PageInfo]: One row per page; 404 when the document is unknown.
    """
    # 1. Existence + scope guard, then the ordered pages.
    await ExplorerGuards.require_document(document_id, principal)
    pages = await CONTEXT.database.documents.get_pages(document_id)
    return [ExplorerHelpers.page(page) for page in pages]


@router.get("/documents/{document_id}/ir", response_model=DocumentIRModel)
@auto_handle_errors
async def get_document_ir(
    document_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> DocumentIRModel:
    """
    Return the document's FULL IR in one payload — blocks, tables, figures and enrichments.

    Returns:
        DocumentIRModel: The whole canonical IR (can be large); 404 when the document is unknown.
    """
    # 1. Existence + scope guard, then the whole IR bundle.
    await ExplorerGuards.require_document(document_id, principal)
    bundle = await CONTEXT.database.documents.get_ir(document_id)
    return ExplorerHelpers.ir(bundle)


@router.get("/documents/{document_id}/provenance", response_model=DocumentProvenance)
@auto_handle_errors
async def get_document_provenance(
    document_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> DocumentProvenance:
    """
    Return a document's ingestion provenance — the parser/model pipeline that produced its IR + chunks.

    The provenance IS the last SUCCESSFUL ingestion job's per-stage trace (which parser/model ran at
    each stage, with timing and any token/cost). It is keyed on the latest DONE run — the one that
    actually produced the IR/chunks on display — so a later FAILED or still-running re-ingest never
    shadows it with a run that yielded nothing. When no successful run survives (only failures, or the
    completed job was reaped/expired), ``available`` is False and ``stages`` is empty — the IR still
    stands, only its run timeline could not be recovered.

    Returns:
        DocumentProvenance: The pipeline version and the ordered stage trace; 404 when unknown.
    """
    # 1. Existence + scope guard, then the document's most recent SUCCESSFUL ingestion job (the run
    #    that produced the current persisted IR — never a later FAILED run that produced nothing).
    document = await ExplorerGuards.require_document(document_id, principal)
    job = await CONTEXT.database.jobs.get_latest_successful_for_document(document_id)

    # 2. When a job survives, fold its stage-event rows into the ordered trace.
    stages: list[JobEvent] = []
    if job is not None:
        events = await CONTEXT.database.jobs.list_events(job.id)
        stages = [JobEvent.from_row(event) for event in events]

    # 3. Assemble the provenance envelope (available=False when no job row remained).
    return DocumentProvenance(
        document_id=str(document_id),
        pipeline_version=document.pipeline_version,
        job_id=None if job is None else str(job.id),
        available=job is not None,
        stages=stages,
    )


__all__ = ["router"]
