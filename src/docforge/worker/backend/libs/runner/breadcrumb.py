# ====== Code Summary ======
# FailureBreadcrumb — the single source of truth for WHERE a run died. It walks a failed execution
# record depth-first to the deepest node that actually raised (a group's own error is None; the fatal
# cause is a FAILED leaf nested in its children) and captures it structurally: the node, its kind, the
# exception type/message, and — when the failure sits inside a fan-out — the item index (the engine
# renames each foreach item's record to ``<body>[<index>]``). Both the job's free-text error string
# and its structured breadcrumb columns are derived from this ONE object. When the failing node fell
# through to a fallback (an OnFailure edge: the next parser of a chain) that failed too, the fallback
# failures ride along in ``fallbacks`` and in the reason, so the job error names every attempt — not
# only the first.

# ====== Standard Library Imports ======
import re

# ====== Third-Party Library Imports ======
from pydantic import BaseModel

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import NodeExecutionRecord, NodeStatus
from shared_libs.public_models import TextSanitizer

# A foreach stamps each item's record node_id as ``<body_id>[<index>]`` — the fan-out item marker.
_ITEM_INDEX_RE = re.compile(r"\[(\d+)\]$")


class FailureBreadcrumb(BaseModel):
    """The deepest node that raised in a failed run, located structurally.

    Attributes:
        node_id (str): The failing node's id.
        node_kind (str): The failing node's kind.
        error_type (str): The exception class name (e.g. "TimeoutError").
        message (str): The exception message.
        item_index (int | None): The fan-out item index the failure sits in (None outside a fan-out).
        fallbacks (list[FailureBreadcrumb]): The fallbacks it fell through to that failed too, in
            run order (empty when nothing was tried after it).
    """

    node_id: str
    node_kind: str
    error_type: str
    message: str
    item_index: int | None = None
    fallbacks: list["FailureBreadcrumb"] = []

    @classmethod
    def from_record(
        cls, record: NodeExecutionRecord, item_index: int | None = None
    ) -> "FailureBreadcrumb | None":
        """
        Find the deepest failed node in an execution record and describe it.

        Args:
            record (NodeExecutionRecord): The record to walk (recursed into its children).
            item_index (int | None): The fan-out item index inherited from an ancestor foreach frame.

        Returns:
            FailureBreadcrumb | None: The breadcrumb for the failing node, or None when no FAILED
            leaf in this subtree carries an error.
        """
        # 1. Adopt this frame's fan-out item index if its node_id encodes one (``<body>[<index>]``).
        match = _ITEM_INDEX_RE.search(record.node_id)
        current_index = int(match.group(1)) if match else item_index

        # 2. Depth-first — a nested failure is more specific than the group above it. Only a FAILED
        #    node's subtree holds the cause: a failed leaf under a SUCCESS group was recovered (an
        #    OnFailure fallback, a fail-soft terminal) and never what stopped the run.
        if record.status == NodeStatus.FAILED:
            found = cls.__from_children(record.children, current_index)
            if found is not None:
                return found

        # 3. This node is the culprit only if it FAILED with a captured error.
        if record.status == NodeStatus.FAILED and record.error is not None:
            # NUL guard at the source: the exception message can echo raw document bytes (incl. a
            # U+0000). Both the job's free-text error (via ``reason``) and the breadcrumb columns derive
            # from here, so stripping once keeps every downstream Postgres text write NUL-free.
            return cls(
                node_id=record.node_id,
                node_kind=record.kind,
                error_type=TextSanitizer.strip_nul(record.error.error_type),
                message=TextSanitizer.strip_nul(record.error.message),
                item_index=current_index,
            )
        return None

    @classmethod
    def __from_children(
        cls, children: list[NodeExecutionRecord], item_index: int | None
    ) -> "FailureBreadcrumb | None":
        """
        The breadcrumb of a FAILED record's children, with the fallbacks that failed after it.

        A foreach's children are its items (``<body>[<index>]``), run side by side: the first failed
        item is the cause. A group walk stops at its LAST failed child; a FAILED child is followed by
        another only through its OnFailure edge, so the unbroken run of failed children ending there
        is one fallback chain (docling, then the next parser): its first step is the cause, the
        others its failed fallbacks. A failure recovered earlier (a SUCCESS after it) is not part
        of it.

        Args:
            children (list[NodeExecutionRecord]): The failed record's children, in run order.
            item_index (int | None): The fan-out item index inherited from the ancestors.

        Returns:
            FailureBreadcrumb | None: The cause, or None when no child carries a failure.
        """
        # 1. Fan-out items: the first failed one, as before.
        if any(_ITEM_INDEX_RE.search(child.node_id) for child in children):
            for child in children:
                found = cls.from_record(child, item_index)
                if found is not None:
                    return found
            return None
        # 2. A group walk: the unbroken run of failed children ending at the last one.
        crumbs: list[FailureBreadcrumb] = []
        for child in reversed(children):
            if child.status != NodeStatus.FAILED:
                if crumbs:
                    break
                continue
            crumb = cls.from_record(child, item_index)
            if crumb is not None:
                crumbs.insert(0, crumb)
        if not crumbs:
            return None
        cause, *fallbacks = crumbs
        cause.fallbacks.extend(fallbacks)
        return cause

    @property
    def reason(self) -> str:
        """One-line reason: ``node (kind)[ item N]: ErrorType: message``, then each fallback's."""
        location = f" item {self.item_index}" if self.item_index is not None else ""
        reason = f"{self.node_id} ({self.node_kind}){location}: {self.error_type}: {self.message}"
        for fallback in self.fallbacks:
            reason += f"; then fallback {fallback.reason}"
        return reason


__all__ = ["FailureBreadcrumb"]
