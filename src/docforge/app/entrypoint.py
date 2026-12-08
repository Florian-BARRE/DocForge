# ====== Code Summary ======
# Application entry point — wires services into CONTEXT and creates the FastAPI app.
# RUNTIME_CONFIG must be imported first to register sys.path before any internal imports.

# ====== Third-Party Library Imports ======
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from backend import CONTEXT, create_app
from backend.libs.audit import AuditSettings
from backend.libs.auth import Authenticator, AuthKeyCache, AuthSettings
from backend.libs.bodylimit import BodyLimitRules
from backend.libs.capabilities import CapabilitiesService, SidecarProbe
from backend.libs.describe import DescribeCache
from backend.libs.estimate import CostEstimateService
from backend.libs.health import CollectionHealthService, HealthProbeScheduler
from backend.libs.logbridge import UvicornLogBridge
from backend.libs.metrics import MetricsService
from backend.libs.preview import PreviewService
from backend.libs.ratelimit import RateLimitSettings
from backend.libs.reading import DocumentReader
from backend.libs.route_settings import (
    BulkSettings,
    CollectionLimitSettings,
    JobsReadSettings,
    PagingSettings,
    PreviewSettings,
    RouteSettings,
    ServiceSettings,
    TransferSettings,
)
from backend.libs.search import ChunkBrowser, QueryEmbedderProbe, SearchService
from backend.utils.queue import QueueClient
from config import RUNTIME_CONFIG  # MUST be first — registers backend/libs/ on sys.path
from shared_libs.observability import CorrelationContext
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.edit import GraphEditor
from shared_libs.pipelines.ingest.stages import StageCompiler
from shared_libs.pipelines.reachability import ProviderEgressPolicy
from shared_libs.pipelines.validation import GraphValidator
from shared_libs.services.db import Database
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.qdrant import QdrantClient
from shared_libs.services.db.s3 import S3Client

# Non-safelisted response headers a cross-origin browser client must be allowed to READ (CORS hides
# every header outside the safelist otherwise): the chunk-list total, the correlation id, the
# idempotent-replay marker, the 429 back-off and the download filename.
CORS_EXPOSE_HEADERS: list[str] = [
    "X-Total-Count",
    "X-Request-ID",
    "Idempotency-Replayed",
    "Retry-After",
    "Content-Disposition",
]


def _build_app() -> FastAPI:
    # 0. Fail a misconfigured boot LOUDLY before wiring anything (e.g. AUTH_ENABLED with no root
    #    token → unrecoverable lockout; wildcard CORS under auth → loud warning).
    RUNTIME_CONFIG.validate()

    # 1. Inject logger and runtime config into the shared context.
    CONTEXT.logger = loggerplusplus.bind(identifier="BACKEND")
    CONTEXT.RUNTIME_CONFIG = RUNTIME_CONFIG

    # 1b. Wire the correlation id into the log records — the patcher reads the ambient request id
    #     (bound by RequestIdMiddleware) so every log line during a request carries it. Installed here
    #     because it needs shared_libs (unavailable that early in config's logging setup, which only
    #     seeds the neutral placeholder so the format token always resolves until this runs).
    CorrelationContext.install_log_patcher()

    # 1c. Route uvicorn's own stdlib loggers (uvicorn / uvicorn.access / uvicorn.error) through
    #     loggerplusplus so the server's access/error lines carry the SAME format + correlation id as
    #     app logs, instead of uvicorn's default off-format output that bypasses the configured sinks.
    UvicornLogBridge.install()

    # 1d. API gates — their settings are read ONCE here and shared: the rate-limit settings feed the
    #     limiter, the auth gate's failed-auth throttle and the audit trail's client ip, so all three
    #     agree; the authenticator owns the process-level key cache the keys routes evict from.
    CONTEXT.auth_settings = AuthSettings(
        enabled=RUNTIME_CONFIG.AUTH_ENABLED,
        key_cache_ttl_seconds=RUNTIME_CONFIG.AUTH_KEY_CACHE_TTL_SECONDS,
    )
    CONTEXT.rate_limit_settings = RateLimitSettings(
        enabled=RUNTIME_CONFIG.RATE_LIMIT_ENABLED,
        per_minute=RUNTIME_CONFIG.RATE_LIMIT_PER_MINUTE,
        trust_forwarded_for=RUNTIME_CONFIG.RATE_LIMIT_TRUST_FORWARDED_FOR,
    )
    CONTEXT.audit_settings = AuditSettings(enabled=RUNTIME_CONFIG.AUDIT_ENABLED)
    CONTEXT.authenticator = Authenticator(
        CONTEXT.auth_settings, AuthKeyCache(CONTEXT.auth_settings)
    )

    # 1e. Route settings — the per-request limits and identity values the routers and the error
    #     handler read, read ONCE here so no router reaches for the global configuration.
    CONTEXT.route_settings = RouteSettings(
        paging=PagingSettings(
            audit_max_page_size=RUNTIME_CONFIG.AUDIT_MAX_PAGE_SIZE,
            jobs_max_page_size=RUNTIME_CONFIG.JOBS_MAX_PAGE_SIZE,
            corpus_max_page_size=RUNTIME_CONFIG.CORPUS_MAX_PAGE_SIZE,
        ),
        bulk=BulkSettings(
            max_delete_selection=RUNTIME_CONFIG.CORPUS_MAX_DELETE_SELECTION,
            reingest_confirm_threshold=RUNTIME_CONFIG.CORPUS_REINGEST_CONFIRM_THRESHOLD,
            max_reingest_fanout=RUNTIME_CONFIG.CORPUS_MAX_REINGEST_FANOUT,
            queue_max_depth=RUNTIME_CONFIG.QUEUE_MAX_DEPTH,
            queue_retry_after_seconds=RUNTIME_CONFIG.QUEUE_RETRY_AFTER_SECONDS,
        ),
        preview=PreviewSettings(
            max_chunks=RUNTIME_CONFIG.PREVIEW_MAX_CHUNKS,
            max_bytes=RUNTIME_CONFIG.PREVIEW_MAX_BYTES,
        ),
        jobs=JobsReadSettings(
            worker_alive_threshold_seconds=RUNTIME_CONFIG.WORKER_ALIVE_THRESHOLD_SECONDS,
            trace_payload_read_max_bytes=RUNTIME_CONFIG.TRACE_PAYLOAD_READ_MAX_BYTES,
            sse_poll_interval_seconds=RUNTIME_CONFIG.SSE_POLL_INTERVAL_SECONDS,
        ),
        transfers=TransferSettings(
            import_staging_prefix=RUNTIME_CONFIG.IMPORT_STAGING_PREFIX,
            import_max_bundle_bytes=RUNTIME_CONFIG.IMPORT_MAX_BUNDLE_BYTES,
            import_staging_ttl_seconds=RUNTIME_CONFIG.IMPORT_STAGING_TTL_SECONDS,
        ),
        collections=CollectionLimitSettings(
            job_timeout_max_seconds=RUNTIME_CONFIG.WORKER_JOB_TIMEOUT_MAX_SECONDS,
        ),
        service=ServiceSettings(
            app_name=RUNTIME_CONFIG.FASTAPI_APP_NAME,
            app_version=RUNTIME_CONFIG.FASTAPI_APP_VERSION,
            debug_mode=RUNTIME_CONFIG.FASTAPI_DEBUG_MODE,
            metrics_enabled=RUNTIME_CONFIG.METRICS_ENABLED,
        ),
    )

    # 2. Pipeline design services (stateless — one instance for the app's lifetime).
    CONTEXT.pipeline_builder = PipelineBuilder()
    CONTEXT.graph_validator = GraphValidator()
    CONTEXT.graph_editor = GraphEditor()
    CONTEXT.stage_compiler = StageCompiler()

    # 3. Stores + queue — both connect LAZILY (first session / first enqueue), so the app
    # still boots and serves its design surface with no store running.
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
        s3=S3Client(
            endpoint_url=RUNTIME_CONFIG.S3_ENDPOINT_URL,
            access_key=RUNTIME_CONFIG.S3_ACCESS_KEY,
            secret_key=RUNTIME_CONFIG.S3_SECRET_KEY,
            bucket=RUNTIME_CONFIG.S3_BUCKET,
            region=RUNTIME_CONFIG.S3_REGION,
        ),
    )
    CONTEXT.queue = QueueClient(
        RUNTIME_CONFIG.REDIS_URL, job_expires_seconds=RUNTIME_CONFIG.QUEUE_JOB_EXPIRES_SECONDS
    )

    # 3b. Search execution — the graph-based search pipeline runs inline (not the arq worker). The
    # runner is stateless; the read port is constructed per-request from the database facade.
    #     Every read port is bounded by the same disabled-document exclusion cap. The egress allowlist
    #     (OFF by default) is built once and shared by the encode-failure probe and the health sweep.
    egress_policy = ProviderEgressPolicy.from_spec(RUNTIME_CONFIG.PROVIDER_EGRESS_ALLOWLIST)
    CONTEXT.search_service = SearchService(
        CONTEXT.database,
        max_disabled_exclusions=RUNTIME_CONFIG.SEARCH_MAX_DISABLED_DOC_EXCLUSIONS,
        timeout_seconds=RUNTIME_CONFIG.SEARCH_RUN_TIMEOUT_SECONDS,
    )
    CONTEXT.query_embedder_probe = QueryEmbedderProbe(egress_policy)
    CONTEXT.chunk_browser = ChunkBrowser(
        CONTEXT.database,
        max_disabled_exclusions=RUNTIME_CONFIG.SEARCH_MAX_DISABLED_DOC_EXCLUSIONS,
    )
    CONTEXT.document_reader = DocumentReader(CONTEXT.database)

    # 3c. Collection health — on-demand, zero-spend build + reachability probe (no job; its one write
    #     is the probe record the fleet list reads).
    #     Reuses the shared builder/validator so "does it build?" is answered exactly as a real run.
    #     The egress allowlist (OFF by default) gates the READ-scoped sweep: a base_url whose host is
    #     not allowed is reported ``blocked`` instead of probed, so this endpoint cannot scan the net.
    CONTEXT.health_service = CollectionHealthService(
        CONTEXT.database,
        CONTEXT.pipeline_builder,
        CONTEXT.graph_validator,
        egress_policy=egress_policy,
    )
    # 3c-0. Probe again in the background after every committed blob write (create, PATCH, pipeline
    #       edit, restore, snippet, import), so the fleet list shows a recorded, dated result instead
    #       of an unprobed "ready". Bounded and fire-and-forget: a write never waits on it.
    CONTEXT.health_probes = HealthProbeScheduler(CONTEXT.health_service)
    CONTEXT.database.collections.add_config_listener(CONTEXT.health_probes.schedule)

    # 3c-bis. Pre-hoc cost estimate — on-demand token/$/volume preview of an ingestion (no job, no
    #         spend). Reads the collection's config + cheap document stats and runs the pure estimator.
    CONTEXT.estimate_service = CostEstimateService(
        CONTEXT.database, sample_cap=RUNTIME_CONFIG.ESTIMATE_MAX_SAMPLE_DOCUMENTS
    )

    # 3c-quater. Collection describe — the process-wide cache of composed agent guides (stamp-checked).
    CONTEXT.describe_cache = DescribeCache(ttl_seconds=RUNTIME_CONFIG.DESCRIBE_CACHE_TTL_SECONDS)

    # 3c-ter. Pipeline dry-run preview — runs the ingest graph INLINE on one document and returns a
    #         bounded report (IR summary + first N chunks + actual cost + execution trace) WITHOUT
    #         persisting anything. Reuses the pure engine (builder/validator/FlowEngine); the worker's
    #         persistence boundary is simply not attached. Bounded by the PREVIEW_* interactive caps.
    CONTEXT.preview_service = PreviewService(
        CONTEXT.database,
        timeout_seconds=RUNTIME_CONFIG.PREVIEW_RUN_TIMEOUT_SECONDS,
        chunk_text_max_chars=RUNTIME_CONFIG.PREVIEW_CHUNK_TEXT_MAX_CHARS,
    )

    # 3d. Metrics — refreshes the ops infra gauges (arq queue depth, job/worker counts) at scrape
    #     time and renders the Prometheus exposition (HTTP series fed passively by the middleware).
    CONTEXT.metrics_service = MetricsService(
        CONTEXT.database,
        CONTEXT.queue,
        scrape_timeout_seconds=RUNTIME_CONFIG.METRICS_SCRAPE_TIMEOUT_SECONDS,
        worker_alive_threshold_seconds=RUNTIME_CONFIG.WORKER_ALIVE_THRESHOLD_SECONDS,
    )

    # 3e. Capabilities — the public deployment self-description (GET /capabilities). The probe carries
    #     its own short TTL cache so a burst of discovery calls costs at most one sidecar round per
    #     window; both the probe timeout and the cache TTL are per-deployment knobs.
    CONTEXT.capabilities_service = CapabilitiesService(
        RUNTIME_CONFIG,
        SidecarProbe(
            timeout_seconds=RUNTIME_CONFIG.CAPABILITIES_PROBE_TIMEOUT_SECONDS,
            cache_ttl_seconds=RUNTIME_CONFIG.CAPABILITIES_CACHE_TTL_SECONDS,
        ),
    )

    # 3. Create the FastAPI application with all routers registered.
    fastapi_app = create_app(
        app_name=RUNTIME_CONFIG.FASTAPI_APP_NAME,
        debug=RUNTIME_CONFIG.FASTAPI_DEBUG_MODE,
        version=RUNTIME_CONFIG.FASTAPI_APP_VERSION,
        description="DocForge — the pipeline design surface API.",
        authenticator=CONTEXT.authenticator,
        rate_limit_settings=CONTEXT.rate_limit_settings,
        audit_settings=CONTEXT.audit_settings,
        body_limit_rules=BodyLimitRules.for_upload_routes(
            document_max_bytes=RUNTIME_CONFIG.DOCUMENT_UPLOAD_MAX_BYTES,
            import_max_bytes=RUNTIME_CONFIG.IMPORT_MAX_BUNDLE_BYTES,
            preview_max_bytes=RUNTIME_CONFIG.PREVIEW_MAX_BYTES,
        ),
    )

    # 4. Mount the compiled React frontend as static files at the root URL.
    # In dev mode, Vite serves the frontend separately — skip mounting if dist/ doesn't exist.
    if RUNTIME_CONFIG.PATH_ROOT_DIR_APP_FRONTEND.exists():
        fastapi_app.mount(
            "/",
            StaticFiles(directory=RUNTIME_CONFIG.PATH_ROOT_DIR_APP_FRONTEND, html=True),
            name="static",
        )

    # 5. CORS — origins from config (comma-separated; '*' allowed for local dev).
    origins = [
        o.strip() for o in RUNTIME_CONFIG.FASTAPI_CORS_ALLOWED_ORIGINS.split(",") if o.strip()
    ]
    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=CORS_EXPOSE_HEADERS,
    )

    return fastapi_app


app: FastAPI = _build_app()

__all__ = ["app"]
