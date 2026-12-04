# ====== Code Summary ======
# The jobs router — READ-ONLY ingestion status: the worker writes the job row (running,
# progress per node, done/failed with the error verbatim); the backend only serves it.
# This module owns the job listing (``GET /jobs``) and assembles the router the app registers: the
# listing first, then the monitoring reads (monitoring_routes.py), the per-job trace and live feed
# (trace_routes.py) and the single-job status and cancel action (job_routes.py), in that order — the
# ``/{job_id}`` routes must come after the fixed paths so ``/jobs/queue`` never parses as a job id.

# ====== Standard Library Imports ======
from datetime import datetime
from typing import Literal

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, Query

# ====== Internal Project Imports ======
from config import RUNTIME_CONFIG
from shared_libs.services.db.postgresql.tables import JobStatus as JobStatusEnum

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, Capability, require
from ...libs.collection_ref import OptionalCollectionRefQuery
from ...libs.error_redaction import JobErrorDisclosure
from ...utils.error_handling import auto_handle_errors
from .helpers import JobScopeHelpers
from .job_routes import router as job_router
from .models import JobPage, JobStatus
from .monitoring_routes import router as monitoring_router
from .trace_routes import router as trace_router

listing_router = APIRouter(prefix="/jobs", tags=["jobs"])


@listing_router.get("", response_model=JobPage)
@auto_handle_errors
async def list_jobs(
    collection_id: OptionalCollectionRefQuery,
    status: list[Literal["pending", "running", "waiting", "done", "failed", "cancelled"]]
    | None = Query(
        default=None,
        description="Filter to these job statuses (repeat the param to pass several). Omit for all.",
    ),
    stage: str | None = Query(
        default=None,
        description="Filter to jobs in this stage (the node's current_stage) — the triage 'stage' "
        "facet. Omit for all stages.",
    ),
    error_type: str | None = Query(
        default=None,
        description="Filter to jobs with this structured failure class (e.g. 'TimeoutError', "
        "'worker_killed', 'job_timeout_exceeded') — the triage 'error class' facet. Omit for all.",
    ),
    search: str | None = Query(
        default=None,
        description="Search box: case-insensitive PREFIX match on the job id OR the document id "
        "(paste a full id or a leading fragment). Omit for no id search.",
    ),
    created_after: datetime | None = Query(
        default=None,
        description="Keep only jobs created at or after this instant (ISO-8601) — the date-range start.",
    ),
    created_before: datetime | None = Query(
        default=None,
        description="Keep only jobs created at or before this instant (ISO-8601) — the date-range end.",
    ),
    sort: Literal["created", "duration", "status"] = Query(
        default="created",
        description="Sort dimension: 'created' (default, by creation time), 'duration' (wall-clock "
        "run time — a still-running job by elapsed time, a queued one sorts last) or 'status'.",
    ),
    order: Literal["newest", "oldest"] = Query(
        default="newest",
        description="Sort DIRECTION applied to ``sort``: 'newest' = DESC (newest / longest / z-a — "
        "the monitoring default); 'oldest' = ASC — FIFO/oldest-first for sort=created (the 'what runs "
        "next' order, pair with status=pending), shortest-first for duration, a-z for status.",
    ),
    limit: int = Query(
        # Read at import, not injected: this default is part of the OpenAPI contract, fixed when the
        # route is declared (before the composition root runs); the per-request clamp is injected.
        default=RUNTIME_CONFIG.JOBS_MAX_PAGE_SIZE,
        ge=1,
        description="Page size, clamped down to JOBS_MAX_PAGE_SIZE. Defaults to that ceiling.",
    ),
    offset: int = Query(default=0, ge=0, description="Rows to skip for paging."),
    principal: AuthPrincipal = Depends(require(Capability.READ_TEXT)),
) -> JobPage:
    """
    Return one page of jobs — a collection's, or (with no ``collection_id``) the whole fleet's.

    Powers both the per-collection monitoring table and the fleet-wide "All Jobs" triage view.
    ``collection_id`` is OPTIONAL: present scopes to that collection, omitted lists across every
    collection and is FULL-ACCESS only (a collection-scoped key must name a collection it owns — the
    same gate ``GET /jobs/queue`` applies, so a scoped key can never read cross-tenant rows). The
    triage facets are all optional and additive: ``status`` (one or more), ``stage`` (current node),
    ``error_type`` (failure class), ``search`` (prefix-match the job/document id) and the
    ``created_after``/``created_before`` date range. ``sort`` picks the dimension (created / duration /
    status) and ``order`` its direction (newest=DESC). The list is BOUNDED (``limit`` clamped to
    ``JOBS_MAX_PAGE_SIZE``) and carries the total so the UI can page; the row join adds the document
    filename + collection name (no second round-trip).

    Returns:
        JobPage: total + limit/offset echo + the page of jobs, in the requested order.
    """
    # 1. Scope exactly as GET /jobs/queue does: a named collection passes the collection-scope gate; a
    #    fleet-wide call (no collection_id) is full-access only (a scoped key is 403).
    JobScopeHelpers.assert_fleet_or_scoped(principal, collection_id)

    # 2. Clamp the page size so a client can never demand an unbounded scan of the job table.
    page_size = min(limit, CONTEXT.route_settings.paging.jobs_max_page_size)

    # 3. Normalise the request filters for the data layer: the status literals map to the enum, and
    #    'newest' selects DESC (FIFO/oldest-first otherwise).
    statuses = [JobStatusEnum(value) for value in status] if status else None
    newest_first = order == "newest"

    # 4. One bounded page + its matching total, under the SAME triage predicate (so total agrees with
    #    the page); the join carries the display names so the table shows "what is ingesting" in one
    #    call. A pending job's worker_id is NULL (arq assigns at claim) — never fabricated by this read.
    total = await CONTEXT.database.jobs.count_jobs(
        collection_id,
        statuses,
        stage=stage,
        error_type=error_type,
        search=search,
        created_after=created_after,
        created_before=created_before,
    )
    jobs = await CONTEXT.database.jobs.list_jobs_with_names(
        collection_id=collection_id,
        statuses=statuses,
        limit=page_size,
        offset=offset,
        newest_first=newest_first,
        sort_by=sort,
        stage=stage,
        error_type=error_type,
        search=search,
        created_after=created_after,
        created_before=created_before,
    )
    return JobPage(
        total=total,
        limit=page_size,
        offset=offset,
        jobs=[
            JobErrorDisclosure.shape(
                JobStatus.from_row(
                    entry.job,
                    entry.document_filename,
                    entry.collection_name,
                    document_title=entry.document_title,
                    display_title=entry.document_display_title,
                ),
                principal,
            )
            for entry in jobs
        ],
    )


# ====== Router assembly ======
# The listing first, then each route group in its historical order (the OpenAPI path order follows).
router = APIRouter()
router.include_router(listing_router)
router.include_router(monitoring_router)
router.include_router(trace_router)
router.include_router(job_router)


__all__ = ["router"]
