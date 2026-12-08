# ====== Code Summary ======
# ItemFailureSummary — how many items of one ForEach a fail-soft terminal absorbed, by error type. A
# fail-soft ForEach body (a metagen chain ending on ``metagen_skip``, a contextualize chain ending on
# ``keep_raw``) lets an item survive when every provider of its chain failed: the item then carries no
# value and the run still succeeds. This summary is what keeps those items visible: the engine stamps
# it on the ForEach's execution record, the worker persists it on the job, the API serves it as a
# warning. Only error CLASS NAMES are kept, never a message (a provider's text never travels here).
# ItemFailureReport folds a run's summaries per ROOT stage (the shape the job row stores).

# ====== Standard Library Imports ======
from typing import Any, Protocol

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field


class ItemFailureSummary(BaseModel):
    """
    The items of one ForEach whose failure a fail-soft terminal absorbed.

    Attributes:
        items (int): How many items the ForEach ran.
        failed (int): How many of them ended on a fail-soft terminal (no value produced).
        by_error_type (dict[str, int]): The absorbed failures counted by exception class name.
    """

    items: int = Field(ge=0)
    failed: int = Field(ge=0)
    by_error_type: dict[str, int] = Field(default_factory=dict)

    @classmethod
    def of(cls, items: int, error_types: list[str]) -> "ItemFailureSummary":
        """
        Count the absorbed failures of a ForEach run.

        Args:
            items (int): How many items the ForEach ran.
            error_types (list[str]): One exception class name per absorbed item failure.

        Returns:
            ItemFailureSummary: The totals and the per-error-type counts (most frequent first).
        """
        counts: dict[str, int] = {}
        for error_type in error_types:
            counts[error_type] = counts.get(error_type, 0) + 1
        ordered = dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))
        return cls(items=items, failed=len(error_types), by_error_type=ordered)

    def exceeds(self, max_failed_ratio: float | None) -> bool:
        """Whether the failed share is above ``max_failed_ratio`` (None = no limit, warn only)."""
        if max_failed_ratio is None or self.items == 0:
            return False
        return self.failed / self.items > max_failed_ratio

    def describe(self) -> str:
        """One line: ``failed/items items failed (Type ×n, …)`` — class names and counts only."""
        causes = ", ".join(f"{name} ×{count}" for name, count in self.by_error_type.items())
        return f"{self.failed}/{self.items} items failed" + (f" ({causes})" if causes else "")


class _Recorded(Protocol):
    """The two fields of an execution record the report walks (avoids importing the record here)."""

    node_id: str
    item_failures: ItemFailureSummary | None
    children: list[Any]


class ItemFailureReport:
    """Static fold of a run's ForEach item-failure summaries, keyed by root stage."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ItemFailureReport is a static-only class and cannot be instantiated.")

    @classmethod
    def from_record(cls, record: _Recorded) -> dict[str, dict[str, Any]] | None:
        """
        Fold every summary of a run's execution tree under the root stage that holds it.

        Args:
            record (_Recorded): The run's outermost execution record (the pipeline group).

        Returns:
            dict[str, dict[str, Any]] | None: root stage id → ``ItemFailureSummary`` as a dict
                (several ForEach of one stage summed); None when no item was absorbed anywhere.
        """
        report: dict[str, ItemFailureSummary] = {}
        for stage in record.children:
            summaries = cls.__collect(stage)
            if not summaries:
                continue
            errors = [
                name for s in summaries for name, n in s.by_error_type.items() for _ in range(n)
            ]
            report[stage.node_id] = ItemFailureSummary.of(sum(s.items for s in summaries), errors)
        return {stage: summary.model_dump() for stage, summary in report.items()} or None

    @classmethod
    def __collect(cls, record: _Recorded) -> list[ItemFailureSummary]:
        """Every summary in a subtree (a stage's own ForEach and any nested one)."""
        found = [record.item_failures] if record.item_failures is not None else []
        for child in record.children:
            found.extend(cls.__collect(child))
        return found


__all__ = ["ItemFailureSummary", "ItemFailureReport"]
