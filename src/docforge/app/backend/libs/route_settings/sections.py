# ====== Code Summary ======
# The sections of the route settings — the per-request limits and identity values the routers and the
# error handler read, grouped by the surface they bound. Each section is built once by the composition
# root (app/entrypoint.py) from the runtime configuration; no router reads the configuration itself.

# ====== Standard Library Imports ======
from dataclasses import dataclass


@dataclass(slots=True)
class PagingSettings:
    """
    The page-size ceilings the list routes clamp a client's ``limit`` to (no unbounded scan).

    Attributes:
        audit_max_page_size (int): Ceiling of one ``GET /audit`` page.
        jobs_max_page_size (int): Ceiling of one ``GET /jobs`` page.
        corpus_max_page_size (int): Ceiling of one corpus-grid or explorer document page.
    """

    audit_max_page_size: int
    jobs_max_page_size: int
    corpus_max_page_size: int


@dataclass(slots=True)
class BulkSettings:
    """
    The bounds of the bulk corpus operations (delete, reingest) and of their queue admission.

    Attributes:
        max_delete_selection (int): Most documents one bulk delete removes (the rest is ``capped``).
        reingest_confirm_threshold (int): Reingest size from which the caller must confirm an estimate.
        max_reingest_fanout (int): Most jobs one bulk reingest enqueues (the rest is ``capped``).
        queue_max_depth (int): Queue depth above which a bulk enqueue is refused (<= 0 disables).
        queue_retry_after_seconds (int): The ``Retry-After`` of that refusal.
    """

    max_delete_selection: int
    reingest_confirm_threshold: int
    max_reingest_fanout: int
    queue_max_depth: int
    queue_retry_after_seconds: int


@dataclass(slots=True)
class PreviewSettings:
    """
    The interactive caps of the pipeline dry-run preview routes.

    Attributes:
        max_chunks (int): Most chunks one preview report returns.
        max_bytes (int): Most bytes of an uploaded preview body (also capped by the collection).
    """

    max_chunks: int
    max_bytes: int


@dataclass(slots=True)
class JobsReadSettings:
    """
    The settings of the job read surfaces (liveness verdicts, trace payloads, the SSE stream).

    Attributes:
        worker_alive_threshold_seconds (int): Heartbeat age under which a worker counts as alive.
        trace_payload_read_max_bytes (int): Most bytes of one trace payload served.
        sse_poll_interval_seconds (float): Poll period of the job-status event stream.
    """

    worker_alive_threshold_seconds: int
    trace_payload_read_max_bytes: int
    sse_poll_interval_seconds: float


@dataclass(slots=True)
class TransferSettings:
    """
    The staging settings of a collection import upload.

    Attributes:
        import_staging_prefix (str): Object-store prefix the uploaded bundle is staged under.
        import_max_bundle_bytes (int): Most bytes of one uploaded bundle.
        import_staging_ttl_seconds (int): How long a staged bundle stays importable.
    """

    import_staging_prefix: str
    import_max_bundle_bytes: int
    import_staging_ttl_seconds: int


@dataclass(slots=True)
class CollectionLimitSettings:
    """
    The deployment bounds a collection's own settings must stay within.

    Attributes:
        job_timeout_max_seconds (float): The worker's hard ceiling on one job's timeout
            (``WORKER_JOB_TIMEOUT_MAX_SECONDS``, read from the same environment the worker reads); a
            collection ``job_timeout_seconds`` above it would fail every job at start.
    """

    job_timeout_max_seconds: float


@dataclass(slots=True)
class ServiceSettings:
    """
    The deployment's identity and operator switches the public surfaces read.

    Attributes:
        app_name (str): The application name (the API-reference page title).
        app_version (str): The application version (stamped into generated client snippets).
        debug_mode (bool): Whether an unhandled error's 500 carries its detail (never in production).
        metrics_enabled (bool): Whether ``GET /metrics`` is served (off → 404).
    """

    app_name: str
    app_version: str
    debug_mode: bool
    metrics_enabled: bool


__all__ = [
    "PagingSettings",
    "BulkSettings",
    "PreviewSettings",
    "JobsReadSettings",
    "TransferSettings",
    "CollectionLimitSettings",
    "ServiceSettings",
]
