# ====== Code Summary ======
# Monitoring reads of the jobs router — per-stage durations, the collection cost roll-up, the live
# worker fleet, the queue depth, the failure breakdown and new-failure badge, and the hourly trends.
# A query-scoped read passes the collection-scope gate; a fleet-wide one is full-access only.

# ====== Standard Library Imports ======
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException, Query

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, AuthzGuard, Capability, require
from ...libs.collection_ref import CollectionRefQuery, OptionalCollectionRefQuery
from ...utils.error_handling import auto_handle_errors
from .helpers import FailureBreakdownHelpers, JobScopeHelpers, JobTrendsHelpers, WorkersLiveHelpers
from .models_monitoring import (
    CollectionCost,
    FailureBreakdown,
    JobTimeseries,
    NewFailures,
    QueueDepth,
    StageDurations,
    WorkersLive,
)

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/stage-durations", response_model=StageDurations)
@auto_handle_errors
async def stage_durations(
    collection_id: CollectionRefQuery,
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> StageDurations:
    """
    Return a collection's average per-stage duration — the basis for a running job's ETA.

    Averaged over the collection's DONE jobs' stage events (only events with both timestamps). The
    UI sums the not-yet-completed stages of a running job to estimate its remaining time.

    Returns:
        StageDurations: Stage id → average wall-clock seconds.
    """
    # 1. Collection is a QUERY param, invisible to the path-scope gate — enforce it here.
    AuthzGuard.assert_collection_scope(principal, str(collection_id))

    # 2. The averages the worker's stage timeline yields for this collection.
    stage_seconds = await CONTEXT.database.jobs.avg_stage_durations(collection_id)
    return StageDurations(collection_id=str(collection_id), stage_seconds=stage_seconds)


@router.get("/cost", response_model=CollectionCost)
@auto_handle_errors
async def collection_cost(
    collection_id: CollectionRefQuery,
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> CollectionCost:
    """
    Return a collection's paid text-gen roll-up — tokens and USD summed over its documents' jobs.

    Returns:
        CollectionCost: Total prompt/completion tokens, total USD cost, and the document count.
    """
    # 1. Collection is a QUERY param, invisible to the path-scope gate — enforce it here.
    AuthzGuard.assert_collection_scope(principal, str(collection_id))

    # 2. Roll up the per-document meters the worker maintained.
    prompt, completion, cost, count = await CONTEXT.database.jobs.collection_cost(collection_id)
    return CollectionCost(
        collection_id=str(collection_id),
        total_prompt_tokens=prompt,
        total_completion_tokens=completion,
        cost_usd=cost,
        document_count=count,
    )


@router.get("/workers/live", response_model=WorkersLive)
@auto_handle_errors
async def live_workers(
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> WorkersLive:
    """
    Return every known worker's liveness + running jobs — the live fleet view.

    Fuses two independent signals so an idle-but-alive worker is visible and a dead one is flagged:
    the worker_heartbeats table drives ``alive`` (a fresh heartbeat), the RUNNING job rows drive
    ``busy`` (owning a job). A worker with a heartbeat but no job appears ``alive=True, busy=False``.

    Tenant isolation: this endpoint is fleet-wide with no ``collection_id`` in the path, so a
    full-access / wildcard key sees every worker's jobs while a collection-scoped key sees worker
    liveness but ONLY its own collections' running jobs — it can never read another tenant's
    job/document/collection ids here.

    Returns:
        WorkersLive: One entry per worker (empty only when no worker has ever heartbeated).
    """
    # 1. Resolve the caller's visible collections BEFORE any DB read (None = unrestricted). This is
    #    the in-memory scope gate for a query-less, fleet-wide endpoint — it may 403 a malformed key.
    allowed = AuthzGuard.scoped_collections(principal)

    # 2. Liveness (heartbeats) + activity (running jobs, joined to their document/collection names)
    #    are two reads; the helper fuses + scopes them and carries the display names through. Pruning
    #    crashed workers is NOT done here — a GET must not fleet-wide DELETE; the worker reaper cron
    #    owns that (worker/backend/libs/jobs/reaper.py), so this read is side-effect-free and a stale
    #    card ages out within one reaper cycle instead of on every poll.
    heartbeats = await CONTEXT.database.jobs.list_heartbeats()
    running = await CONTEXT.database.jobs.list_active_with_names()
    return WorkersLiveHelpers.assemble(
        heartbeats,
        running,
        allowed_collections=allowed,
        alive_threshold_seconds=CONTEXT.route_settings.jobs.worker_alive_threshold_seconds,
    )


@router.get("/queue", response_model=QueueDepth)
@auto_handle_errors
async def queue_depth(
    collection_id: OptionalCollectionRefQuery,
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> QueueDepth:
    """
    Return the backlog depth — pending (queued, unclaimed), running and waiting (parked) job counts.

    Fleet-wide counts are FULL-ACCESS only: a collection-scoped key must pass a ``collection_id`` (a
    query-less call would otherwise leak the whole fleet's backlog to a single-tenant key). A scoped
    request is gated the same way the list route is.

    Returns:
        QueueDepth: The pending, running and waiting counts (all zero when nothing is live).
    """
    # 1. A scoped request passes the collection-scope gate; a fleet-wide one (no collection_id) is
    #    only allowed for an unrestricted key — a scoped key must name a collection it owns (403 else),
    #    so it can never read cross-tenant fleet totals.
    if collection_id is not None:
        AuthzGuard.assert_collection_scope(principal, str(collection_id))
    elif AuthzGuard.scoped_collections(principal) is not None:
        raise HTTPException(
            status_code=403,
            detail="collection_id is required for a collection-scoped key (fleet-wide counts are "
            "restricted to full-access keys).",
        )

    # 2. One grouped count read yields the three numbers.
    counts = await CONTEXT.database.jobs.queue_depth(collection_id)
    return QueueDepth(pending=counts.pending, running=counts.running, waiting=counts.waiting)


@router.get("/failures/breakdown", response_model=FailureBreakdown)
@auto_handle_errors
async def failure_breakdown(
    collection_id: OptionalCollectionRefQuery,
    window_hours: int = Query(
        default=24,
        ge=1,
        le=720,
        description="Look-back window in hours: failures of jobs created in the last N hours are "
        "aggregated (default 24h, max 30 days).",
    ),
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> FailureBreakdown:
    """
    Aggregate recent failures into top causes, by stage and by collection — the "why it breaks" panel.

    Rolls up the window's FAILED jobs three ways (structured error class, the stage/node they died in,
    and collection), each ordered by descending count and bounded to the dominant causes, so an
    operator sees "5 Docling OOMs in collection X" instead of five unrelated rows. Scoped exactly like
    ``GET /jobs``: a named ``collection_id`` is gated by the key's scope, a fleet-wide one is
    full-access only.

    Returns:
        FailureBreakdown: The window + total and the three descending, bounded groupings.
    """
    # 1. Same fleet-vs-scoped gate the listing uses — a scoped key can never aggregate cross-tenant.
    JobScopeHelpers.assert_fleet_or_scoped(principal, collection_id)

    # 2. The window start (kept to the minute; created_at-indexed on the data layer).
    since = datetime.now(UTC) - timedelta(hours=window_hours)

    # 3. One grouped read set → the panel model (null group keys surface as 'unknown').
    aggregates = await CONTEXT.database.jobs.failure_breakdown(since, collection_id)
    return FailureBreakdownHelpers.build(aggregates, collection_id, window_hours, since)


@router.get("/failures/new", response_model=NewFailures)
@auto_handle_errors
async def new_failures(
    collection_id: OptionalCollectionRefQuery,
    since: datetime = Query(
        description="The client's last-seen cursor (ISO-8601): only jobs that FAILED strictly after "
        "this are counted."
    ),
    include_ids: bool = Query(
        default=False,
        description="Also return the ids of the new failures (newest first, bounded) so the client "
        "can deep-link each; omit for just the count.",
    ),
    limit: int = Query(
        default=50,
        ge=1,
        le=500,
        description="Maximum failure ids returned when include_ids is set.",
    ),
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> NewFailures:
    """
    Report how many jobs have failed since a cursor — the "X new failures since you last looked" badge.

    Keyed on the FAILURE instant (``finished_at``), so a job created before the cursor but failing
    after it still counts — the "new since" semantics a created-at filter would miss. Returns the count
    plus the newest failure time (the next cursor to pass), and the bounded id list when ``include_ids``
    is set. Scoped exactly like ``GET /jobs``.

    Returns:
        NewFailures: The count, the newest failure time, and the optional bounded id list.
    """
    # 1. Same fleet-vs-scoped gate as the listing/breakdown.
    JobScopeHelpers.assert_fleet_or_scoped(principal, collection_id)

    # 2. The count + the newest failure time (the cursor the client advances to).
    count, latest = await CONTEXT.database.jobs.count_failed_since(since, collection_id)

    # 3. The ids only when asked — bounded so the signal never returns an unbounded list.
    job_ids: list[str] = []
    if include_ids and count:
        ids = await CONTEXT.database.jobs.list_failed_since(since, collection_id, limit)
        job_ids = [str(job_id) for job_id in ids]
    return NewFailures(since=since, count=count, job_ids=job_ids, latest_failed_at=latest)


@router.get("/timeseries", response_model=JobTimeseries)
@auto_handle_errors
async def job_timeseries(
    collection_id: OptionalCollectionRefQuery,
    window_hours: int = Query(
        default=24,
        ge=1,
        le=168,
        description="How many hours of history to return as hourly buckets (default 24h, max 7 days).",
    ),
    principal: AuthPrincipal = Depends(require(Capability.READ_TECHNICAL)),
) -> JobTimeseries:
    """
    Return lightweight hourly job trends — done/h, failed/h, arrivals and backlog — from the job table.

    In-product sparklines without Prometheus: arrivals (created/h), successful completions (done/h),
    failures (failed/h) and a reconstructed end-of-hour backlog depth, as contiguous hourly buckets
    across the window. Scoped exactly like ``GET /jobs``.

    Returns:
        JobTimeseries: The contiguous hourly series (oldest bucket first).
    """
    # 1. Same fleet-vs-scoped gate as the listing.
    JobScopeHelpers.assert_fleet_or_scoped(principal, collection_id)

    # 2. Floor the window start to the hour so the first bucket is whole (the DB truncates to the hour).
    now = datetime.now(UTC)
    since = (now - timedelta(hours=window_hours)).replace(minute=0, second=0, microsecond=0)

    # 3. Three cheap reads → contiguous, gap-free hourly buckets with a reconstructed backlog.
    aggregates = await CONTEXT.database.jobs.job_timeseries(since, collection_id)
    return JobTrendsHelpers.assemble(aggregates, collection_id, window_hours, since, now)


__all__ = ["router"]
