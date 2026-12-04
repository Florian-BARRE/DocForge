# ====== Code Summary ======
# RunCacheHook — the one hook a run hands the engine: the cross-run STAGE cache (StageCacheHook, only
# when the cache is enabled and the run is not forced) and the job's RESUME memo (RunMemo, every run
# of a job when the cache is enabled, forced ones included: it is scoped to the job, so it never
# changes what another run produces). It satisfies both engine seams, CacheHook and MemoHook, and
# delegates each to its owner.

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import NodeInput, NodeOutput

# ====== Local Project Imports ======
from .hook import StageCacheHook
from .memo import RunMemo


class RunCacheHook:
    """The stage cache (optional) and the resume memo of one run, behind the engine's two seams."""

    def __init__(self, stage: StageCacheHook | None, memo: RunMemo) -> None:
        """
        Args:
            stage (StageCacheHook | None): The cross-run stage cache, None when off or forced.
            memo (RunMemo): The job's resume memo.
        """
        self._stage = stage
        self.memo = memo

    @property
    def report(self) -> dict[str, str]:
        """The stage cache's per-stage outcome (empty without a stage cache)."""
        return self._stage.report if self._stage is not None else {}

    async def before(self, node_id: str, resolved_input: NodeInput) -> NodeOutput | None:
        """Stage-cache lookup; None without a stage cache."""
        if self._stage is None:
            return None
        return await self._stage.before(node_id, resolved_input)

    async def after(self, node_id: str, resolved_input: NodeInput, output: NodeOutput) -> None:
        """Stage-cache store; nothing without a stage cache."""
        if self._stage is not None:
            await self._stage.after(node_id, resolved_input, output)

    async def recall(
        self, node_id: str, resolved_input: NodeInput, produces: type[NodeOutput]
    ) -> NodeOutput | None:
        """Resume-memo lookup."""
        return await self.memo.recall(node_id, resolved_input, produces)

    async def remember(self, node_id: str, resolved_input: NodeInput, output: NodeOutput) -> None:
        """Resume-memo keep."""
        await self.memo.remember(node_id, resolved_input, output)


__all__ = ["RunCacheHook"]
