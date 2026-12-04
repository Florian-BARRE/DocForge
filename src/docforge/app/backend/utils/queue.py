# ====== Code Summary ======
# QueueClient — the backend's ONLY contact with Redis: enqueue ingestion jobs (ids only, the
# worker rehydrates everything). The pool is created LAZILY on first use so the app boots and
# serves its design surface without Redis; the connection error surfaces exactly where Redis
# is genuinely required (an upload), never at startup.

# ====== Standard Library Imports ======
import asyncio
from datetime import timedelta

# ====== Third-Party Library Imports ======
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.constants import default_queue_name
from arq.jobs import Job, JobStatus
from arq.utils import timestamp_ms
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.observability import CorrelationContext

# A preview message carries the uploaded bytes (up to PREVIEW_MAX_BYTES) and Redis runs without
# eviction: it keeps arq's own 24h expiry, never the long one the tracked jobs get from the pool.
_PREVIEW_EXPIRES = timedelta(hours=24)


class QueueClient(LoggerClass):
    """Lazy arq pool + the typed enqueue calls the routers use."""

    def __init__(self, redis_url: str, job_expires_seconds: int) -> None:
        """
        Args:
            redis_url (str): The Redis DSN the worker listens on.
            job_expires_seconds (int): How long a queued message may wait for a worker before arq
                drops it unrun (the pool default; a preview message overrides it with 24h).
        """
        LoggerClass.__init__(self)
        self._settings = RedisSettings.from_dsn(redis_url)
        self._expires_ms = job_expires_seconds * 1000
        self._pool: ArqRedis | None = None
        # Serialises the first-use pool creation so two concurrent requests never race two pools.
        self._pool_lock = asyncio.Lock()

    async def __get_pool(self) -> ArqRedis:
        """Create the pool on first use (kept for the app's lifetime), race-free."""
        # 1. Fast path — the pool already exists, no lock contention.
        if self._pool is not None:
            return self._pool

        # 2. Serialise creation; re-check inside the lock (double-checked locking) so only the
        #    first waiter creates the pool and the rest reuse it.
        async with self._pool_lock:
            if self._pool is None:
                self._pool = await create_pool(self._settings, expires_extra_ms=self._expires_ms)
                self.logger.info(f"Queue pool connected")
        return self._pool

    def __correlation_kwargs(self) -> dict[str, str]:
        """
        Return the ambient request's correlation id as a task kwarg, or empty when none is bound.

        The id is bound by RequestIdMiddleware and read here from the shared ContextVar — enqueue
        always happens inside the request's async context, so no router needs to thread it through.
        It rides as a NORMAL ``correlation_id`` task kwarg (never a reserved arq control kwarg like
        ``_expires``), which the worker's ``with_correlation`` wrapper consumes to rebind the same id
        for the job's logs. Empty when unbound (e.g. a background enqueue) → the worker mints its own.

        Returns:
            dict[str, str]: ``{"correlation_id": <id>}`` or ``{}``.
        """
        correlation_id = CorrelationContext.get()
        return {"correlation_id": correlation_id} if correlation_id else {}

    async def enqueue_ingest(self, document_id: str, job_id: str, force: bool = False) -> None:
        """
        Enqueue one ingestion — the message carries IDS ONLY (retry-safe, light).

        The per-collection wall-clock job timeout is NOT an enqueue concern. arq has no per-message job
        timeout (``enqueue_job`` only accepts ``_job_id``/``_queue_name``/``_defer_*``/``_expires``),
        so the worker reads ``collection.job_timeout_seconds`` itself and hands it to the engine as
        the run's clean internal timeout; arq's uniform worker-level ``job_timeout`` (derived from
        the worker's WORKER_JOB_TIMEOUT_MAX_SECONDS hard ceiling) is the outer backstop. A
        per-collection job timeout up to that ceiling is authoritative; one ABOVE it fails fast on the
        worker (named), never silently truncated — raise WORKER_JOB_TIMEOUT_MAX_SECONDS for bigger.

        Args:
            document_id (str): The admitted document's UUID.
            job_id (str): The job row driving the lifecycle.
            force (bool): When True, ride a ``force`` task kwarg so the worker skips the stage cache
                (a full recompute). A normal task kwarg, never a reserved arq control kwarg.
        """
        pool = await self.__get_pool()
        await pool.enqueue_job(
            "ingest_document", document_id, job_id, force=force, **self.__correlation_kwargs()
        )
        self.logger.info(
            f"Enqueued ingestion for document {document_id} (job {job_id}, force={force})"
        )

    async def enqueue_export(self, collection_id: str, transfer_id: str) -> None:
        """
        Enqueue one collection EXPORT — the message carries IDS ONLY (retry-safe, light).

        Mirrors ``enqueue_ingest``: no arq control kwarg (``_job_timeout`` and friends) ever rides the
        wire — arq would serialize an unknown kwarg as a task argument and crash ``export_collection``.
        The worker drives the pre-created ``collection_transfer`` row through its lifecycle.

        Args:
            collection_id (str): The collection to export (UUID as string; the queue carries strings).
            transfer_id (str): The pre-created tracking row's id (UUID as string).
        """
        pool = await self.__get_pool()
        await pool.enqueue_job(
            "export_collection", collection_id, transfer_id, **self.__correlation_kwargs()
        )
        self.logger.info(f"Enqueued export for collection {collection_id} (transfer {transfer_id})")

    async def enqueue_import(
        self,
        s3_key: str,
        transfer_id: str,
        target_name: str | None,
        granting_key_id: str | None,
    ) -> None:
        """
        Enqueue one collection IMPORT — the message carries IDS/SCALARS ONLY (retry-safe, light).

        The uploaded bundle is already staged in S3 under ``s3_key``; the worker downloads, validates
        and restores it as a brand-new collection. As with every enqueue call, NO arq control kwarg is
        passed (an unknown kwarg lands as a task argument and crashes ``import_collection``).

        Args:
            s3_key (str): The staged bundle's object key in S3.
            transfer_id (str): The pre-created tracking row's id (UUID as string).
            target_name (str | None): Optional name for the new collection (collision → renamed).
            granting_key_id (str | None): The creating key's id (UUID as string) to grant ownership
                of the imported collection, or None for a full-access / keyless caller. Threaded so a
                list-scoped CREATE key gains access to the collection it created by importing — the
                grant happens worker-side, once the collection's id exists.
        """
        pool = await self.__get_pool()
        await pool.enqueue_job(
            "import_collection",
            s3_key,
            transfer_id,
            target_name,
            granting_key_id,
            **self.__correlation_kwargs(),
        )
        self.logger.info(f"Enqueued import from {s3_key} (transfer {transfer_id})")

    async def enqueue_preview(
        self,
        preview_id: str,
        collection_id: str,
        document_id: str | None,
        content: bytes | None,
        declared_meta: dict,
        filename: str,
        blob_override: dict | None,
        max_chunks: int | None,
    ) -> None:
        """
        Enqueue one NON-PERSISTENT dry-run preview — the worker runs the full graph and keeps the
        bounded report as the arq job result (polled by ``get_preview_result``), writing nothing.

        The uploaded bytes (already size-capped at the endpoint) ride THROUGH the queue so the general
        case works without any S3 staging or a transient DB table — the result lives only in Redis
        under ``preview_id`` with a short TTL. As with every enqueue call, no reserved arq control
        kwarg rides as a task arg: ``_job_id`` sets the pollable id and ``_expires`` keeps the message
        (it carries the uploaded bytes) to arq's 24h default instead of the pool's long expiry.

        Args:
            preview_id (str): The pollable preview id — also the arq ``_job_id`` (keys the result).
            collection_id (str): The collection whose contract + pipeline the run uses.
            document_id (str | None): An already-ingested document to dry-run (XOR ``content``).
            content (bytes | None): Uploaded source bytes (already capped) — None for a document id.
            declared_meta (dict): Caller-declared metadata for the uploaded-bytes case.
            filename (str): The uploaded file's name (used only with ``content``).
            blob_override (dict | None): A candidate pipeline blob to preview instead of the stored one.
            max_chunks (int | None): How many preview chunks to return (clamped by the worker ceiling).
        """
        pool = await self.__get_pool()
        await pool.enqueue_job(
            "preview_pipeline",
            preview_id,
            collection_id,
            document_id,
            content,
            declared_meta,
            filename,
            blob_override,
            max_chunks,
            _job_id=preview_id,
            _expires=_PREVIEW_EXPIRES,
            **self.__correlation_kwargs(),
        )
        self.logger.info(
            f"Enqueued preview {preview_id} for collection {collection_id} "
            f"(document_id={document_id}, uploaded={content is not None})"
        )

    async def get_preview_result(self, preview_id: str) -> tuple[str, dict | None, str | None]:
        """
        Poll a preview job: map its arq job state to a coarse status + the result when complete.

        The preview task never raises (a failed node / bad blob is DATA — ok=false in the returned
        report), so a completed job resolves to ``("done", <PreviewResponse dict>, None)``. A job
        whose worker was hard-killed (arq job_timeout / SIGTERM) can still complete unsuccessfully —
        that surfaces as ``("failed", None, <reason>)`` rather than a crash. An unknown/expired id is
        ``("not_found", None, None)`` (the TTL elapsed or the id never existed).

        Args:
            preview_id (str): The preview/job id returned at submission.

        Returns:
            tuple[str, dict | None, str | None]: ``(status, result_dict | None, error | None)`` where
                status is one of pending / running / done / failed / not_found.
        """
        # 1. One Redis round-trip for the coarse job state.
        pool = await self.__get_pool()
        job = Job(preview_id, pool)
        status = await job.status()

        # 2. Not yet terminal: map queued/deferred → pending, in-progress → running.
        if status == JobStatus.not_found:
            return "not_found", None, None
        if status in (JobStatus.deferred, JobStatus.queued):
            return "pending", None, None
        if status == JobStatus.in_progress:
            return "running", None, None

        # 3. Complete: read the stored result. Our task returns the report dict on success; an
        #    unsuccessful completion (hard kill / timeout) carries the failure object instead.
        info = await job.result_info()
        if info is None:
            # Terminal flag set but the result entry is not readable yet — treat as still running.
            return "running", None, None
        if info.success and isinstance(info.result, dict):
            return "done", info.result, None
        return "failed", None, f"{info.result}"

    async def enqueue_backfill(self, collection_id: str) -> None:
        """
        Enqueue the two collection-wide backfill repairs (filter payloads + meta vectors).

        The store-side repair after a schema edit made a field filterable/semantic: existing points
        get the newly denormalised values/vectors WITHOUT a content re-embed. Both tasks are
        idempotent (pure set_payload / partial vector update), so a spurious re-enqueue is harmless.

        Args:
            collection_id (str): The collection to backfill (UUID as string, the queue carries strings).
        """
        pool = await self.__get_pool()
        correlation_kwargs = self.__correlation_kwargs()
        await pool.enqueue_job("backfill_collection_filters", collection_id, **correlation_kwargs)
        await pool.enqueue_job(
            "backfill_collection_meta_vectors", collection_id, **correlation_kwargs
        )
        self.logger.info(f"Enqueued filter + meta-vector backfill for collection {collection_id}")

    async def enqueue_document_metadata_sync(self, document_id: str, job_id: str) -> str:
        """
        Enqueue the lightweight per-document metadata re-embed that follows a value edit.

        Fired after a ``PATCH /documents/{id}/metadata`` where a semantic/lexical field changed: the
        filterable payload was already repainted synchronously in the request; this re-embeds ONLY
        the document's short metadata VALUES into their named vectors (never the chunk content).
        Idempotent — a spurious re-enqueue only recomputes identical vectors.

        Like ingestion, this carries the PRE-CREATED tracked job row's id as a TASK ARGUMENT (never
        arq's reserved ``_job_id`` control kwarg) so the worker drives that row's lifecycle and the id
        returned to the client is the pollable DB job — not arq's internal id, which 404s on the jobs
        API. No reserved arq control kwarg rides as a task argument (it would crash the task).

        Args:
            document_id (str): The document to re-sync (UUID as string; the queue carries strings).
            job_id (str): The tracked ``metadata_sync`` job row's id (the worker marks it RUNNING→DONE).

        Returns:
            str: The DB job id (the pollable, tracked job) — echoed back so the caller returns it.
        """
        pool = await self.__get_pool()
        await pool.enqueue_job(
            "sync_document_metadata", document_id, job_id, **self.__correlation_kwargs()
        )
        self.logger.info(f"Enqueued metadata re-embed for document {document_id} (job {job_id})")
        return job_id

    async def enqueue_rebuild_index(self, collection_id: str, job_id: str) -> str:
        """
        Enqueue a collection's index rebuild, carrying its PRE-CREATED tracked job row's id.

        Args:
            collection_id (str): The collection to rebuild (UUID as string).
            job_id (str): The tracked ``rebuild_index`` job row's id (the worker drives it).

        Returns:
            str: The DB job id (the pollable job).
        """
        pool = await self.__get_pool()
        await pool.enqueue_job(
            "rebuild_collection_index", collection_id, job_id, **self.__correlation_kwargs()
        )
        self.logger.info(f"Enqueued index rebuild for collection {collection_id} (job {job_id})")
        return job_id

    async def queue_depth(self) -> int:
        """
        Return the arq queue backlog — jobs due now, enqueued and not finished yet.

        arq holds job ids in a Redis sorted set (the default queue name) from their enqueue until they
        FINISH: a claimed, running or retry-deferred job keeps its member (arq 0.28 removes it in
        ``finish_job``). A member's score is the instant it is due (its enqueue time, or the time it is
        deferred to). Only the members due now count: the deferred resume task of a WAITING job (due
        at its resume time, possibly days away) is not backlog, so a few parked jobs never make the
        bulk admission refuse new work nor inflate the /metrics ``docforge_arq_queue_depth`` gauge.
        The worker's lost-queued reaper pass reads the whole set itself (its own snapshot).

        Returns:
            int: The number of queued or in-flight jobs due now (0 when the queue is empty).
        """
        # 1. One Redis round-trip: count the members whose due instant has passed.
        pool = await self.__get_pool()
        return int(await pool.zcount(default_queue_name, "-inf", timestamp_ms()))

    async def close(self) -> None:
        """Close the pool if it was ever opened."""
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None


__all__ = ["QueueClient"]
