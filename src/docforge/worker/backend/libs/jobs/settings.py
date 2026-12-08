# ====== Code Summary ======
# The settings of the worker's arq jobs, one immutable dataclass per job family (reapers, retention
# sweeps, preview, index rebuild, collection transfer, ingestion) gathered under JobsSettings. The
# worker's composition root (lifespan.startup) builds ONE JobsSettings from the runtime configuration
# and puts it on CONTEXT; the jobs read their family's settings from there and never touch the global
# configuration themselves.

# ====== Standard Library Imports ======
from dataclasses import dataclass

# ====== Local Project Imports ======
from .ingest import IngestSettings


@dataclass(frozen=True, slots=True)
class ReaperSettings:
    """
    The stuck-job and stuck-transfer reapers (one master switch for both).

    Attributes:
        enabled (bool): Whether a direct or scheduled reap call does anything.
        job_stale_seconds (int): Silence after which a job on a lost worker is reaped.
        heartbeat_stale_seconds (int): Age past which a worker heartbeat counts as dead (also the
            heartbeat prune cutoff).
        job_timeout_seconds (float): The worker's default per-job timeout (the over-timeout reaper's
            budget for a collection without its own).
        over_job_timeout_grace_seconds (float): Grace added to a job's timeout before the
            over-timeout reaper fails it.
        job_timeout_max_seconds (float): arq's hard per-job ceiling (the budget of an index rebuild).
        transfer_stale_seconds (int): Silence after which a RUNNING collection transfer is reaped.
    """

    enabled: bool
    job_stale_seconds: int
    heartbeat_stale_seconds: int
    job_timeout_seconds: float
    over_job_timeout_grace_seconds: float
    job_timeout_max_seconds: float
    transfer_stale_seconds: int


@dataclass(frozen=True, slots=True)
class RetentionSettings:
    """
    The retention sweeps (audit, job history, idempotency keys, transfers, traces, artifact cache).

    A retention window of 0 days means keep forever: the matching sweep is a no-op.

    Attributes:
        audit_gc_enabled (bool): Master switch of the audit-log sweep.
        audit_retention_days (int): Age past which an audit row is pruned.
        job_history_gc_enabled (bool): Master switch of the job-history sweep.
        job_history_retention_days (int): Age past which a terminal job is pruned.
        idempotency_gc_enabled (bool): Master switch of the expired idempotency-key sweep.
        transfer_gc_enabled (bool): Master switch of the expired export-bundle sweep.
        trace_retention_days (int): Age past which a job's stored trace payloads are purged.
        trace_gc_batch_size (int): Jobs purged per trace-sweep batch.
        artifact_gc_enabled (bool): Master switch of the stage-artifact cache sweep.
        cache_ttl_days (int): Age (since last hit) past which a cached artifact is evicted.
        cache_max_bytes_per_collection (int): Per-collection byte cap of the artifact cache.
        cache_blob_grace_minutes (int): Grace before an unreferenced cache blob is reclaimed.
    """

    audit_gc_enabled: bool
    audit_retention_days: int
    job_history_gc_enabled: bool
    job_history_retention_days: int
    idempotency_gc_enabled: bool
    transfer_gc_enabled: bool
    trace_retention_days: int
    trace_gc_batch_size: int
    artifact_gc_enabled: bool
    cache_ttl_days: int
    cache_max_bytes_per_collection: int
    cache_blob_grace_minutes: int


@dataclass(frozen=True, slots=True)
class PreviewSettings:
    """
    The bounds of the non-persistent ingestion dry-run.

    Attributes:
        max_chunks (int): Ceiling on the preview chunks returned (a request asking more is clamped).
        max_bytes (int): Size ceiling of a rehydrated document's source bytes.
        run_timeout_seconds (float): Optional cap on one dry-run's time limit (<= 0 = none: the
            preview gets the ingestion's job timeout).
        chunk_text_max_chars (int): Truncation length of each returned chunk's text.
    """

    max_chunks: int
    max_bytes: int
    run_timeout_seconds: float
    chunk_text_max_chars: int


@dataclass(frozen=True, slots=True)
class RebuildIndexSettings:
    """
    The collection index rebuild.

    Attributes:
        wait_seconds (float): How long the rebuild waits for the collection's live jobs to finish.
        batch_size (int): Points copied per batch into the new store.
    """

    wait_seconds: float
    batch_size: int


@dataclass(frozen=True, slots=True)
class TransferSettings:
    """
    The collection export and import.

    Attributes:
        docforge_version (str): The version stamped in an export's manifest.
        export_compression (str): The bundle compression (``zstd`` or none).
        export_bundle_prefix (str): The object-store prefix of published export bundles.
        export_ttl_seconds (int): Lifetime of a published bundle (0 = never expires).
        import_max_decompression_ratio (int): Extracted-size ceiling as a multiple of the bundle size.
        import_max_members (int): Ceiling on the number of members extracted from a bundle.
    """

    docforge_version: str
    export_compression: str
    export_bundle_prefix: str
    export_ttl_seconds: int
    import_max_decompression_ratio: int
    import_max_members: int


@dataclass(frozen=True, slots=True)
class JobsSettings:
    """
    Every job family's settings, built once by the worker's composition root.

    Attributes:
        reaper (ReaperSettings): The stuck-job and stuck-transfer reapers.
        retention (RetentionSettings): The retention sweeps.
        preview (PreviewSettings): The ingestion dry-run.
        rebuild_index (RebuildIndexSettings): The collection index rebuild.
        transfer (TransferSettings): The collection export and import.
        ingest (IngestSettings): The ingestion and replay runs.
    """

    reaper: ReaperSettings
    retention: RetentionSettings
    preview: PreviewSettings
    rebuild_index: RebuildIndexSettings
    transfer: TransferSettings
    ingest: IngestSettings


__all__ = [
    "JobsSettings",
    "PreviewSettings",
    "ReaperSettings",
    "RebuildIndexSettings",
    "RetentionSettings",
    "TransferSettings",
]
