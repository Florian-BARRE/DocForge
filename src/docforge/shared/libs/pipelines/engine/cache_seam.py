# ====== Code Summary ======
# CacheSeam — where the action runner consults the run's cache hook, in one place:
#   * the STAGE cache (CacheHook.before/after): only at a root-stage boundary, only for a CACHEABLE
#     node — a stored artefact shared across runs of the collection;
#   * the RESUME memo (MemoHook.recall/remember): at any depth (a ForEach item included), only for a
#     MEMOIZE node and only when the attached hook implements the memo — an output already paid for
#     by an earlier run of the same job.
# A served output skips the node's run. The hook contract is "never raises", and the seam still guards
# every call: a buggy hook degrades to a miss or an unstored output, never a failed node.

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ActionNode, NodeInput, NodeOutput

# ====== Local Project Imports ======
from .cache import MemoHook
from .context import RunContext


class CacheSeam(LoggerClass):
    """Serve an action's output from the stage cache or the resume memo, and store a fresh one."""

    def __init__(self) -> None:
        LoggerClass.__init__(self)

    @staticmethod
    def _stage_hook(node: ActionNode, context: RunContext, at_root: bool) -> Any | None:
        """The hook when this call is a root CACHEABLE stage boundary, else None."""
        if at_root and context.cache_hook is not None and getattr(node, "CACHEABLE", False):
            return context.cache_hook
        return None

    @staticmethod
    def _memo_hook(node: ActionNode, context: RunContext) -> MemoHook | None:
        """The hook when the node is MEMOIZE and the hook implements the memo, else None."""
        hook = context.cache_hook
        if getattr(node, "MEMOIZE", False) and isinstance(hook, MemoHook):
            return hook
        return None

    async def lookup(
        self, node: ActionNode, node_input: NodeInput, context: RunContext, at_root: bool
    ) -> NodeOutput | None:
        """
        The output to serve instead of running the node, or None to run it.

        Args:
            node (ActionNode): The node about to run.
            node_input (NodeInput): Its resolved input.
            context (RunContext): The run context (its ``cache_hook``).
            at_root (bool): Whether the node is a root-stage boundary.

        Returns:
            NodeOutput | None: A stage-cache hit, else a memo hit, else None.
        """
        stage = self._stage_hook(node, context, at_root)
        if stage is not None:
            try:
                cached = await stage.before(node.id, node_input)
            except Exception as exc:
                self.logger.warning(
                    f"Node '{node.id}' cache lookup errored; treating as miss: {exc}"
                )
                cached = None
            if cached is not None:
                return cached
        memo = self._memo_hook(node, context)
        if memo is None:
            return None
        try:
            return await memo.recall(node.id, node_input, node.Produces)
        except Exception as exc:
            self.logger.warning(f"Node '{node.id}' memo lookup errored; running it: {exc}")
            return None

    async def store(
        self,
        node: ActionNode,
        node_input: NodeInput,
        output: NodeOutput,
        context: RunContext,
        at_root: bool,
    ) -> None:
        """
        Hand a freshly-run node's output to the stage cache and the memo that want it (never raises).

        Args:
            node (ActionNode): The node that just ran.
            node_input (NodeInput): Its resolved input.
            output (NodeOutput): The output it produced.
            context (RunContext): The run context (its ``cache_hook``).
            at_root (bool): Whether the node is a root-stage boundary.
        """
        stage = self._stage_hook(node, context, at_root)
        if stage is not None:
            try:
                await stage.after(node.id, node_input, output)
            except Exception as exc:
                self.logger.warning(f"Node '{node.id}' cache store errored; not cached: {exc}")
        memo = self._memo_hook(node, context)
        if memo is not None:
            try:
                await memo.remember(node.id, node_input, output)
            except Exception as exc:
                self.logger.warning(f"Node '{node.id}' memo store errored; not kept: {exc}")


__all__ = ["CacheSeam"]
