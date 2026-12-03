# ====== Code Summary ======
# ArqQueueSnapshot — which tracked job rows the arq queue still carries a message for. The
# lost-queued reaper pass needs it: a PENDING row whose message is gone (Redis restarted without
# persistence, or arq expired the message before a worker took it) is never run and keeps its locks.
# The snapshot reads the queue's sorted set, then the job definitions in bounded MGET chunks, and keeps
# the job-row id each tracked task carries as its second argument. A queue member whose definition
# expired or cannot be decoded carries nothing: arq would drop it at pickup and never run it either.
# Bounded: a queue larger than the scan cap is not read at all (the caller skips the pass).

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from arq.constants import default_queue_name, job_key_prefix
from arq.jobs import DeserializationError, deserialize_job_raw

# The tasks that drive a pre-created job row, which each receive the row id as their 2nd argument.
_TRACKED_TASKS = frozenset(
    {"ingest_document", "sync_document_metadata", "rebuild_collection_index"}
)
# Job definitions fetched per MGET round trip.
_MGET_CHUNK = 500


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
        # 2. Fetch the definitions chunk by chunk and keep the tracked row ids.
        carried: set[str] = set()
        for start in range(0, len(members), _MGET_CHUNK):
            keys = [job_key_prefix + self._text(m) for m in members[start : start + _MGET_CHUNK]]
            for raw in await self._redis.mget(keys):
                row_id = self._row_id(raw)
                if row_id is not None:
                    carried.add(row_id)
        return carried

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
        if function not in _TRACKED_TASKS or len(args) < 2:
            return None
        return str(args[1])


__all__ = ["ArqQueueSnapshot"]
