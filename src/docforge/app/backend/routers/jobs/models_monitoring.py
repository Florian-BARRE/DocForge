# ====== Code Summary ======
# Pydantic models for the jobs router's monitoring reads — the live worker fleet, the queue depth,
# per-stage durations, the failure breakdown and new-failure badge, the hourly trends and the
# collection cost roll-up.

# ====== Standard Library Imports ======
from datetime import datetime

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field

# ====== Local Project Imports ======
from .models import JobStatus


class WorkerActivity(BaseModel):
    """
    One worker's live activity — its heartbeat-derived liveness plus any RUNNING jobs it owns.

    ``alive`` and ``busy`` are two INDEPENDENT signals: a worker with a fresh heartbeat but no
    running job is ``alive=True, busy=False`` (idle-but-alive, previously invisible), while a worker
    whose heartbeat went stale is ``alive=False`` even if a job row still names it (it likely died).

    Attributes:
        worker_id (str): The worker's stable id (its hostname).
        worker_name (str | None): Its friendly display name (WORKER_NAME, defaults to the hostname);
            None only for a heartbeat row written before this column landed.
        alive (bool): Its heartbeat is fresher than the liveness threshold.
        busy (bool): It currently owns at least one RUNNING job.
        last_seen (datetime | None): Its last heartbeat tick (None when no heartbeat row exists).
        started_at (datetime | None): When the worker process registered (None when no heartbeat).
        max_jobs (int | None): Its configured parallel-job capacity (arq concurrency); None means
            unknown capacity (an old heartbeat row, or a worker on a build predating this field).
        cpu_percent (float | None): Its recent CPU utilisation percent, sampled at the last heartbeat
            (may exceed 100 on a multi-core host); None = not reported.
        mem_mb (float | None): Its resident memory in megabytes at the last heartbeat; None = not reported.
        mem_percent (float | None): Its resident memory as a percent of host RAM; None = not reported.
        jobs (list[JobStatus]): Its running jobs, live.
    """

    worker_id: str = Field(description="The worker's stable id (its hostname).")
    worker_name: str | None = Field(
        default=None,
        description="Friendly display name (WORKER_NAME, defaults to hostname); None for a pre-column row.",
    )
    alive: bool = Field(description="Heartbeat fresher than the liveness threshold.")
    busy: bool = Field(description="Owns at least one RUNNING job right now.")
    last_seen: datetime | None = Field(
        default=None, description="Last heartbeat tick (None when the worker has no heartbeat row)."
    )
    started_at: datetime | None = Field(
        default=None, description="When the worker process registered (None when no heartbeat)."
    )
    max_jobs: int | None = Field(
        default=None,
        description="The worker's configured parallel-job capacity (arq concurrency, = "
        "WORKER_CONCURRENCY). Null = unknown capacity: an old heartbeat row, or a worker on a build "
        "predating this field. The UI pairs it with the running-jobs count as a 'N running / max' chip.",
    )
    cpu_percent: float | None = Field(
        default=None,
        description="The worker process's recent CPU utilisation percent, sampled (via psutil) at the "
        "last heartbeat tick — may exceed 100 on a multi-core host. Null = not reported: an old "
        "heartbeat row, a build that does not sample resources, or the first (unprimed) tick / a "
        "psutil error.",
    )
    mem_mb: float | None = Field(
        default=None,
        description="The worker process's resident memory (RSS) in megabytes at the last heartbeat "
        "tick. Null = not reported (old row, non-sampling build, or a psutil error).",
    )
    mem_percent: float | None = Field(
        default=None,
        description="The worker process's resident memory as a percent of total host RAM at the last "
        "heartbeat tick. Null = not reported (old row, non-sampling build, or a psutil error).",
    )
    jobs: list[JobStatus] = Field(default_factory=list, description="Its running jobs, live.")


class WorkersLive(BaseModel):
    """Every known worker's liveness + running jobs — the monitoring view (idle-alive included)."""

    workers: list[WorkerActivity] = Field(default_factory=list)


class QueueDepth(BaseModel):
    """Backlog counters — pending, running and waiting jobs, fleet-wide or per-collection."""

    pending: int = Field(description="Jobs queued but not yet claimed by a worker.")
    running: int = Field(description="Jobs a worker is currently executing.")
    # Defaulted so the field is optional in the published contract (an SDK on this version still
    # parses an older server's answer, which lacks it).
    waiting: int = Field(
        default=0,
        description="Jobs parked until a provider quota (or an allowed time window) opens again: no "
        "worker holds them and they resume by themselves at their resume time.",
    )


class StageDurations(BaseModel):
    """Average per-stage duration for a collection — the basis for a running job's ETA."""

    collection_id: str = Field(description="The collection the averages were computed over.")
    stage_seconds: dict[str, float] = Field(
        default_factory=dict,
        description="Stage id → average wall-clock seconds over the collection's DONE jobs. The UI "
        "sums the not-yet-completed stages of a running job to estimate its remaining time.",
    )


class FailureBucket(BaseModel):
    """One failure-breakdown bucket — a cause/stage label and how many failed jobs carry it."""

    label: str = Field(
        description="The bucket's value — an error class (by_error_type), a stage/node id (by_stage), "
        "or the literal 'unknown' when the underlying column was null (unattributed failure)."
    )
    count: int = Field(description="Number of failed jobs in this bucket over the window.")


class CollectionFailureBucket(BaseModel):
    """One failure-breakdown bucket grouped by collection — id, name and failure count."""

    collection_id: str = Field(description="The collection the failures belong to.")
    collection_name: str | None = Field(
        default=None, description="The collection's name (None when the collection row is gone)."
    )
    count: int = Field(description="Number of failed jobs in this collection over the window.")


class FailureBreakdown(BaseModel):
    """
    Failure aggregation over a time window — the "why is it breaking" panel.

    Three roll-ups of the window's FAILED jobs, each ordered by descending count and bounded to the
    dominant causes: by structured error class, by the stage/node the job died in, and by collection.
    Failures are attributed by the job's creation time (the indexed column), so the window is "jobs
    created in the last N hours that failed".
    """

    collection_id: str | None = Field(
        default=None, description="The collection scoped to, or None for a fleet-wide breakdown."
    )
    window_hours: int = Field(
        description="The window width in hours the breakdown was computed over."
    )
    since: datetime = Field(description="The window start instant (now − window_hours).")
    total_failed: int = Field(description="Total failed jobs in the window (the panel headline).")
    by_error_type: list[FailureBucket] = Field(
        default_factory=list,
        description="Top failure causes by structured error class, biggest first.",
    )
    by_stage: list[FailureBucket] = Field(
        default_factory=list,
        description="Top failures by the stage/node the job died in (current_stage), biggest first.",
    )
    by_collection: list[CollectionFailureBucket] = Field(
        default_factory=list,
        description="Top failures by collection, biggest first (present on a fleet-wide breakdown).",
    )


class TimeseriesBucket(BaseModel):
    """One hourly bucket of the job trends — arrivals, completions and reconstructed backlog."""

    bucket_start: datetime = Field(description="The bucket's start instant (a UTC hour boundary).")
    created: int = Field(description="Jobs created (arrived) during this hour.")
    done: int = Field(description="Jobs that completed successfully during this hour.")
    failed: int = Field(description="Jobs that failed during this hour.")
    backlog: int = Field(
        description="Instantaneous backlog (queued + running) at the END of this hour, reconstructed "
        "from the cumulative arrivals/completions plus the pre-window baseline."
    )


class JobTimeseries(BaseModel):
    """
    Lightweight job trends — contiguous hourly buckets computed from the job table (no Prometheus).

    Each bucket carries the hour's arrivals (created), successful completions (done/h), failures
    (failed/h) and a reconstructed end-of-hour backlog depth — enough for in-product sparklines
    without any external timeseries store. The buckets are contiguous and ascending over the window.
    """

    collection_id: str | None = Field(
        default=None, description="The collection scoped to, or None for a fleet-wide series."
    )
    window_hours: int = Field(description="The window width in hours the series spans.")
    bucket_seconds: int = Field(description="Bucket width in seconds (3600 — hourly).")
    buckets: list[TimeseriesBucket] = Field(
        default_factory=list,
        description="Contiguous hourly buckets, oldest first, one per hour across the window.",
    )


class NewFailures(BaseModel):
    """
    The "X new failures since you last looked" signal — a count (and optional ids) past a cursor.

    The client passes its last-seen timestamp; this returns how many jobs have FAILED since (keyed on
    the failure instant, so a job created earlier but failing after the cursor still counts) and the
    newest failure time so the client can advance its cursor. ``job_ids`` is populated only when the
    caller opted in, bounded so the signal never returns an unbounded list.
    """

    since: datetime = Field(description="The last-seen cursor the count was computed against.")
    count: int = Field(description="Jobs that failed strictly after the cursor.")
    job_ids: list[str] = Field(
        default_factory=list,
        description="Ids of the new failures, newest first (bounded); empty unless the caller asked "
        "for them (include_ids) or there are none.",
    )
    latest_failed_at: datetime | None = Field(
        default=None,
        description="The newest failure's finish time — the value to pass as the next 'since' cursor "
        "(None when there are no new failures).",
    )


class CollectionCost(BaseModel):
    """The collection's paid text-gen roll-up — tokens and USD summed over its documents' jobs."""

    collection_id: str = Field(description="The collection totalled.")
    total_prompt_tokens: int = Field(description="Sum of input tokens over the collection's jobs.")
    total_completion_tokens: int = Field(description="Sum of output tokens over the jobs.")
    cost_usd: float = Field(description="Sum of USD cost over the jobs.")
    document_count: int = Field(description="Number of jobs (documents) in the roll-up.")


__all__ = [
    "WorkerActivity",
    "WorkersLive",
    "QueueDepth",
    "StageDurations",
    "CollectionCost",
    "FailureBucket",
    "CollectionFailureBucket",
    "FailureBreakdown",
    "TimeseriesBucket",
    "JobTimeseries",
    "NewFailures",
]
