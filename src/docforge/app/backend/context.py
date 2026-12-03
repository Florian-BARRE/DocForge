# ====== Code Summary ======
# Typed service locator for DocForge. All shared services are accessed via CONTEXT —
# never imported directly in route files. Values are assigned in entrypoint.py at startup.

# ====== Standard Library Imports ======
# CONTEXT holds type annotations only (no runtime values), so its service-class imports are needed
# purely for typing. Deferring annotation evaluation lets the backend-local service imports live under
# TYPE_CHECKING — breaking the import cycle that arises when a service module (via the corpus filter
# shape) transitively re-enters the `backend` package before this module has finished importing.
from __future__ import annotations

from typing import TYPE_CHECKING

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerPlusPlus

# ====== Internal Project Imports ======
from config import RUNTIME_CONFIG
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.edit import GraphEditor
from shared_libs.pipelines.ingest.stages import StageCompiler
from shared_libs.pipelines.validation import GraphValidator
from shared_libs.services.db import Database

# ====== Local Project Imports ======
if TYPE_CHECKING:
    from .libs.audit import AuditSettings
    from .libs.auth import Authenticator, AuthSettings
    from .libs.capabilities import CapabilitiesService
    from .libs.describe import DescribeCache
    from .libs.estimate import CostEstimateService
    from .libs.health import CollectionHealthService, HealthProbeScheduler
    from .libs.metrics import MetricsService
    from .libs.preview import PreviewService
    from .libs.ratelimit import RateLimitSettings
    from .libs.reading import DocumentReader
    from .libs.route_settings import RouteSettings
    from .libs.search import ChunkBrowser, QueryEmbedderProbe, SearchService
    from .utils.queue import QueueClient


class CONTEXT:
    """
    Shared application context — typed service locator.

    Type annotations only. All values are assigned at startup in entrypoint.py.
    Access via CONTEXT.<attribute> anywhere in the codebase.
    Never instantiate this class.
    """

    # ── Core infrastructure ──────────────────────────────────────────────────
    logger: LoggerPlusPlus
    RUNTIME_CONFIG: type[RUNTIME_CONFIG]

    # ── API gates (built once from the runtime configuration, shared by the middlewares) ──
    # The settings are the live instances the gates read per request; the authenticator (and its
    # process-level key cache) is shared by the auth middleware and the keys/whoami routes.
    auth_settings: AuthSettings
    rate_limit_settings: RateLimitSettings
    audit_settings: AuditSettings
    authenticator: Authenticator

    # ── Route settings (built once from the runtime configuration, read by the routers per request) ──
    route_settings: RouteSettings

    # ── Pipeline design surface ──────────────────────────────────────────────
    pipeline_builder: PipelineBuilder
    graph_validator: GraphValidator
    graph_editor: GraphEditor
    stage_compiler: StageCompiler

    # ── Stores + queue (admission writes and status reads — execution is the worker's) ──
    database: Database
    queue: QueueClient

    # ── Search execution (the graph-based search pipeline runs INLINE in the request) ──
    # The /collections/{id}/search endpoint is NOT cut over to this yet; it is the invocation
    # seam for the search graph (a later phase wires it to a route).
    search_service: SearchService
    # Backs POST /collections/{id}/chunks/browse — the query-less, filter-only ordered chunk listing.
    chunk_browser: ChunkBrowser
    # Classifies a failed search encode (permanent vs transient) under the provider egress allowlist.
    query_embedder_probe: QueryEmbedderProbe
    # Backs GET /documents/{id}/outline + GET /chunks/{id}/context — reading a document piecemeal.
    document_reader: DocumentReader

    # ── Collection health (on-demand, zero-spend reachability + build probe) ──
    # Backs GET /collections/{id}/health — builds both graphs, sweeps their providers, rolls up.
    health_service: CollectionHealthService
    # Probes a collection in the background after each blob write (the fleet list reads the result).
    health_probes: HealthProbeScheduler

    # ── Collection describe (the bounded, stamp-validated cache of composed agent guides) ──
    describe_cache: DescribeCache

    # ── Cost estimate (on-demand, zero-spend pre-hoc token/$/volume preview of an ingestion) ──
    # Backs POST /collections/{id}/estimate — reads config + cheap doc stats, runs the pure estimator.
    estimate_service: CostEstimateService

    # ── Pipeline dry-run preview (on-demand, NON-persisting inline ingestion run on one document) ──
    # Backs POST /collections/{id}/pipeline/preview — runs the ingest graph inline (no DB/S3/Qdrant
    # write) and returns an IR summary + first N chunks + actual cost + execution trace.
    preview_service: PreviewService

    # ── Metrics (Prometheus /metrics — infra-gauge refresh + exposition rendering) ──
    # Backs GET /metrics; the HTTP request series are fed passively by HttpMetricsMiddleware.
    metrics_service: MetricsService

    # ── Capabilities (public GET /capabilities — deployment self-description) ──
    # Reports version/auth/GPU + sidecar reachability (short-cached probe) + the per-family kind matrix.
    capabilities_service: CapabilitiesService
