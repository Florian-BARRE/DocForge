# ====== Code Summary ======
# RunMemo — the resume memo of ONE ingest job: what its paid calls (MEMOIZE nodes, ForEach items
# included) already produced, kept across a suspension so a resumed run is served it instead of
# paying again. A run always makes progress: every paid output survives the wait.
#   * DURING a run, ``remember`` keeps each fresh output in memory (packed, bounded by entries and
#     bytes); nothing is written, so a run that never suspends costs no I/O.
#   * WHEN the run suspends, ``flush`` writes ONE cumulative artefact (everything served or produced
#     so far) to the existing artifact cache, keyed by (job, pipeline fingerprint, wait number).
#   * WHEN the job resumes, ``load`` reads the artefact of its last wait back, or, when that write
#     failed (the earlier artefacts are then still there, a failed flush deletes nothing) or a
#     cleanup failed, the latest earlier one still there; ``recall`` serves an entry by (node id,
#     input fingerprint). A last artefact the cache cap evicted has no earlier one left (its flush
#     dropped them): that resume starts afresh, as before the fallback.
#   * Only the latest artefact is kept: a successful ``flush`` drops the earlier ones (the new one
#     holds everything they held), and ``discard`` drops them all once the job ends.
# The key holds the job id, so another job or a re-ingest never reuses a model output, and the
# pipeline fingerprint, so a pipeline edited during the wait starts afresh. The cache GC (TTL, size
# cap, document delete) bounds what a crash leaves behind. Best effort: a store, load or delete error
# is logged, never raised. Memory: a run keeps its paid outputs in memory, up to MEMO_MAX_BYTES per
# job (plus one packed copy at a flush), whether it suspends or not.

# ====== Standard Library Imports ======
import hashlib
import json
import uuid

# ====== Third-Party Library Imports ======
import msgpack
from loggerplusplus import LoggerClass
from pydantic import BaseModel

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import NodeInput, NodeOutput
from shared_libs.pipelines.engine import ENGINE_CACHE_EPOCH
from shared_libs.services.db import Database
from shared_libs.services.db.postgresql.tables import ArtifactCache, ArtifactType

# ====== Local Project Imports ======
from .codec import ArtifactCodec

# The largest memo one job keeps (entries, then packed bytes); past it new outputs are not kept.
MEMO_MAX_ENTRIES = 20_000
MEMO_MAX_BYTES = 64 * 1024 * 1024
# The most earlier waits a load falls back through, and a cleanup reaches back to.
MEMO_MAX_LOOKBACK = 16
_SEP = "\x1f"


class RunMemo(LoggerClass):
    """The paid outputs of one ingest job, kept across its waits."""

    def __init__(
        self,
        database: Database,
        *,
        job_id: uuid.UUID,
        collection_id: uuid.UUID,
        document_id: uuid.UUID,
        blob: dict,
        wait_count: int,
        max_entries: int = MEMO_MAX_ENTRIES,
        max_bytes: int = MEMO_MAX_BYTES,
    ) -> None:
        """
        Args:
            database (Database): The data façade (its ``artifact_cache``).
            job_id (uuid.UUID): The job the memo belongs to (folded into every key).
            collection_id (uuid.UUID): Its collection (attribution, GC scope).
            document_id (uuid.UUID): Its document (attribution, cleanup on delete).
            blob (dict): The run's normalised pipeline blob (its fingerprint is folded in).
            wait_count (int): How many times the job waited before this run (0 for a first run).
            max_entries (int): The most entries kept.
            max_bytes (int): The most packed bytes kept.
        """
        LoggerClass.__init__(self)
        self._facade = database.artifact_cache
        self._job_id = job_id
        self._collection_id = collection_id
        self._document_id = document_id
        self._blob_fp = hashlib.sha256(
            json.dumps(blob, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()
        self._wait_count = wait_count
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._entries: dict[str, bytes] = {}
        self._bytes = 0
        self._fresh = 0
        self._full_logged = False

    @property
    def fresh(self) -> int:
        """How many outputs this run paid for and kept (served ones are not counted)."""
        return self._fresh

    def _artifact_key(self, wait_number: int) -> str:
        """The cache key of the memo written before the job's ``wait_number``-th wait."""
        parts = ("run_memo", str(self._job_id), self._blob_fp, str(wait_number), ENGINE_CACHE_EPOCH)
        return hashlib.sha256(_SEP.join(parts).encode()).hexdigest()

    @staticmethod
    def _entry_key(node_id: str, resolved_input: BaseModel) -> str:
        """One call's identity inside the memo: the node and the exact input it resolved."""
        input_fp = ArtifactCodec.sha256(ArtifactCodec.pack(resolved_input))
        return hashlib.sha256(_SEP.join((node_id, input_fp)).encode()).hexdigest()

    def _recent_waits(self, newest: int) -> range:
        """The wait numbers from ``newest`` down, at most MEMO_MAX_LOOKBACK of them, never below 1."""
        return range(newest, max(0, newest - MEMO_MAX_LOOKBACK), -1)

    async def load(self) -> int:
        """
        Read back the memo of the job's last wait, else of the latest earlier one; never raises.

        Each artefact is cumulative, so the latest one found holds everything the job kept up to it.

        Returns:
            int: How many entries were loaded (0 for a first run, a miss or an error).
        """
        if self._wait_count < 1:
            return 0
        try:
            for wait_number in self._recent_waits(self._wait_count):
                row = await self._facade.lookup(self._artifact_key(wait_number))
                if row is not None:
                    break
            else:
                self.logger.info(f"No resume memo for job {self._job_id} (it starts afresh)")
                return 0
            entries = msgpack.unpackb(await self._facade.load_bytes(row.content_hash), raw=False)
        except Exception as exc:
            self.logger.warning(
                f"Resume memo of job {self._job_id} unreadable (starts afresh): {exc}"
            )
            return 0
        for key, data in entries.items():
            self._keep(key, data)
        self.logger.info(
            f"Resume memo of job {self._job_id}: {len(self._entries)} entries loaded "
            f"(wait {wait_number} of {self._wait_count})"
        )
        return len(self._entries)

    async def recall(
        self, node_id: str, resolved_input: NodeInput, produces: type[NodeOutput]
    ) -> NodeOutput | None:
        """The output an earlier run of this job produced for this call, or None (never raises)."""
        if not self._entries:
            return None
        try:
            data = self._entries.get(self._entry_key(node_id, resolved_input))
            if data is None:
                return None
            return ArtifactCodec.unpack(data, produces)  # type: ignore[return-value]
        except Exception as exc:
            self.logger.warning(f"Resume memo entry of '{node_id}' unusable (runs it): {exc}")
            return None

    async def remember(self, node_id: str, resolved_input: NodeInput, output: NodeOutput) -> None:
        """Keep a freshly-paid output in memory (packed now: the run may change it later)."""
        try:
            key = self._entry_key(node_id, resolved_input)
            if key not in self._entries and self._keep(key, ArtifactCodec.pack(output)):
                self._fresh += 1
        except Exception as exc:
            self.logger.warning(f"Output of '{node_id}' not kept for a resume: {exc}")

    def _keep(self, key: str, data: bytes) -> bool:
        """Add one entry within the bounds; False (logged once) when the memo is full."""
        if len(self._entries) >= self._max_entries or self._bytes + len(data) > self._max_bytes:
            if not self._full_logged:
                self.logger.warning(f"Resume memo of job {self._job_id} is full; outputs not kept")
                self._full_logged = True
            return False
        self._entries[key] = data
        self._bytes += len(data)
        return True

    async def flush(self) -> int:
        """
        Write the cumulative memo for the coming wait; never raises.

        Returns:
            int: The outputs this run paid for that are now kept across the wait (0 when the write
                failed or there was nothing new): the run's progress.
        """
        if not self._entries:
            return 0
        try:
            data = msgpack.packb(self._entries, use_bin_type=True)
            row = ArtifactCache(
                cache_key=self._artifact_key(self._wait_count + 1),
                content_hash=ArtifactCodec.sha256(data),
                stage_key="run_memo",
                artifact_type=ArtifactType.RUN_MEMO,
                engine_version=ENGINE_CACHE_EPOCH,
                document_id=self._document_id,
                collection_id=self._collection_id,
                size_bytes=len(data),
            )
            await self._facade.store(row, data)
        except Exception as exc:
            self.logger.warning(f"Resume memo of job {self._job_id} not stored: {exc}")
            return 0
        self.logger.info(
            f"Resume memo of job {self._job_id} stored: {len(self._entries)} entries "
            f"({self._fresh} new, {len(data)} bytes)"
        )
        # The new artefact holds everything the earlier ones held: drop them (cache cap, TTL).
        await self._forget(self._recent_waits(self._wait_count))
        return self._fresh

    async def discard(self) -> None:
        """Drop the job's memo artefacts once it ended (done, failed, cancelled); never raises."""
        await self._forget(self._recent_waits(self._wait_count + 1))

    async def _forget(self, wait_numbers: range) -> None:
        """Delete the artefacts of these waits (absent ones are a no-op); a failure is logged."""
        if not wait_numbers:
            return
        try:
            await self._facade.forget([self._artifact_key(number) for number in wait_numbers])
        except Exception as exc:
            self.logger.warning(
                f"Earlier resume memos of job {self._job_id} not deleted (left to the cache GC): "
                f"{exc}"
            )


__all__ = ["MEMO_MAX_BYTES", "MEMO_MAX_ENTRIES", "RunMemo"]
