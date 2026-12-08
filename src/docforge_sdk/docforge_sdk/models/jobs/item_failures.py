# ====== Code Summary ======
# The job's item-failure warning (``JobStatus.item_failures``): the items a fail-soft stage absorbed —
# its provider chain failed, the item kept no value — per stage and by public cause, plus the exception
# class names for a caller holding read_technical. Mirrors the backend's JobItemFailures.

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field


class StageItemFailures(BaseModel):
    """
    The items one stage's fail-soft terminal absorbed.

    Attributes:
        stage (str): The stage (its node id, e.g. ``meta_chunk_loop``).
        items (int): How many items the stage ran.
        failed (int): How many kept no value because their provider chain failed.
        by_category (dict[str, int]): The failures by public category (e.g. ``timeout``,
            ``output_truncated``).
        by_error_type (dict[str, int] | None): The failures by exception class name (read_technical
            callers only, else None).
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
        stages (list[StageItemFailures]): One entry per such stage.
    """

    items: int = Field(description="Items run by the stages that absorbed a failure.")
    failed: int = Field(description="Items that kept no value, across those stages.")
    stages: list[StageItemFailures] = Field(description="The counts per stage, by cause.")


__all__ = ["JobItemFailures", "StageItemFailures"]
