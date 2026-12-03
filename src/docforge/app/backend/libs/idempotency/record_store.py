# ====== Code Summary ======
# IdempotencyRecordStore — the middleware's access to the idempotency records (through the database
# façade on CONTEXT). The guard INSERT propagates its errors (the request then fails like any other
# store outage); every other call is best-effort: a store failure is logged and degraded (a lost
# reclaim, an unknown record, an uncached response, an undropped guard), never surfaced to the client.

# ====== Standard Library Imports ======
from __future__ import annotations

from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import IdempotencyBegin, IdempotencyRecord

# ====== Local Project Imports ======
from ...context import CONTEXT
from .response_buffer import IdempotencyResponseBuffer
from .settings import IdempotencySettings

# The middleware's logger identifier: the store's warnings read exactly as they did inline.
logger = loggerplusplus.bind(identifier="Idempotency")


class IdempotencyRecordStore:
    """The idempotency record operations the middleware needs, with their failure policy."""

    def __init__(self, settings: IdempotencySettings) -> None:
        """
        Hold the injected settings (the TTL windows stamped on a claimed record).

        Args:
            settings (IdempotencySettings): The injected, frozen idempotency configuration.
        """
        self._settings = settings

    async def begin(
        self,
        actor_scope: str,
        method: str,
        template: str,
        key: str,
        fingerprint: str,
    ) -> IdempotencyBegin:
        """
        Attempt the guard INSERT for a fresh record (the UNIQUE constraint is the concurrency guard).

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            template (str): The matched route TEMPLATE (the store's low-cardinality ``path``).
            key (str): The client-supplied idempotency key.
            fingerprint (str): sha256 hex of the request body.

        Returns:
            IdempotencyBegin: ``created`` when this request won the insert, else the incumbent record.
        """
        # 1. Stamp the TTL horizon of a fresh record; a store error propagates (not best-effort).
        expires_at = datetime.now(UTC) + timedelta(hours=self._settings.ttl_hours)
        return await CONTEXT.database.idempotency.begin(
            actor_scope=actor_scope,
            method=method,
            path=template,
            idempotency_key=key,
            request_fingerprint=fingerprint,
            expires_at=expires_at,
        )

    async def reclaim(
        self,
        actor_scope: str,
        method: str,
        template: str,
        key: str,
        fingerprint: str,
    ) -> bool:
        """
        Atomically claim a stale in-progress record for this request.

        Args:
            actor_scope (str): The resolved actor scope of the record.
            method (str): The request's HTTP method.
            template (str): The matched route TEMPLATE.
            key (str): The client-supplied idempotency key.
            fingerprint (str): sha256 hex of THIS request's body (becomes the new owner's fingerprint).

        Returns:
            bool: True when this request won the claim; False when it was lost or the store failed.
        """
        # 1. Try the atomic conditional claim (best-effort: a store error → treat as lost → 409/replay).
        now = datetime.now(UTC)
        try:
            return await CONTEXT.database.idempotency.reclaim_stale(
                actor_scope=actor_scope,
                method=method,
                path=template,
                idempotency_key=key,
                request_fingerprint=fingerprint,
                expires_at=now + timedelta(hours=self._settings.ttl_hours),
                claimed_at=now,
                stale_before=now - timedelta(seconds=self._settings.inprogress_ttl_seconds),
            )
        except Exception as error:
            logger.warning(
                f"Idempotency reclaim failed (swallowed) for {method} {template}: {error}"
            )
            return False

    async def get(
        self, actor_scope: str, method: str, template: str, key: str
    ) -> IdempotencyRecord | None:
        """
        Re-read the current record after a lost reclaim; swallow (log) any store failure.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            template (str): The matched route TEMPLATE.
            key (str): The client-supplied idempotency key.

        Returns:
            IdempotencyRecord | None: The freshest record, or None on a read failure (→ treated as
                in-progress → 409 by the caller).
        """
        # 1. Best-effort point read — a failure degrades to 409 (never a correctness problem).
        try:
            return await CONTEXT.database.idempotency.get(
                actor_scope=actor_scope, method=method, path=template, idempotency_key=key
            )
        except Exception as error:
            logger.warning(
                f"Idempotency re-read failed (swallowed) for {method} {template}: {error}"
            )
            return None

    async def complete(
        self,
        actor_scope: str,
        method: str,
        template: str,
        key: str,
        buffer: IdempotencyResponseBuffer,
    ) -> None:
        """
        Persist the cached response on the record; swallow (log) any store failure.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            template (str): The matched route TEMPLATE.
            key (str): The client-supplied idempotency key.
            buffer (IdempotencyResponseBuffer): The buffered response to cache.
        """
        # 1. Cache is best-effort: the client's response is already decided, so a store error must not
        #    surface — it merely means a retry re-runs instead of replaying (still correct, less optimal).
        try:
            await CONTEXT.database.idempotency.complete(
                actor_scope=actor_scope,
                method=method,
                path=template,
                idempotency_key=key,
                response_status=buffer.status or 200,
                response_body=buffer.body,
                response_media_type=buffer.media_type,
                completed_at=datetime.now(UTC),
            )
        except Exception as error:
            logger.warning(
                f"Idempotency complete failed (swallowed) for {method} {template}: {error}"
            )

    async def drop(self, actor_scope: str, method: str, template: str, key: str) -> None:
        """
        Delete the in-progress record so a retry re-runs; swallow (log) any store failure.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            template (str): The matched route TEMPLATE.
            key (str): The client-supplied idempotency key.
        """
        # 1. Best-effort drop: on failure the stale in-progress row simply 409s a retry until it
        #    expires and the GC prunes it — never a correctness problem, so the error is swallowed.
        try:
            await CONTEXT.database.idempotency.delete(
                actor_scope=actor_scope, method=method, path=template, idempotency_key=key
            )
        except Exception as error:
            logger.warning(f"Idempotency drop failed (swallowed) for {method} {template}: {error}")


__all__ = ["IdempotencyRecordStore"]
