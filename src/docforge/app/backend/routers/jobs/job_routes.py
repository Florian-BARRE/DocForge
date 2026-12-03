# ====== Code Summary ======
# Single-job routes of the jobs router — one job's live state (the poll after an upload) and the
# cancel action. The job id is the only key in these paths, so each route loads the job first and
# enforces its collection's scope before it reads or mutates anything.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException, Query

# ====== Internal Project Imports ======
from config import RUNTIME_CONFIG

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, AuthzGuard, Capability, require
from ...libs.error_redaction import JobErrorDisclosure
from ...libs.index_rebuild import IndexRebuildGuards
from ...utils.error_handling import auto_handle_errors
from .helpers import CancelAction, JobCancellationHelpers
from .models import CancelResult, JobStatus

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobStatus)
@auto_handle_errors
async def get_job(
    job_id: uuid.UUID,
    principal: AuthPrincipal = Depends(require(Capability.READ_TEXT)),
) -> JobStatus:
    """
    Return one ingestion job's live state (poll this after an upload).

    Returns:
        JobStatus: Status, progress, current stage, document/collection name, and the error when failed.
    """
    # 1. The row is the truth — the worker maintains it; the join adds the display names.
    entry = await CONTEXT.database.jobs.get_with_names(job_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

    # 2. No collection in the path — scope the read by the job's own collection.
    AuthzGuard.assert_collection_scope(principal, str(entry.job.collection_id))

    # 3. Serve it as the UI's polling model, carrying the joined names (the error served as its
    #    public category to a caller without read_technical).
    status = JobStatus.from_row(
        entry.job,
        entry.document_filename,
        entry.collection_name,
        document_title=entry.document_title,
        display_title=entry.document_display_title,
    )
    return JobErrorDisclosure.shape(status, principal)


@router.post("/{job_id}/cancel", response_model=CancelResult)
@auto_handle_errors
async def cancel_job(
    job_id: uuid.UUID,
    force: bool = Query(
        default=False,
        description="Immediately CANCEL a running/wedged job regardless of worker state (the manual "
        "force-fail) instead of asking it to stop cooperatively at its next stage boundary. Refused "
        "(409) for a running rebuild_index on a live worker.",
    ),
    principal: AuthPrincipal = Depends(require(Capability.WRITE)),
) -> CancelResult:
    """
    Stop an ingestion job — cooperatively for a running job, immediately for a queued or wedged one.

    Behaviour by the job's current state:
      * queued (pending) → CANCELLED now; the worker skips it when it dequeues (its arq task id was
        never captured, so it cannot be pulled from the queue) — the document is marked CANCELLED.
      * running, ``force=false`` → a cooperative-cancel flag is raised; the worker's runner stops at
        its next stage boundary and marks job + document CANCELLED. The job stays ``running`` (with
        ``cancel_requested=true``) until it does.
      * running, ``force=true`` → force-terminated NOW (job + document CANCELLED) regardless of the
        worker — the manual reaper for a wedged/infinite job (shares the cron reaper's transition).
        EXCEPT a running ``rebuild_index`` on a live worker → 409 ``rebuild_force_cancel_refused``
        (forcing would lift the ingest lock mid-copy); its cooperative cancel aborts it pre-swap.
      * already terminal (done / failed / cancelled) → 409 (nothing to cancel).

    Returns:
        CancelResult: The job's post-call status, whether a cooperative stop is pending, and the outcome.
    """
    # 1. Resolve the job (404) and scope it by its own collection (403 cross-tenant) BEFORE any
    #    mutation — a scoped key can never cancel another collection's job.
    job = await CONTEXT.database.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
    AuthzGuard.assert_collection_scope(principal, str(job.collection_id))

    # 2. Decide the action from the current state (pure, no I/O) — an already-terminal job is a 409
    #    before any write, satisfying the fail-fast contract.
    action = JobCancellationHelpers.decide(job.status, force)
    if action == CancelAction.ALREADY_TERMINAL:
        raise HTTPException(
            status_code=409,
            detail=f"Job {job_id} is already {job.status.value} — nothing to cancel.",
        )

    # 2b. A forced stop of a rebuild that is still copying would lift its ingest lock — refuse.
    if action == CancelAction.FORCE:
        await IndexRebuildGuards.assert_force_cancel_safe(
            CONTEXT.database, job, RUNTIME_CONFIG.WORKER_ALIVE_THRESHOLD_SECONDS
        )

    # 3. Cooperative stop of a running job: flag it; it winds down at its next stage boundary.
    if action == CancelAction.REQUEST:
        await CONTEXT.database.jobs.request_cancel(job_id)
        CONTEXT.logger.info(f"Cancellation requested for running job {job_id}")
        return CancelResult(
            job_id=str(job_id),
            status="running",
            cancel_requested=True,
            outcome="cancellation_requested",
            detail="Cooperative cancellation requested; the job stops at its next stage boundary.",
        )

    # 4. Queued job, or a forced running/wedged one: terminate immediately (job + document CANCELLED)
    #    through the SAME force-terminate path the cron reaper uses.
    reason = (
        "cancelled while queued (before it ran)"
        if action == CancelAction.TERMINATE
        else "force-terminated while running (wedged-job override)"
    )
    await CONTEXT.database.jobs.force_terminate(job_id, reason=reason)
    CONTEXT.logger.info(f"Cancelled job {job_id} ({action.value}): {reason}")
    return CancelResult(
        job_id=str(job_id),
        status="cancelled",
        cancel_requested=False,
        outcome="cancelled",
        detail=reason,
    )


__all__ = ["router"]
