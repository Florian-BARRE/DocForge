# ====== Code Summary ======
# JobItemFailures — the job's warning: the items a fail-soft stage absorbed (its provider chain failed,
# the item kept no value), per stage and by public cause. Read from ``job.item_failures`` (the worker's
# per-stage counts by exception class name) and classified with the one FailureCategoryClassifier, so
# every caller reads a closed set of categories; the class names themselves are kept only for a
# read_technical caller (``for_principal``). A malformed stored value serves nothing rather than fail.

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus
from pydantic import BaseModel, Field, ValidationError

# ====== Local Project Imports ======
from ...libs.auth import AuthPrincipal
from ...libs.error_redaction import FailureCategoryClassifier, FailureDisclosure

_LOGGER = loggerplusplus.bind(identifier="JobItemFailures")


class _StoredStage(BaseModel):
    """One stage's counts as the worker stores them (class names, never a message)."""

    items: int = Field(ge=0)
    failed: int = Field(ge=0)
    by_error_type: dict[str, int] = Field(default_factory=dict)


class StageItemFailures(BaseModel):
    """
    The items one stage's fail-soft terminal absorbed.

    Attributes:
        stage (str): The root stage (its node id, e.g. ``meta_chunk_loop``).
        items (int): How many items the stage ran.
        failed (int): How many kept no value because their provider chain failed.
        by_category (dict[str, int]): The failures by public category (e.g. ``timeout``).
        by_error_type (dict[str, int] | None): The failures by exception class name; served only to
            a read_technical caller (None otherwise).
    """

    stage: str = Field(description="The stage (its node id) whose items failed.")
    items: int = Field(description="How many items the stage ran.")
    failed: int = Field(description="How many items kept no value (their provider chain failed).")
    by_category: dict[str, int] = Field(
        description="The failures by public category, e.g. {'timeout': 35, 'output_truncated': 30}."
    )
    by_error_type: dict[str, int] | None = Field(
        default=None,
        description="The failures by exception class name — read_technical callers only.",
    )


class JobItemFailures(BaseModel):
    """
    The job's warning: items its fail-soft stages absorbed, in total and per stage.

    Attributes:
        items (int): The items of the stages that absorbed at least one failure.
        failed (int): The absorbed failures across those stages.
        stages (list[StageItemFailures]): One entry per such stage, in stored order.
    """

    items: int = Field(description="Items run by the stages that absorbed a failure.")
    failed: int = Field(description="Items that kept no value, across those stages.")
    stages: list[StageItemFailures] = Field(description="The counts per stage, by cause.")

    @classmethod
    def from_column(cls, raw: Any) -> "JobItemFailures | None":
        """
        Build the served warning from the stored ``job.item_failures`` value.

        Args:
            raw (Any): The stored JSON (stage → {items, failed, by_error_type}), or None.

        Returns:
            JobItemFailures | None: The warning with both breakdowns, or None when nothing (or
                nothing readable) was stored.
        """
        # 1. Nothing stored, or not the shape the worker writes: serve nothing, never fail the read.
        if not isinstance(raw, dict) or not raw:
            return None
        stages: list[StageItemFailures] = []
        for stage, counts in raw.items():
            try:
                stored = _StoredStage.model_validate(counts)
            except ValidationError:
                _LOGGER.warning(f"Unreadable item_failures entry for stage {stage!r} — skipped")
                continue
            # 2. Classify each class name with the one classifier (a closed set of categories).
            by_category: dict[str, int] = {}
            for error_type, count in stored.by_error_type.items():
                category = FailureCategoryClassifier.from_error_type(error_type).value
                by_category[category] = by_category.get(category, 0) + count
            stages.append(
                StageItemFailures(
                    stage=str(stage),
                    items=stored.items,
                    failed=stored.failed,
                    by_category=by_category,
                    by_error_type=dict(stored.by_error_type),
                )
            )
        if not stages:
            return None
        return cls(
            items=sum(s.items for s in stages),
            failed=sum(s.failed for s in stages),
            stages=stages,
        )

    def for_principal(self, principal: AuthPrincipal) -> "JobItemFailures":
        """The warning as this caller may see it: class names only for read_technical."""
        if FailureDisclosure.sees_raw(principal):
            return self
        return self.model_copy(
            update={"stages": [s.model_copy(update={"by_error_type": None}) for s in self.stages]}
        )


__all__ = ["JobItemFailures", "StageItemFailures"]
