# ====== Code Summary ======
# The `job` table — one async ingestion job per document run: its status, the worker that claimed it,
# the retry attempt, the current stage and coarse progress, plus timing and any error. Drives the
# jobs API and the live status UI.

# ====== Standard Library Imports ======
import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

# ====== Third-Party Library Imports ======
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

# ====== Local Project Imports ======
from ..base import Base, TimestampedMixin, UUIDPrimaryKey, value_enum


class JobKind(StrEnum):
    """The kind of work a job tracks — distinguishes a full ingestion run from lighter side-jobs."""

    INGEST = "ingest"
    METADATA_SYNC = "metadata_sync"
    # A collection-level Qdrant store rebuild (no document — ``document_id`` is NULL).
    REBUILD_INDEX = "rebuild_index"


class JobStatus(StrEnum):
    """State of an ingestion job."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    # Terminal state for a job stopped on request: a queued job cancelled before it ran, a running
    # job that honoured a cooperative stop at a stage boundary, or a wedged job force-terminated.
    # "cancelled" (9 chars) exceeds the status column's current VARCHAR(7) — this REQUIRES a migration
    # to widen the column (see the migration handoff), even though value_enum adds no CHECK constraint.
    CANCELLED = "cancelled"
    # A job parked until a provider quota (or an allowed time window) opens again. Non-terminal and
    # unclaimed: no worker holds it, so neither the heartbeat reaper (RUNNING only) nor the lost-queue
    # reaper (PENDING only) ever sees it; the quota resumer re-queues it when it is due, and a wait
    # past its ceiling fails it. "waiting" (7 chars) fits the status column.
    WAITING = "waiting"

    @classmethod
    def active(cls) -> frozenset["JobStatus"]:
        """
        The live states: the job still holds its document's (or rebuild's) active-job lock.

        The single source of truth for "is this job in flight?", as ``terminal()`` is for "is it
        over?". The three partial indexes of the ``job`` table (``ix_job_status_active``,
        ``uq_job_active_per_document``, ``uq_job_active_rebuild_per_collection``) list exactly these
        values: a structure test pins that, so adding a live state here without a migration fails.

        Returns:
            frozenset[JobStatus]: PENDING, RUNNING and WAITING.
        """
        return frozenset({cls.PENDING, cls.RUNNING, cls.WAITING})

    @classmethod
    def unclaimed(cls) -> frozenset["JobStatus"]:
        """
        The live states no worker holds: a worker may claim them, a cancel terminates them at once.

        Returns:
            frozenset[JobStatus]: PENDING (queued) and WAITING (parked until its resume time).
        """
        return frozenset({cls.PENDING, cls.WAITING})

    @classmethod
    def terminal(cls) -> frozenset["JobStatus"]:
        """
        The states after which a job never changes again — nothing more will land.

        The single source of truth for "is this job over?": mark_done/mark_failed refuse to overwrite
        CANCELLED, so all three (DONE, FAILED, CANCELLED) are absorbing. Consumers (the SSE stream's
        stop condition, the cancel helper's already-terminal check) MUST derive from this rather than
        hard-code a subset — a missing CANCELLED here made the job stream poll forever.

        Returns:
            frozenset[JobStatus]: DONE, FAILED and CANCELLED.
        """
        return frozenset({cls.DONE, cls.FAILED, cls.CANCELLED})


class Job(Base, UUIDPrimaryKey, TimestampedMixin):
    """An async ingestion job for one document."""

    __tablename__ = "job"
    # Hot-path indexes for the reaper / active-job scans and the jobs-by-collection listing. Created by
    # migration f2b9d7c4a1e8; declared here so ``--autogenerate`` reconciles them instead of dropping
    # them. ``ix_job_collection_created_at`` is a plain btree composite for the collection-scoped,
    # created-at-descending listing. ``ix_job_status_active`` is a PARTIAL index whose predicate covers
    # only the live rows (``JobStatus.active()``) the reaper / list_active / queue_depth
    # scan — Alembic's comparator normalises the ``postgresql_where`` predicate and reconciles it
    # cleanly (verified via ``alembic check``), so unlike the grid's functional/GIN indexes it is safe
    # to declare here rather than leave migration-only. ``ix_job_created_at`` is a standalone btree on
    # ``created_at DESC`` backing the fleet-wide "All Jobs" listing (no collection leading column) and
    # age-based pruning — without it that scan falls back to a seq-scan + sort. Created by migration
    # b2d7f9c4e3a1; mirrors the standalone ``ix_audit_log_created_at`` pattern.
    #
    # ``uq_job_active_per_document`` is a PARTIAL UNIQUE index on ``document_id`` covering only the LIVE
    # rows (``JobStatus.active()``, recreated with ``waiting`` by migration c4d8e2f6a9b1): a hard DB invariant that at most ONE active job can
    # exist per document, race-safe across worker containers. It closes the concurrency gap where a
    # reingest minted a SECOND job while an older run was still queued/executing — their persist phases
    # (Qdrant delete-by-document then upsert of reminted chunk ids) interleave and strand orphan points.
    # A terminal row (done/failed/cancelled) is outside the predicate, so finishing a job frees the
    # document for a fresh run. Created by migration a1f4c9e7b2d3; declared here so ``--autogenerate``
    # reconciles it (Alembic normalises the ``postgresql_where`` predicate cleanly, as for
    # ``ix_job_status_active``). Complementary to — not a replacement for — the conditional-UPDATE
    # terminal transitions, which still guard the FINISH race.
    __table_args__ = (
        Index("ix_job_collection_created_at", "collection_id", text("created_at DESC")),
        Index(
            "ix_job_status_active",
            "status",
            postgresql_where=text("status IN ('pending', 'running', 'waiting')"),
        ),
        Index("ix_job_created_at", text("created_at DESC")),
        Index(
            "uq_job_active_per_document",
            "document_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running', 'waiting')"),
        ),
        # At most ONE live rebuild_index job per collection (migration f7c2d9a4b1e5) — the race
        # backstop behind the FOR UPDATE admission in IndexRebuildFacade.
        Index(
            "uq_job_active_rebuild_per_collection",
            "collection_id",
            unique=True,
            postgresql_where=text(
                "kind = 'rebuild_index' AND status IN ('pending', 'running', 'waiting')"
            ),
        ),
    )

    # NULL only for a collection-level job (rebuild_index); every document job sets it.
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=True, index=True
    )
    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collection.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[JobStatus] = mapped_column(
        value_enum(JobStatus), nullable=False, default=JobStatus.PENDING
    )
    # Discriminator for the kind of work this row tracks. NOT NULL with a server_default of 'ingest'
    # so every pre-existing row backfills to ingest (all jobs until now ARE ingest runs). Same
    # value_enum(native_enum=False) VARCHAR strategy as ``status``; the server_default is part of the
    # schema (kept in the migration, unlike status' Python-only default) so autogenerate sees no drift.
    kind: Mapped[JobKind] = mapped_column(
        value_enum(JobKind), nullable=False, server_default=text("'ingest'"), default=JobKind.INGEST
    )
    # The cooperative-cancel signal: set True to REQUEST a running job stop at its next stage boundary
    # (the job stays RUNNING until the worker honours it, so status-keyed queries — reaper, list_active,
    # queue_depth — are untouched). Also raised by a force-terminate as a backstop stop signal.
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    current_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    progress: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)  # 0–100
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Per-document paid text-gen meter: running totals summed from the job's stages as they finish
    # (a document has one active job, so this row IS its lifetime token/cost total).
    total_prompt_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_completion_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False, default=0)
    # Total bytes of this job's heavy FULL execution-trace payloads stored raw in S3 under
    # ``trace/{job_id}/`` (deduped by content-addressed key). These objects are NOT registry-tracked,
    # so this column is how the storage footprint surfaces (and the trace-payload purge reclaims) them.
    # DOCUMENTED LIMITATION: only trace stored AFTER this column shipped is counted — a payload written
    # before it existed reads as 0 until re-stored (no backfill, mirroring the filterable-meta tradeoff).
    # Reset to 0 when the payloads are reclaimed (purge / retention GC / reingest-supersede) so the
    # footprint converges. Zero for a job that stored no full trace (shape-only runs).
    # BigInteger (not Integer): a large fan-out job's summed trace bytes can exceed the ~2.1 GB Integer
    # cap, which would raise NumericValueOutOfRange on the best-effort set_trace_payload_bytes UPDATE —
    # swallowed, leaving the counter at 0 and under-reporting the heaviest traces. Widened by migration
    # d4b8f2a1c6e7 (a forward alter over the initial Integer column shipped by c7a3f1e9d2b4).
    trace_payload_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0"), default=0
    )
    # Per-item counter for the CURRENT fan-out (foreach) root stage: how many child items have
    # finished (items_done) out of the fan-out width (items_total). Both NULL when the current root
    # stage is not a fan-out; reset to NULL when the job leaves a fan-out stage.
    items_done: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    items_total: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # Structured failure breadcrumb (free-text stays in ``error``): the deepest failed node, its kind
    # (family/action label), the failing item index inside a fan-out (NULL outside a fan-out) and the
    # exception class name. All NULL until the job fails.
    failed_node_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    failed_node_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failed_item_index: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    error_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Replay-from-stage: the post-IR stage key (e.g. "embed") this ingest job re-runs from, starting on
    # the document's persisted IR (no parse). NULL = a full pipeline run. The worker reads it here (the
    # queue carries ids only). Added by migration e5c1a8f3b7d2.
    replay_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The wait of a WAITING job (migration c4d8e2f6a9b1). ``wait_reason`` is a fixed reason code
    # (never a provider message), ``wait_resume_at`` when the job is due again (UTC), ``wait_scope``
    # what the wait is about (a small JSON object of codes and names, never a URL or a key),
    # ``wait_stage`` the stage it stopped in. A claim clears those four; ``wait_since`` (the start of
    # the job's FIRST wait, the base of the wait ceiling) and ``wait_count`` (how many times it
    # waited) survive it, so a job that waits again keeps counting from its first wait.
    wait_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wait_resume_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wait_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wait_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    wait_scope: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    wait_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The provider-quota waits IN A ROW the job made without keeping a new paid output (migration
    # d7a2c5e9f1b3), written by the park and kept by the claim: past the worker's limit the job fails
    # ``provider_quota_no_progress`` instead of waiting again.
    wait_stalled: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    # The task arguments a resumed run must replay (migration c4d8e2f6a9b1), written by the claim:
    # ``force`` (the run bypasses the stage cache) and the run's ``correlation_id`` (its logs keep
    # the id of the request that started it). A job only waits after a claim, so a parked job always
    # carries them.
    force: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # The ForEach items a fail-soft terminal absorbed (migration e2f7a4c9b8d1), per root stage:
    # ``{"<stage>": {"items": n, "failed": k, "by_error_type": {"<ExceptionClass>": c}}}`` — class
    # names and counts only, never a message. Written with the execution tree (done and failed runs
    # alike); NULL when no item was absorbed, and for every job older than the column.
    item_failures: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


__all__ = ["Job", "JobKind", "JobStatus"]
