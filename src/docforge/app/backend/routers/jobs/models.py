# ====== Code Summary ======
# Pydantic models for the jobs router's single-job resource — the live ingestion status the UI
# polls (with the wait of a parked job, never a provider message, a URL or a key), a page of them,
# and the outcome of a cancel request. The trace models live in models_trace.py and the fleet
# monitoring models in models_monitoring.py.

# ====== Standard Library Imports ======
import re
from datetime import UTC, datetime
from typing import Any

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field

# ====== Internal Project Imports ======
from shared_libs.observability import ConfigDumpHelpers
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import (
    QuotaDimension,
    QuotaWaitReason,
    QuotaWindow,
    WaitScopeKey,
)
from shared_libs.services.db.postgresql.tables import JobStatus as JobStatusEnum

# A RUNNING job idle longer than this shows as ``stalled`` — an EARLY warning the UI can surface
# before the worker reaper hard-fails it (WORKER_REAP_STALE_SECONDS, 20m). Deliberately half the
# reap window: the operator sees the wedge coming, then the reaper resolves it.
STALLED_AFTER_SECONDS = 600


# The reason served for a stored code this server does not know (never the stored text itself).
_UNKNOWN_REASON = "unknown"
# A served wait is a closed set: the codes of each enum-valued scope key, and the stage-id shape.
_SCOPE_CODES: dict[str, frozenset[str]] = {
    WaitScopeKey.DIMENSION.value: frozenset(d.value for d in QuotaDimension),
    WaitScopeKey.WINDOW.value: frozenset(w.value for w in QuotaWindow),
}
_STAGE_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# What a model name never is: an IPv4 address or a host with a numeric port (``host:8443``).
_HOST_LIKE = re.compile(r"(?:^|[^0-9])\d{1,3}(?:\.\d{1,3}){3}(?:[^0-9]|$)|:\d{2,5}(?:/|$)")


class JobWait(BaseModel):
    """
    Why and until when a WAITING job is parked; set only while the job's status is ``waiting``.

    Attributes:
        reason (str): The fixed reason code: provider_quota, provider_busy or schedule_window.
        resume_at (datetime | None): When the job is due again (UTC).
        since (datetime | None): When the job's FIRST wait started (the base of the wait ceiling).
        count (int): How many times the job waited (this wait included).
        stage (str | None): The pipeline stage the job stopped in.
        scope (dict[str, str]): What the wait is about: ``model``, ``dimension``, ``window`` only.
    """

    reason: str = Field(
        description="Why the job waits — a fixed code: 'provider_quota' (the account's quota for "
        "the model is used up until its window resets), 'provider_busy' (the provider is overloaded "
        "and asked for a delay) or 'schedule_window' (the provider may only be called inside the "
        "collection's allowed hours, closed now). 'unknown' for a code this server does not know."
    )
    resume_at: datetime | None = Field(
        default=None, description="When the job is due again (UTC); it resumes by itself."
    )
    since: datetime | None = Field(
        default=None,
        description="When the job's first wait started; a job waiting longer than the wait ceiling "
        "(14 days) fails as provider_quota_wait_expired.",
    )
    count: int = Field(default=1, description="How many times the job waited, this wait included.")
    stage: str | None = Field(default=None, description="The pipeline stage the job stopped in.")
    scope: dict[str, str] = Field(
        default_factory=dict,
        description="What the wait is about — a closed set: 'model' (the model name configured on "
        "the node), 'dimension' ('requests' or 'tokens') and 'window' ('minute' or 'day'). Never a "
        "URL, a host, a key or a provider message.",
    )

    @classmethod
    def from_row(cls, job: Any) -> "JobWait | None":
        """
        The wait of a job row, or None when the job is not WAITING.

        Args:
            job (Any): The job row (its ``status`` and ``wait_*`` columns).

        Returns:
            JobWait | None: The served wait; None for any other status.
        """
        # 1. Only a parked job has a wait to show: a claim clears the current one.
        status = getattr(job, "status", None)
        if getattr(status, "value", status) != JobStatusEnum.WAITING.value:
            return None
        # 2. Serve only known codes and well-formed scope entries: the row is data, never trusted.
        return cls(
            reason=cls._served_reason(getattr(job, "wait_reason", None)),
            resume_at=getattr(job, "wait_resume_at", None),
            since=getattr(job, "wait_since", None),
            # A waiting job has waited at least once, this wait included (a NULL count reads 1).
            count=max(1, int(getattr(job, "wait_count", 0) or 0)),
            stage=cls._served_stage(getattr(job, "wait_stage", None)),
            scope=cls._served_scope(getattr(job, "wait_scope", None)),
        )

    @staticmethod
    def _served_reason(raw: object) -> str:
        """The stored reason when it is a known code, else ``unknown``."""
        known = {reason.value for reason in QuotaWaitReason}
        return raw if isinstance(raw, str) and raw in known else _UNKNOWN_REASON

    @staticmethod
    def _served_stage(raw: object) -> str | None:
        """The stage when it is a stage id (lowercase code), else None."""
        return raw if isinstance(raw, str) and _STAGE_ID.match(raw) else None

    @staticmethod
    def _served_scope(raw: object) -> dict[str, str]:
        """The closed set: dimension/window codes, a model name; any other key or value dropped."""
        if not isinstance(raw, dict):
            return {}
        served: dict[str, str] = {}
        for key, value in raw.items():
            if key in _SCOPE_CODES and value in _SCOPE_CODES[key]:
                served[key] = value
            elif key == WaitScopeKey.MODEL.value and JobWait._is_model_name(value):
                served[key] = value
        return served

    @staticmethod
    def _is_model_name(value: object) -> bool:
        """A model name: a short scope value, not host-like, unchanged by the credential redactor."""
        return (
            RunSuspended.is_scope_value(value)
            and isinstance(value, str)
            and not _HOST_LIKE.search(value)
            and ConfigDumpHelpers.redact_text(value) == value
        )


class JobStatus(BaseModel):
    """
    One ingestion job's live state — written by the worker, only read here.

    Attributes:
        job_id (str): The job row's UUID.
        document_id (str | None): The document being ingested (None for a rebuild_index job).
        collection_id (str): Its collection.
        status (str): pending / running / waiting / done / failed / cancelled.
        kind (str): ingest, metadata_sync (per-document metadata re-embed) or rebuild_index.
        replay_from (str | None): The stage an ingest job replays from (None = a full run).
        progress (int): 0–100 (completed pipeline nodes over total).
        current_stage (str | None): The node currently (or last) executed.
        error (str | None): The failure — only set when status is failed; verbatim for a
            read_technical caller, its public category sentence and the job reference otherwise.
        attempt (int): arq retry attempt (1 = first run).
        started_at (datetime | None): When the worker picked it up.
        finished_at (datetime | None): When it ended (done or failed).
        updated_at (datetime): Last progress/lifecycle write — freezes when a job wedges.
        stalled (bool): A RUNNING job idle past STALLED_AFTER_SECONDS (an early wedge warning).
        total_prompt_tokens (int): The document's lifetime input tokens across paid text-gen calls.
        total_completion_tokens (int): The document's lifetime output tokens.
        cost_usd (float): The document's lifetime USD cost (0 while no priceable call has run).
        items_done (int | None): Child items finished in the CURRENT fan-out stage (None off fan-out).
        items_total (int | None): The current fan-out's width (None when not in a fan-out stage).
        failed_node_id (str | None): The deepest node that raised (only set on a failed job).
        failed_node_kind (str | None): That node's kind/family label (only set on a failed job).
        failed_item_index (int | None): The fan-out item index the failure sits in (None outside one).
        error_type (str | None): The exception class name (e.g. "TimeoutError") — set on failure.
        wait (JobWait | None): Why and until when a WAITING job is parked (None otherwise).
    """

    job_id: str = Field(description="The job row's UUID.")
    document_id: str | None = Field(
        description="The document being ingested; null for a collection-level job (rebuild_index)."
    )
    document_filename: str | None = Field(
        default=None,
        description="The document's filename, joined at read (None if the document is gone).",
    )
    document_title: str | None = Field(
        default=None,
        description="The document's metagen-generated title, joined at read — a nicer display label "
        "than the filename when present (None if none was generated or the document is gone; the UI "
        "falls back to document_filename).",
    )
    display_title: str | None = Field(
        default=None,
        description="The document's DISPLAY title, resolved at read exactly like the document "
        "list/grid/detail `display_title`: the value of the collection's `title_field` when one is "
        "configured and set on this document, else the parsed title. None when neither exists, the "
        "document is gone, or on the SSE stream (which re-reads only the job row). Prefer it over "
        "document_title for labelling; fall back to document_filename.",
    )
    collection_id: str = Field(description="Its collection.")
    collection_name: str | None = Field(
        default=None,
        description="The collection's name, joined at read (None if the collection is gone).",
    )
    status: str = Field(
        description="pending / running / waiting / done / failed / cancelled. 'waiting' is a live, "
        "unclaimed state: the job is parked until a provider quota (or an allowed time window) "
        "opens again and resumes by itself; `wait` says why and until when."
    )
    kind: str = Field(
        description="The kind of work this job tracks: 'ingest' (a full document pipeline run) or "
        "'metadata_sync' (a lightweight per-document metadata re-embed after an in-place value edit) or "
        "'rebuild_index' (a collection-level vector-store rebuild — document_id is null). "
        "Lets the UI/Activity render a side-job distinctly from a full ingestion."
    )
    replay_from: str | None = Field(
        default=None,
        description="For an ingest job re-running from a stage on the persisted IR (replay_from "
        "reingest): that stage key (e.g. 'embed'). None for a full pipeline run.",
    )
    cancel_requested: bool = Field(
        default=False,
        description="A cooperative stop has been requested; the running job stops at its next stage "
        "boundary (still 'running' until it does).",
    )
    progress: int = Field(description="0-100, completed pipeline nodes over total.")
    current_stage: str | None = Field(default=None, description="Node currently/last executed.")
    error: str | None = Field(
        default=None,
        description="Failure detail when status=failed: the raw message for a caller with "
        "read_technical, else the failure's public category sentence and the job reference; "
        "error_type and the failed node/stage are served to every caller.",
    )
    attempt: int = Field(description="arq retry attempt (1 = first run).")
    started_at: datetime | None = Field(default=None, description="Picked up by the worker at.")
    finished_at: datetime | None = Field(default=None, description="Ended (done or failed) at.")
    updated_at: datetime = Field(description="Last progress/lifecycle write (freezes on a wedge).")
    stalled: bool = Field(
        description="A RUNNING job idle past the stall threshold — an early wedge warning surfaced "
        "before the worker reaper hard-fails it."
    )
    duration_seconds: float | None = Field(
        default=None,
        description="Wall-clock run time in seconds: finished_at − started_at for a terminal job, or "
        "now − started_at for a still-running one (the elapsed time). None while the job is queued "
        "(never started). The sortable 'duration' column of the triage view.",
    )
    total_prompt_tokens: int = Field(
        description="Document's lifetime input tokens across paid text-gen (LLM/VLM/structgen) calls."
    )
    total_completion_tokens: int = Field(
        description="Document's lifetime output tokens across paid text-gen calls."
    )
    cost_usd: float = Field(
        description="Document's lifetime USD cost of paid calls (0 until a priceable call runs)."
    )
    items_done: int | None = Field(
        default=None, description="Child items finished in the current fan-out stage (None off it)."
    )
    items_total: int | None = Field(
        default=None, description="The current fan-out stage's width (None when not in a fan-out)."
    )
    failed_node_id: str | None = Field(
        default=None, description="Deepest node that raised — only set on a failed job."
    )
    failed_node_kind: str | None = Field(
        default=None, description="That node's kind/family label — only set on a failed job."
    )
    failed_item_index: int | None = Field(
        default=None, description="Fan-out item index the failure sits in (None outside a fan-out)."
    )
    error_type: str | None = Field(
        default=None,
        description=(
            "Structured cause of the failure. Usually the raising exception's class name (e.g. "
            "'TimeoutError'); the reaper also attributes 'worker_killed' (the worker process was "
            "lost — crash/OOM-kill) and 'job_timeout_exceeded' (a stage wedged past the job's "
            "timeout on a live worker). Set only on a failed job."
        ),
    )
    wait: JobWait | None = Field(
        default=None,
        description="Why and until when the job is parked; set only while status is 'waiting'.",
    )

    @classmethod
    def from_row(
        cls,
        job: Any,
        document_filename: str | None = None,
        collection_name: str | None = None,
        document_title: str | None = None,
        display_title: str | None = None,
    ) -> "JobStatus":
        """
        Map one job row to its polling model (shared by the poll routes and the SSE stream).

        Args:
            job (Any): The job row.
            document_filename (str | None): The joined document filename (None off the joined reads,
                e.g. the SSE stream which re-reads only the job row).
            collection_name (str | None): The joined collection name (same None-off-stream contract).
            document_title (str | None): The joined metagen title (same None-off-stream contract).
            display_title (str | None): The resolved display title (title_field value, else the
                parsed title — same None-off-stream contract).
        """
        # Only a RUNNING job can stall: its updated_at bumps on every progress write, so a value
        # older than the threshold means progress has frozen. done/failed/pending are never stalled.
        stalled = (
            job.status == JobStatusEnum.RUNNING
            and job.updated_at is not None
            and (datetime.now(UTC) - job.updated_at).total_seconds() > STALLED_AFTER_SECONDS
        )
        # Duration: a terminal job's wall-clock run, or a running job's elapsed time so far. A queued
        # job never started, so it has no duration (None — sorts last in the triage 'duration' column).
        duration_seconds: float | None = None
        if job.started_at is not None:
            end = job.finished_at if job.finished_at is not None else datetime.now(UTC)
            duration_seconds = (end - job.started_at).total_seconds()
        return cls(
            job_id=str(job.id),
            document_id=str(job.document_id) if job.document_id is not None else None,
            document_filename=document_filename,
            document_title=document_title,
            display_title=display_title,
            collection_id=str(job.collection_id),
            collection_name=collection_name,
            status=job.status.value,
            kind=job.kind.value,
            replay_from=(
                job.replay_from if isinstance(getattr(job, "replay_from", None), str) else None
            ),
            cancel_requested=bool(getattr(job, "cancel_requested", False)),
            progress=job.progress,
            current_stage=job.current_stage,
            # Never a credential, whoever reads it (old rows included).
            error=ConfigDumpHelpers.redact_text(job.error) if job.error is not None else None,
            attempt=job.attempt,
            started_at=job.started_at,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
            stalled=stalled,
            duration_seconds=duration_seconds,
            total_prompt_tokens=job.total_prompt_tokens,
            total_completion_tokens=job.total_completion_tokens,
            cost_usd=float(job.cost_usd),
            items_done=job.items_done,
            items_total=job.items_total,
            failed_node_id=job.failed_node_id,
            failed_node_kind=job.failed_node_kind,
            failed_item_index=job.failed_item_index,
            error_type=job.error_type,
            wait=JobWait.from_row(job),
        )


class CancelResult(BaseModel):
    """
    The typed outcome of a cancel request — what the job's state is after the call.

    ``outcome`` is the coarse verb the UI shows: ``cancelled`` when the job is now terminal (a queued
    job stopped before it ran, or a force-terminate of a running/wedged one), or ``cancellation_requested``
    when a running job was flagged to stop cooperatively at its next stage boundary (it is still
    ``status=running`` with ``cancel_requested=true`` until it does).
    """

    job_id: str = Field(description="The targeted job's UUID.")
    status: str = Field(description="The job's status AFTER the call (cancelled / running).")
    cancel_requested: bool = Field(
        description="Whether a cooperative stop is now pending (true only while a running job is "
        "still winding down to the CANCELLED terminal state)."
    )
    outcome: str = Field(
        description="cancelled (now terminal) | cancellation_requested (running, will stop at the "
        "next stage boundary)."
    )
    detail: str = Field(description="A human-readable description of what happened.")


class JobPage(BaseModel):
    """One paginated page of jobs (a collection's, or the fleet's) plus the total and pagination echo.

    A heavily re-ingested collection can hold thousands of job rows; the list is served bounded (the
    server clamps ``limit`` to ``JOBS_MAX_PAGE_SIZE``) so neither the per-collection monitoring view
    nor the fleet-wide "All Jobs" view ever dumps them all.
    """

    total: int = Field(
        description="Total jobs matching the filter (drives the pager; ignores paging)."
    )
    limit: int = Field(description="The applied page size (after the server ceiling clamp).")
    offset: int = Field(description="The applied offset.")
    jobs: list[JobStatus] = Field(
        description="The page of jobs, in the requested order (newest first by default)."
    )


__all__ = [
    "JobWait",
    "JobStatus",
    "JobPage",
    "CancelResult",
]
