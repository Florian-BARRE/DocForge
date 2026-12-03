# ====== Code Summary ======
# ArqQueueSnapshot — which tracked job rows the arq queue still carries a message for. The
# lost-queued reaper pass needs it: a PENDING row whose message is gone (Redis restarted without
# persistence, or arq expired the message before a worker took it) is never run and keeps its locks.
# The snapshot reads the queue's sorted set, sizes the members' definitions (STRLEN), fetches the
# small ones in bounded MGET chunks, and keeps the job-row id each tracked task carries as its second
# argument. A member whose definition expired or cannot be decoded carries nothing: arq would drop it
# at pickup and never run it either. A large definition (a preview carrying uploaded bytes) is never
# loaded: no tracked message comes near the size cap.
#
# Two contracts it relies on, each pinned by a test:
#   * the enqueue contract of the API's QueueClient (``TRACKED_TASKS``: one task per JobKind, the
#     row id as its second positional argument) — tests/units/characterization/worker/
#     test_characterization_queue_snapshot.py enqueues through the real QueueClient;
#   * arq 0.28 keeps a job's sorted-set member and definition until the job FINISHES (a claimed,
#     running or retry-deferred job is still carried), so only a really lost message is missing.
# Bounded: a queue larger than the scan cap is not read at all (the caller skips the pass).

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from arq.constants import default_queue_name, job_key_prefix
from arq.jobs import DeserializationError, deserialize_job_raw

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import JobKind

# The arq task that drives each kind of pre-created job row (the row id is its 2nd argument).
TRACKED_TASKS: dict[JobKind, str] = {
    JobKind.INGEST: "ingest_document",
    JobKind.METADATA_SYNC: "sync_document_metadata",
    JobKind.REBUILD_INDEX: "rebuild_collection_index",
}
_TRACKED_NAMES = frozenset(TRACKED_TASKS.values())
# Members sized, then fetched, per round trip.
_CHUNK = 200
# A tracked message is a few hundred bytes; a definition above this is never loaded.
_MAX_DEFINITION_BYTES = 16_384


class ArqQueueSnapshot:
    """Read, bounded, the job-row ids the arq queue still carries a message for."""

    def __init__(self, redis: Any, max_scan: int) -> None:
        """
        Args:
            redis (Any): arq's Redis connection (the worker's ``ctx["redis"]``).
            max_scan (int): The largest queue the snapshot reads; a bigger one is not scanned.
        """
        self._redis = redis
        self._max_scan = max_scan

    async def tracked_job_ids(self) -> set[str] | None:
        """
        Return the job-row ids the queue carries, or None when the queue is too large to scan.

        Returns:
            set[str] | None: The row ids (as strings) of the tracked tasks still queued, in progress
                or waiting for a retry (arq keeps all three in its sorted set).
        """
        # 1. Bound the work before reading anything.
        if await self._redis.zcard(default_queue_name) > self._max_scan:
            return None
        members = await self._redis.zrange(default_queue_name, 0, -1)
        # 2. Per chunk: size every definition, fetch only the small ones, keep the tracked row ids.
        carried: set[str] = set()
        for start in range(0, len(members), _CHUNK):
            keys = [job_key_prefix + self._text(m) for m in members[start : start + _CHUNK]]
            small = await self._small_keys(keys)
            if not small:
                continue
            for raw in await self._redis.mget(small):
                row_id = self._row_id(raw)
                if row_id is not None:
                    carried.add(row_id)
        return carried

    async def _small_keys(self, keys: list[str]) -> list[str]:
        """The keys whose definition exists and stays under the size cap (one pipelined round trip)."""
        pipe = self._redis.pipeline(transaction=False)
        for key in keys:
            pipe.strlen(key)
        sizes = await pipe.execute()
        return [
            key for key, size in zip(keys, sizes, strict=True) if 0 < size <= _MAX_DEFINITION_BYTES
        ]

    @staticmethod
    def _text(member: bytes | str) -> str:
        """A queue member as text (redis-py returns bytes unless decoding is on)."""
        return member.decode() if isinstance(member, bytes) else member

    @staticmethod
    def _row_id(raw: bytes | None) -> str | None:
        """The row id a tracked task's definition carries, or None (expired, undecodable, untracked)."""
        if raw is None:
            return None
        try:
            function, args, _kwargs, _try, _enqueued = deserialize_job_raw(raw)
        except DeserializationError:
            return None
        if function not in _TRACKED_NAMES or len(args) < 2:
            return None
        return str(args[1])


__all__ = ["ArqQueueSnapshot", "TRACKED_TASKS"]
