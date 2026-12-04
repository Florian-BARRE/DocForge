# ====== Code Summary ======
# Typed service locator for the worker — the mirror of the app's CONTEXT. All shared services
# are accessed via CONTEXT (never passed around through arq's ctx dict); values are assigned at
# startup in lifespan.py. Never instantiated.

# ====== Standard Library Imports ======
# CONTEXT holds type annotations only, so deferring their evaluation lets the jobs settings be imported
# under TYPE_CHECKING: the jobs package itself imports this module (an import cycle at runtime).
from __future__ import annotations

from typing import TYPE_CHECKING

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerPlusPlus
from redis.asyncio import Redis

# ====== Internal Project Imports ======
from shared_libs.services.db import Database
from shared_libs.services.db.s3 import S3Client

# ====== Local Project Imports ======
from .libs.heartbeat import HeartbeatWriter
from .libs.runner import PipelineRunner

if TYPE_CHECKING:
    from .libs.jobs import JobsSettings


class CONTEXT:
    """
    Shared worker context — typed service locator.

    Type annotations only. All values are assigned at startup (lifespan.startup).
    Access via CONTEXT.<attribute> anywhere in the worker code.
    """

    # ── Core infrastructure ──
    logger: LoggerPlusPlus

    # ── Stores (the single contact point + the raw S3 client for original bytes) ──
    database: Database
    s3: S3Client

    # ── Execution ──
    runner: PipelineRunner
    worker_id: str
    worker_name: str
    job_timeout_seconds: float
    # The arq jobs' settings, built once from the runtime configuration (the jobs never read it).
    jobs_settings: JobsSettings
    # Dedicated Redis client of the shared-embedder limiter (absent when the guard is disabled).
    limiter_redis: Redis
    # Dedicated Redis client of the shared quota ledger (absent when the ledger is disabled).
    quota_redis: Redis

    # ── Liveness ──
    heartbeat: HeartbeatWriter
