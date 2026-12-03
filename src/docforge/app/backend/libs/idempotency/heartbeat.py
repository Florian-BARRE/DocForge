# ====== Code Summary ======
# IdempotencyHeartbeat — keeps a running request's in-progress record visibly alive. While the handler
# runs, a background task renews the record's claim clock every third of the in-progress TTL, so a
# retry only reclaims (and re-runs) a record whose owner stopped renewing it — a crashed owner — never
# one whose handler is merely slow. ``stop()`` ends the loop between two renewals (never mid-write) and
# returns the claim clock the owner holds, which complete/drop then present to prove ownership.

# ====== Standard Library Imports ======
from __future__ import annotations

import asyncio
from datetime import datetime

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# ====== Local Project Imports ======
from .record_store import IdempotencyRecordStore

logger = loggerplusplus.bind(identifier="Idempotency")

# Renewals per in-progress TTL: a live owner renews well before a retry could judge it stale.
_RENEWALS_PER_TTL = 3

# Floor of the renewal interval, so a degenerate (zero) TTL never spins the loop.
_MIN_INTERVAL_SECONDS = 0.1


class IdempotencyHeartbeat:
    """Renew one in-progress record's claim clock while its owner's handler runs."""

    def __init__(
        self,
        store: IdempotencyRecordStore,
        *,
        actor_scope: str,
        method: str,
        path: str,
        key: str,
        claimed_at: datetime,
        inprogress_ttl_seconds: float,
    ) -> None:
        """
        Prepare the heartbeat of one claimed record (not started yet).

        Args:
            store (IdempotencyRecordStore): The record store the renewals go through.
            actor_scope (str): The record's resolved actor scope.
            method (str): The request's HTTP method.
            path (str): The concrete request path.
            key (str): The client-supplied idempotency key.
            claimed_at (datetime): The claim clock this request stamped when it won the record.
            inprogress_ttl_seconds (float): The window after which an unrenewed record is stale.
        """
        self._store = store
        self._record_id = (actor_scope, method, path, key)
        self._claimed_at = claimed_at
        self._interval = max(inprogress_ttl_seconds / _RENEWALS_PER_TTL, _MIN_INTERVAL_SECONDS)
        self._stopping = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the renewal loop in the background."""
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> datetime:
        """
        Stop the renewal loop (idempotent) and return the claim clock the owner now holds.

        Returns:
            datetime: The latest claim clock written by this owner.
        """
        # 1. Signal the loop and wait for it: it exits between renewals, so the returned clock is the
        #    one actually stored (a cancelled in-flight renewal could leave the two out of step).
        self._stopping.set()
        if self._task is not None:
            await self._task
        return self._claimed_at

    async def _run(self) -> None:
        """Renew the claim clock every interval until stopped or until the claim is lost."""
        actor_scope, method, path, key = self._record_id
        while True:
            # 1. Sleep one interval, waking early (and leaving) when the owner stops the heartbeat.
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._interval)
                return
            except TimeoutError:
                pass

            # 2. Renew; a claim no longer held (reclaimed, vanished, or out of step) ends the loop.
            renewed = await self._store.renew(actor_scope, method, path, key, self._claimed_at)
            if renewed is None:
                logger.warning(
                    f"Idempotency claim no longer held while running {method} {path} (reclaimed "
                    f"or renewal out of step); renewals stopped."
                )
                return
            self._claimed_at = renewed


__all__ = ["IdempotencyHeartbeat"]
