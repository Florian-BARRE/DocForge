# ====== Code Summary ======
# Worker lifespan — the arq on_startup/on_shutdown pair, mirroring the app's lifespan: banner,
# runtime configuration dump, then EVERY service instantiated ONCE into CONTEXT (store clients
# wrapped by the Database facade, the pipeline runner, the arq jobs' settings). Shutdown closes what
# startup opened.

# ====== Standard Library Imports ======
import asyncio
import socket
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus
from pyfiglet import Figlet
from redis.asyncio import Redis

# ====== Internal Project Imports ======
from config import RUNTIME_CONFIG
from shared_libs.observability import ConfigDumpHelpers, CorrelationContext
from shared_libs.pipelines.base import ProviderLimiterRegistry
from shared_libs.pipelines.base.quota import QuotaGateRegistry
from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.device import (
    DoclingDevicePlan,
    NvidiaDriverProbe,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.subprocess import (
    ContainerMemoryBudget,
    ParseMemoryFallback,
    ParseRssLimit,
)
from shared_libs.pipelines.nodes.http_pool import HttpClientPool
from shared_libs.pipelines.nodes.openai_compat import LangChainClientPool
from shared_libs.pipelines.reachability import ProviderEgressPolicy
from shared_libs.services.db import Database
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.qdrant import QdrantClient
from shared_libs.services.db.s3 import S3Client

# ====== Local Project Imports ======
from .context import CONTEXT
from .libs.heartbeat import HeartbeatWriter
from .libs.jobs import (
    IngestSettings,
    JobsSettings,
    PreviewSettings,
    ReaperSettings,
    RebuildIndexSettings,
    RetentionSettings,
    TransferSettings,
)
from .libs.limiter import RedisProviderLimiter
from .libs.quota_ledger import REDIS_TIMEOUT_SECONDS, RedisQuotaLedger
from .libs.runner import PipelineRunner

# Total number of startup steps — update when adding/removing steps.
TOTAL_STEPS = 3


def log_step(step: int, message: str) -> None:
    """Log a numbered startup step."""
    CONTEXT.logger.info(f"\n[{step}/{TOTAL_STEPS}] {message}...")


def build_jobs_settings() -> JobsSettings:
    """
    Build the arq jobs' settings from the runtime configuration (read here, once, for every job).

    Returns:
        JobsSettings: Every job family's settings, put on CONTEXT by ``startup``.
    """
    config = RUNTIME_CONFIG
    return JobsSettings(
        reaper=ReaperSettings(
            enabled=config.WORKER_REAP_ENABLED,
            job_stale_seconds=config.WORKER_REAP_STALE_SECONDS,
            heartbeat_stale_seconds=config.WORKER_PRUNE_STALE_SECONDS,
            job_timeout_seconds=config.WORKER_JOB_TIMEOUT_SECONDS,
            over_job_timeout_grace_seconds=config.WORKER_OVER_JOB_TIMEOUT_GRACE_SECONDS,
            job_timeout_max_seconds=config.WORKER_JOB_TIMEOUT_MAX_SECONDS,
            transfer_stale_seconds=config.WORKER_TRANSFER_REAP_STALE_SECONDS,
        ),
        retention=RetentionSettings(
            audit_gc_enabled=config.WORKER_AUDIT_GC_ENABLED,
            audit_retention_days=config.AUDIT_RETENTION_DAYS,
            job_history_gc_enabled=config.WORKER_JOB_HISTORY_GC_ENABLED,
            job_history_retention_days=config.JOB_HISTORY_RETENTION_DAYS,
            idempotency_gc_enabled=config.WORKER_IDEMPOTENCY_GC_ENABLED,
            transfer_gc_enabled=config.WORKER_TRANSFER_GC_ENABLED,
            trace_retention_days=config.WORKER_TRACE_RETENTION_DAYS,
            trace_gc_batch_size=config.WORKER_TRACE_GC_BATCH_SIZE,
            artifact_gc_enabled=config.WORKER_ARTIFACT_GC_ENABLED,
            cache_ttl_days=config.CACHE_TTL_DAYS,
            cache_max_bytes_per_collection=config.CACHE_MAX_BYTES_PER_COLLECTION,
            cache_blob_grace_minutes=config.CACHE_BLOB_GRACE_MINUTES,
        ),
        preview=PreviewSettings(
            max_chunks=config.WORKER_PREVIEW_MAX_CHUNKS,
            max_bytes=config.WORKER_PREVIEW_MAX_BYTES,
            run_timeout_seconds=config.WORKER_PREVIEW_RUN_TIMEOUT_SECONDS,
            chunk_text_max_chars=config.WORKER_PREVIEW_CHUNK_TEXT_MAX_CHARS,
        ),
        rebuild_index=RebuildIndexSettings(
            wait_seconds=config.WORKER_REBUILD_INDEX_WAIT_SECONDS,
            batch_size=config.WORKER_REBUILD_INDEX_BATCH_SIZE,
        ),
        transfer=TransferSettings(
            docforge_version=config.DOCFORGE_VERSION,
            export_compression=config.EXPORT_COMPRESSION,
            export_bundle_prefix=config.EXPORT_BUNDLE_PREFIX,
            export_ttl_seconds=config.EXPORT_TTL_SECONDS,
            import_max_decompression_ratio=config.IMPORT_MAX_DECOMPRESSION_RATIO,
            import_max_members=config.IMPORT_MAX_MEMBERS,
        ),
        ingest=IngestSettings(
            preflight_enabled=config.WORKER_PREFLIGHT_ENABLED,
            preflight_cache_ttl_seconds=config.WORKER_PREFLIGHT_CACHE_TTL_SECONDS,
            egress_policy=ProviderEgressPolicy.from_spec(config.PROVIDER_EGRESS_ALLOWLIST),
            cache_enabled=config.WORKER_CACHE_ENABLED,
            max_stalled_waits=config.WORKER_QUOTA_MAX_STALLED_WAITS,
            job_timeout_max_seconds=config.WORKER_JOB_TIMEOUT_MAX_SECONDS,
            trace_max_verbosity=config.WORKER_TRACE_MAX_VERBOSITY,
            trace_payload_max_bytes=config.WORKER_TRACE_PAYLOAD_MAX_BYTES,
        ),
    )


async def startup(ctx: dict[str, Any]) -> None:
    """Instantiate every service ONCE for the worker's lifetime (arq on_startup)."""
    _ = ctx  # everything lives on CONTEXT — the arq dict is not our service locator
    # 1. Identity + banner.
    CONTEXT.logger = loggerplusplus.bind(identifier="WORKER")

    # 1b. Wire the correlation id into the log records — the patcher reads the id `with_correlation`
    #     binds for each job (installed here because it needs shared_libs, unavailable in config's
    #     early logging setup, which only seeds the neutral placeholder until this runs).
    CorrelationContext.install_log_patcher()
    banner = "\n" + Figlet(font="slant").renderText(
        "".join(
            c
            for c in unicodedata.normalize("NFD", "DocForge Worker")
            if unicodedata.category(c) != "Mn"
        )
    )
    CONTEXT.logger.info(banner)

    # 2. Log the runtime configuration. configplusplus masks values whose NAME looks like a secret;
    #    ConfigDumpHelpers additionally redacts the ``user:pass@`` userinfo of URL/DSN values
    #    (POSTGRES_DSN / REDIS_URL carry the password in the value under a name the heuristic misses),
    #    so no credential reaches stdout or Loki.
    log_step(1, "Runtime configuration")
    CONTEXT.logger.info(ConfigDumpHelpers.masked(RUNTIME_CONFIG))

    # 2b. Bound the thread pool the heavy CPU stages run on. The pipeline's blocking stages
    #     (docling/ocr/render/chunk) dispatch via asyncio.to_thread, i.e. the loop's DEFAULT
    #     executor — unbounded at min(32, cpu+4). Replacing it with a small bounded pool isolates
    #     native work from asyncio's own blocking calls and caps concurrent docling/OCR instances,
    #     so a ForEach fan-out can't oversubscribe CPU/memory and a hung native call leaks at most
    #     WORKER_HEAVY_THREADS threads (never the whole box). A wall-clock timeout still cannot KILL
    #     an in-flight native call (Python threads aren't cancellable) — the worker healthcheck
    #     surfaces a wedged worker instead (see PROD-HARDENING.md).
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(
            max_workers=RUNTIME_CONFIG.WORKER_HEAVY_THREADS, thread_name_prefix="heavy"
        )
    )

    # 3. The stores: three clients wrapped by the Database facade (single contact point).
    log_step(2, "Store clients (Postgres / Qdrant / S3)")
    CONTEXT.s3 = S3Client(
        endpoint_url=RUNTIME_CONFIG.S3_ENDPOINT_URL,
        access_key=RUNTIME_CONFIG.S3_ACCESS_KEY,
        secret_key=RUNTIME_CONFIG.S3_SECRET_KEY,
        bucket=RUNTIME_CONFIG.S3_BUCKET,
        region=RUNTIME_CONFIG.S3_REGION,
    )
    CONTEXT.database = Database(
        postgres=PostgresClient(
            RUNTIME_CONFIG.POSTGRES_DSN,
            pool_size=RUNTIME_CONFIG.DB_POOL_SIZE,
            max_overflow=RUNTIME_CONFIG.DB_MAX_OVERFLOW,
            pool_recycle_seconds=RUNTIME_CONFIG.DB_POOL_RECYCLE_SECONDS,
        ),
        qdrant=QdrantClient(
            RUNTIME_CONFIG.QDRANT_URL,
            api_key=RUNTIME_CONFIG.QDRANT_API_KEY,
            timeout=RUNTIME_CONFIG.QDRANT_TIMEOUT_SECONDS,
        ),
        s3=CONTEXT.s3,
    )
    # The worker writes blobs — make sure the bucket exists on a fresh volume (idempotent).
    await CONTEXT.database.ensure_object_store()

    # 4. Execution services + identity/limits.
    log_step(3, "Pipeline runner")
    CONTEXT.runner = PipelineRunner()
    CONTEXT.worker_id = socket.gethostname()
    # The friendly display name defaults to the hostname when WORKER_NAME is unset.
    CONTEXT.worker_name = RUNTIME_CONFIG.WORKER_NAME or CONTEXT.worker_id
    CONTEXT.job_timeout_seconds = RUNTIME_CONFIG.WORKER_JOB_TIMEOUT_SECONDS
    # The jobs' settings, read once here: no job reads the runtime configuration itself.
    CONTEXT.jobs_settings = build_jobs_settings()

    # 4a. Docling/granite parse memory fallback for collections that leave parse_memory_mb at 0.
    ParseMemoryFallback.install(RUNTIME_CONFIG.WORKER_PARSE_MEMORY_MB)
    # 4a''. Default-ON resident-memory watchdog limit for the parse subprocess (resolved once here,
    #      from the container's real memory budget, and logged so the effective value is visible).
    budget = ContainerMemoryBudget.detect()
    rss_limit_mb = ParseRssLimit.from_setting(
        RUNTIME_CONFIG.WORKER_PARSE_RSS_LIMIT_MB, budget, RUNTIME_CONFIG.WORKER_PARSE_RSS_MARGIN_MB
    )
    ParseRssLimit.install(rss_limit_mb)
    CONTEXT.logger.info(
        f"Parse RSS watchdog limit: {rss_limit_mb} MiB, shared by all parse subprocesses "
        f"(WORKER_PARSE_RSS_LIMIT_MB={RUNTIME_CONFIG.WORKER_PARSE_RSS_LIMIT_MB}, "
        f"WORKER_PARSE_RSS_MARGIN_MB={RUNTIME_CONFIG.WORKER_PARSE_RSS_MARGIN_MB}; budget "
        f"{budget.total_bytes // (1024 * 1024)} MiB from {budget.source}; 0 = off)"
    )
    # 4a''-bis. Where the parse subprocess will run docling, read from the driver nodes and the torch
    #      build WITHOUT importing torch here (the forked children must inherit no CUDA state). Each
    #      subprocess logs the devices it really uses when it builds its models ("Docling devices").
    parse_devices = DoclingDevicePlan.for_status(NvidiaDriverProbe.detect())
    CONTEXT.logger.info(f"Docling devices planned: {parse_devices.describe()}")

    # 4a'. Shared-embedder guard — install the Redis lease semaphore the embed nodes consult (pure
    #     nodes see only the ProviderLimiter interface; unbound they get the no-op). 0 disables it.
    if RUNTIME_CONFIG.WORKER_EMBED_MAX_INFLIGHT_PER_ENDPOINT > 0:
        CONTEXT.limiter_redis = Redis.from_url(RUNTIME_CONFIG.REDIS_URL)
        ProviderLimiterRegistry.install(
            RedisProviderLimiter(
                CONTEXT.limiter_redis,
                default_limit=RUNTIME_CONFIG.WORKER_EMBED_MAX_INFLIGHT_PER_ENDPOINT,
                max_wait_seconds=RUNTIME_CONFIG.WORKER_EMBED_SLOT_MAX_WAIT_SECONDS,
            )
        )

    # 4a'''. Shared provider-quota ledger — install the Redis budget the quota-aware provider calls
    #     consult (pure nodes see only the QuotaGate interface; unbound they get the no-op). Its own
    #     client, with socket timeouts: a slow Redis makes the ledger fail open, never hang a call.
    #     The write check warns when the Redis ACL refuses the ledger's keys (it then fails open).
    if RUNTIME_CONFIG.WORKER_QUOTA_LEDGER_ENABLED:
        CONTEXT.quota_redis = Redis.from_url(
            RUNTIME_CONFIG.REDIS_URL,
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
        )
        ledger = RedisQuotaLedger(
            CONTEXT.quota_redis,
            reservation_seconds=RUNTIME_CONFIG.WORKER_QUOTA_RESERVATION_SECONDS,
        )
        await ledger.check_writable()
        QuotaGateRegistry.install(ledger)

    # 4b. Reclaim this worker's orphaned RUNNING jobs from a previous incarnation (hot-reload/crash):
    #     a just-started process owns no in-flight task, so any RUNNING row still stamped with our
    #     worker_id is dead — fail it now so the "stalled" pile-up clears instantly instead of lingering
    #     orange until the reaper's stale window. Best-effort: a DB blip here must not block startup.
    try:
        reclaimed = await CONTEXT.database.jobs.reclaim_worker_jobs(CONTEXT.worker_id)
        if reclaimed:
            CONTEXT.logger.warning(
                f"Startup reclaim: failed {len(reclaimed)} orphaned RUNNING job(s) left by a "
                f"previous incarnation of worker '{CONTEXT.worker_id}'."
            )
    except Exception as exc:
        CONTEXT.logger.warning(f"Startup job reclaim skipped (non-fatal): {exc}")

    # 5. Liveness heartbeat — refreshes worker_heartbeats on a timer so an idle-but-alive worker
    #    stays visible and a dead one is detectable fast (independent of the stall/reaper path).
    CONTEXT.heartbeat = HeartbeatWriter(
        CONTEXT.database,
        CONTEXT.worker_id,
        CONTEXT.worker_name,
        interval_seconds=RUNTIME_CONFIG.WORKER_HEARTBEAT_INTERVAL_SECONDS,
        max_jobs=RUNTIME_CONFIG.WORKER_CONCURRENCY,
    )
    CONTEXT.heartbeat.start()
    CONTEXT.logger.info(
        f"Worker '{CONTEXT.worker_id}' ready — "
        f"{RUNTIME_CONFIG.WORKER_CONCURRENCY} parallel job(s), listening on the queue"
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    """
    Close every connection the startup opened (arq on_shutdown).

    arq runs ``log_redis_info`` BEFORE ``on_startup``, so a Redis that denies the ``INFO`` command
    (an ACL-hardened deployment) crashes the worker in arq's own ``main()`` — our ``startup`` never
    ran, yet arq still calls ``on_shutdown``. Every access here must therefore tolerate a never-started
    CONTEXT (``hasattr`` guards + a fallback logger), otherwise an unguarded ``CONTEXT.logger`` raises
    and MASKS the real startup error (the classic "AttributeError hides NoPermissionError").
    """
    _ = ctx
    if hasattr(CONTEXT, "heartbeat"):
        await CONTEXT.heartbeat.stop()
    if hasattr(CONTEXT, "database"):
        await CONTEXT.database.close()
    ProviderLimiterRegistry.reset()
    if hasattr(CONTEXT, "limiter_redis"):
        await CONTEXT.limiter_redis.aclose()
    QuotaGateRegistry.reset()
    if hasattr(CONTEXT, "quota_redis"):
        await CONTEXT.quota_redis.aclose()
    # Close the pooled provider HTTP clients the nodes kept alive for connection reuse.
    await HttpClientPool.shutdown()
    # Close the pooled LangChain clients (hosted LLM/VLM/embed) kept alive for connection reuse.
    await LangChainClientPool.shutdown()
    # Fall back to a freshly bound logger when startup never set CONTEXT.logger — so this line can
    # never be the exception that hides the real reason the worker failed to start.
    logger = getattr(CONTEXT, "logger", None) or loggerplusplus.bind(identifier="WORKER")
    logger.info(f"Worker '{getattr(CONTEXT, 'worker_id', '?')}' shut down")


__all__ = ["startup", "shutdown"]
