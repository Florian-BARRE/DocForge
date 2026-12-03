# ====== Code Summary ======
# HealthProbeScheduler — runs a collection's health probe in the BACKGROUND after each blob write, so
# the fleet list can show a recorded result (with its date) instead of an unprobed "ready". The write
# that triggered it never waits for it and never fails because of it. The work is bounded: each probe
# has a wall-clock cap, at most one probe per collection runs at a time (a write landing during a
# probe asks for ONE rerun, since the running probe covers the older blobs), the number of collections
# probing at once is capped, and ``aclose`` cancels whatever is still running at shutdown.

# ====== Standard Library Imports ======
import asyncio
import uuid
from typing import Protocol

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# The default wall-clock cap of one background probe: above the sweep's own per-provider budgets, so
# it only trips on a probe that hangs as a whole.
DEFAULT_PROBE_TIMEOUT_SECONDS = 60.0
# The default cap on collections probing at once (a bulk import must not open hundreds of sweeps).
DEFAULT_MAX_PENDING = 32


class HealthProber(Protocol):
    """What the scheduler runs: a probe that records its own result (CollectionHealthService)."""

    async def check(self, collection_id: uuid.UUID) -> object: ...


class HealthProbeScheduler(LoggerClass):
    """Fire-and-forget, bounded background health probes, one at a time per collection."""

    def __init__(
        self,
        prober: HealthProber,
        *,
        timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
        max_pending: int = DEFAULT_MAX_PENDING,
    ) -> None:
        """
        Args:
            prober (HealthProber): Runs and records one collection's probe.
            timeout_seconds (float): Wall-clock cap of one probe (a timed-out probe records nothing,
                so the list keeps saying unchecked rather than guessing).
            max_pending (int): Cap on collections probing at once; beyond it a request is dropped
                (logged) and the list says unchecked until the next write or on-demand check.
        """
        LoggerClass.__init__(self)
        self._prober = prober
        self._timeout_seconds = timeout_seconds
        self._max_pending = max_pending
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._rerun: set[uuid.UUID] = set()
        self._closed = False

    def schedule(self, collection_id: uuid.UUID) -> None:
        """
        Ask for a background probe of a collection (returns at once; needs a running event loop).

        Args:
            collection_id (uuid.UUID): The collection whose blobs were just written.
        """
        # 1. Shut down → nothing new starts.
        if self._closed:
            return
        # 2. A probe is already running on older blobs → one rerun once it ends.
        if collection_id in self._tasks:
            self._rerun.add(collection_id)
            return
        # 3. Too many collections probing at once → drop it (the list stays honest: unchecked).
        if len(self._tasks) >= self._max_pending:
            self.logger.warning(
                f"Health probe dropped (collection_id={collection_id}): "
                f"{self._max_pending} probes already running"
            )
            return
        task = asyncio.get_running_loop().create_task(self.__run(collection_id))
        self._tasks[collection_id] = task
        task.add_done_callback(lambda _task: self.__finished(collection_id))

    async def __run(self, collection_id: uuid.UUID) -> None:
        """Run one capped probe; every failure is logged by category, never raised."""
        self.logger.info(f"START background health probe (collection_id={collection_id})")
        try:
            await asyncio.wait_for(self._prober.check(collection_id), timeout=self._timeout_seconds)
        except TimeoutError:
            self.logger.warning(
                f"Background health probe timed out after {self._timeout_seconds}s "
                f"(collection_id={collection_id})"
            )
            return
        except Exception as exc:  # noqa: BLE001 — a background probe must never surface an error.
            self.logger.warning(
                f"Background health probe failed (collection_id={collection_id}): "
                f"{type(exc).__name__}"
            )
            return
        self.logger.info(f"END background health probe (collection_id={collection_id})")

    def __finished(self, collection_id: uuid.UUID) -> None:
        """Forget a finished probe and start the rerun a write asked for meanwhile."""
        self._tasks.pop(collection_id, None)
        if collection_id in self._rerun:
            self._rerun.discard(collection_id)
            self.schedule(collection_id)

    async def aclose(self) -> None:
        """Cancel the probes still running (application shutdown) and wait for them to stop."""
        self._closed = True
        self._rerun.clear()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


__all__ = ["HealthProbeScheduler", "HealthProber"]
