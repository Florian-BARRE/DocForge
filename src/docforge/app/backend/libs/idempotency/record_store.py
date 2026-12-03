# ====== Code Summary ======
# IdempotencyRecordStore — the middleware's access to the idempotency records (through the database
# façade on CONTEXT). A record is identified by (actor scope, method, CONCRETE path, key), and its
# in-progress owner by the claim clock it stamped (``claimed_at``): complete, renew and drop only act
# while the caller still holds that clock. The guard INSERT propagates its errors (the request then
# fails like any other store outage); every other call is best-effort: a store failure is logged and
# degraded (a lost reclaim, an unknown record, an uncached response, a skipped renewal, an undropped
# guard), never surfaced to the client.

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
        path: str,
        key: str,
        fingerprint: str,
        claimed_at: datetime,
    ) -> IdempotencyBegin:
        """
        Attempt the guard INSERT for a fresh record (the UNIQUE constraint is the concurrency guard).

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            path (str): The concrete request path (the record's resource scope).
            key (str): The client-supplied idempotency key.
            fingerprint (str): sha256 hex of the request body.
            claimed_at (datetime): This request's claim clock (stored as the record's start clock).

        Returns:
            IdempotencyBegin: ``created`` when this request won the insert, else the incumbent record.
        """
        # 1. Stamp the TTL horizon of a fresh record; a store error propagates (not best-effort).
        expires_at = claimed_at + timedelta(hours=self._settings.ttl_hours)
        return await CONTEXT.database.idempotency.begin(
            actor_scope=actor_scope,
            method=method,
            path=path,
            idempotency_key=key,
            request_fingerprint=fingerprint,
            expires_at=expires_at,
            claimed_at=claimed_at,
        )

    async def reclaim(
        self,
        actor_scope: str,
        method: str,
        path: str,
        key: str,
        fingerprint: str,
        claimed_at: datetime,
    ) -> bool:
        """
        Atomically claim a stale in-progress record for this request.

        Args:
            actor_scope (str): The resolved actor scope of the record.
            method (str): The request's HTTP method.
            path (str): The concrete request path.
            key (str): The client-supplied idempotency key.
            fingerprint (str): sha256 hex of THIS request's body (becomes the new owner's fingerprint).
            claimed_at (datetime): This request's claim clock (the record's new start clock).

        Returns:
            bool: True when this request won the claim; False when it was lost or the store failed.
        """
        # 1. Try the atomic conditional claim (best-effort: a store error → treat as lost → 409/replay).
        try:
            return await CONTEXT.database.idempotency.reclaim_stale(
                actor_scope=actor_scope,
                method=method,
                path=path,
                idempotency_key=key,
                request_fingerprint=fingerprint,
                expires_at=claimed_at + timedelta(hours=self._settings.ttl_hours),
                claimed_at=claimed_at,
                stale_before=claimed_at - timedelta(seconds=self._settings.inprogress_ttl_seconds),
            )
        except Exception as error:
            logger.warning(f"Idempotency reclaim failed (swallowed) for {method} {path}: {error}")
            return False

    async def get(
        self, actor_scope: str, method: str, path: str, key: str
    ) -> IdempotencyRecord | None:
        """
        Re-read the current record after a lost reclaim; swallow (log) any store failure.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            path (str): The concrete request path.
            key (str): The client-supplied idempotency key.

        Returns:
            IdempotencyRecord | None: The freshest record, or None on a read failure (→ treated as
                in-progress → 409 by the caller).
        """
        # 1. Best-effort point read — a failure degrades to 409 (never a correctness problem).
        try:
            return await CONTEXT.database.idempotency.get(
                actor_scope=actor_scope, method=method, path=path, idempotency_key=key
            )
        except Exception as error:
            logger.warning(f"Idempotency re-read failed (swallowed) for {method} {path}: {error}")
            return None

    async def complete(
        self,
        actor_scope: str,
        method: str,
        path: str,
        key: str,
        claimed_at: datetime,
        buffer: IdempotencyResponseBuffer,
    ) -> None:
        """
        Persist the cached response on the caller's record; swallow (log) any store failure.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            path (str): The concrete request path.
            key (str): The client-supplied idempotency key.
            claimed_at (datetime): The caller's current claim clock.
            buffer (IdempotencyResponseBuffer): The buffered response to cache.
        """
        # 1. Cache is best-effort: the client's response is already decided, so a store error must not
        #    surface — it merely means a retry re-runs instead of replaying (still correct, less optimal).
        try:
            owned = await CONTEXT.database.idempotency.complete(
                actor_scope=actor_scope,
                method=method,
                path=path,
                idempotency_key=key,
                response_status=buffer.status or 200,
                response_body=buffer.body,
                response_media_type=buffer.media_type,
                completed_at=datetime.now(UTC),
                claimed_at=claimed_at,
            )
        except Exception as error:
            logger.warning(f"Idempotency complete failed (swallowed) for {method} {path}: {error}")
            return
        # 2. The claim is no longer held: another request reclaimed the record (its outcome is the one
        #    kept), or a renewal committed without its answer reaching us, leaving the row in progress
        #    under a clock nobody holds — a same-body retry re-runs it after the in-progress TTL, as
        #    for a request that died.
        if not owned:
            logger.warning(
                f"Idempotency record of {method} {path} is no longer held (completed, reclaimed "
                f"or renewal out of step); its response was not cached."
            )

    async def renew(
        self, actor_scope: str, method: str, path: str, key: str, claimed_at: datetime
    ) -> datetime | None:
        """
        Move the caller's claim clock forward so its record is never judged stale while it runs.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            path (str): The concrete request path.
            key (str): The client-supplied idempotency key.
            claimed_at (datetime): The caller's current claim clock.

        Returns:
            datetime | None: The new claim clock when renewed; the current one when the store failed
                (the next renewal retries); None when the claim is no longer held (the record
                completed, vanished or was reclaimed, or a renewal committed without its answer
                reaching us, leaving the clocks out of step).
        """
        # 1. Best-effort conditional renewal: a store error keeps the current clock.
        renewed_at = datetime.now(UTC)
        try:
            owned = await CONTEXT.database.idempotency.renew(
                actor_scope=actor_scope,
                method=method,
                path=path,
                idempotency_key=key,
                claimed_at=claimed_at,
                renewed_at=renewed_at,
            )
        except Exception as error:
            logger.warning(f"Idempotency renew failed (swallowed) for {method} {path}: {error}")
            return claimed_at
        return renewed_at if owned else None

    async def drop(
        self, actor_scope: str, method: str, path: str, key: str, claimed_at: datetime
    ) -> None:
        """
        Delete the caller's in-progress record so a retry re-runs; swallow (log) any store failure.

        Args:
            actor_scope (str): The resolved actor scope.
            method (str): The request's HTTP method.
            path (str): The concrete request path.
            key (str): The client-supplied idempotency key.
            claimed_at (datetime): The caller's current claim clock (a reclaimed record is kept).
        """
        # 1. Best-effort drop: on failure the stale in-progress row simply 409s a retry until it
        #    expires and the GC prunes it — never a correctness problem, so the error is swallowed.
        try:
            await CONTEXT.database.idempotency.delete(
                actor_scope=actor_scope,
                method=method,
                path=path,
                idempotency_key=key,
                claimed_at=claimed_at,
            )
        except Exception as error:
            logger.warning(f"Idempotency drop failed (swallowed) for {method} {path}: {error}")


__all__ = ["IdempotencyRecordStore"]
