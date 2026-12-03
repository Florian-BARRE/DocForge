# ====== Code Summary ======
# Single-job routes of the jobs router — one job's live state (the poll after an upload) and the
# cancel action. The job id is the only key in these paths, so each route loads the job first and
# enforces its collection's scope before it reads or mutates anything.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException, Query

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import Job

# ====== Local Project Imports ======
from ...context import CONTEXT
from ...libs.auth import AuthPrincipal, AuthzGuard, Capability, require
from ...libs.error_redaction import JobErrorDisclosure
from ...libs.index_rebuild import IndexRebuildGuards
from ...utils.error_handling import auto_handle_errors
from .helpers import CancelAction, JobCancellationHelpers
from .models import CancelResult, JobStatus

router = APIRouter(prefix="/jobs", tags=["jobs"])

# The fixed reasons recorded on a cancelled job (served as the cancel's ``detail``).
_QUEUED_REASON = "cancelled while queued (before it ran)"
_FORCED_REASON = "force-terminated while running (wedged-job override)"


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
      * queued (pending) or parked (waiting) → CANCELLED now; the worker skips it when it dequeues
        (its arq task id was never captured, so it cannot be pulled from the queue) — the document is
        marked CANCELLED.
        A job a worker claimed between the read and the write is handled as the running job it is.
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
    job = await _load_job(job_id)
    AuthzGuard.assert_collection_scope(principal, str(job.collection_id))

    # 2. Decide the action from the current state (pure, no I/O).
    action = JobCancellationHelpers.decide(job.status, force)

    # 2a. A queued job: cancel it only while it is STILL queued. A worker may have claimed it since
    #     the read above; that row is then decided again as the running job it now is (cooperative
    #     stop, or force with the rebuild guard), never cancelled on the stale queued decision.
    if action == CancelAction.TERMINATE:
        cancelled = await CONTEXT.database.jobs.force_terminate(
            job_id, reason=_QUEUED_REASON, queued_only=True
        )
        if cancelled is not None:
            CONTEXT.logger.info(f"Cancelled job {job_id} (terminate): {_QUEUED_REASON}")
            return _cancelled(job_id, _QUEUED_REASON)
        job = await _load_job(job_id)
        action = JobCancellationHelpers.decide(job.status, force)
        if action == CancelAction.TERMINATE:
            raise HTTPException(
                status_code=409, detail=f"Job {job_id} changed state meanwhile — retry the cancel."
            )

    # 2b. An already-terminal job is a 409 before any write (fail fast).
    if action == CancelAction.ALREADY_TERMINAL:
        raise HTTPException(
            status_code=409,
            detail=f"Job {job_id} is already {job.status.value} — nothing to cancel.",
        )

    # 2c. A forced stop of a rebuild that is still copying would lift its ingest lock — refuse.
    if action == CancelAction.FORCE:
        await IndexRebuildGuards.assert_force_cancel_safe(
            CONTEXT.database, job, CONTEXT.route_settings.jobs.worker_alive_threshold_seconds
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

    # 4. A forced running/wedged job: terminate immediately (job + document CANCELLED) through the
    #    SAME force-terminate path the cron reaper uses.
    await CONTEXT.database.jobs.force_terminate(job_id, reason=_FORCED_REASON)
    CONTEXT.logger.info(f"Cancelled job {job_id} (force): {_FORCED_REASON}")
    return _cancelled(job_id, _FORCED_REASON)


async def _load_job(job_id: uuid.UUID) -> Job:
    """Read the job row, or answer 404."""
    job = await CONTEXT.database.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
    return job


def _cancelled(job_id: uuid.UUID, reason: str) -> CancelResult:
    """The response of a job terminated now (CANCELLED)."""
    return CancelResult(
        job_id=str(job_id),
        status="cancelled",
        cancel_requested=False,
        outcome="cancelled",
        detail=reason,
    )


__all__ = ["router"]
