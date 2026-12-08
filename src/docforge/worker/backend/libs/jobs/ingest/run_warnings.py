# ====== Code Summary ======
# RunWarnings — the non-fatal warning a DONE document carries (``document.warning_reason``), shared by
# the full run and the replay run. Two causes, joined when both apply: zero chunks (nothing retrievable
# was created) and items a fail-soft stage absorbed (their provider chain failed, they kept no value).
# The sentence carries counts and stage ids only, never an exception class or a provider message: the
# per-cause breakdown is the job's ``item_failures``, served by the API with its public categories.

# ====== Standard Library Imports ======
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ItemFailureReport

ZERO_CHUNK_WARNING = (
    "Ingestion completed but produced 0 chunks — nothing retrievable was created "
    "(the document may be empty or image-only with no extractable text)."
)


class RunWarnings:
    """Static builder of a completed run's document warning."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("RunWarnings is a static-only class and cannot be instantiated.")

    @staticmethod
    def reason(bundle: Any, record: Any) -> str | None:
        """
        The document's warning for a completed run, or None when the run is clean.

        Args:
            bundle (Any): The run's delivery (its ``chunks`` decide the zero-chunk warning).
            record (Any): The run's outermost execution record (its absorbed item failures); None
                when the caller has none (only the zero-chunk warning then applies).

        Returns:
            str | None: One or two sentences, or None (a clean re-run then clears an old warning).
        """
        parts: list[str] = []
        if not bundle.chunks:
            parts.append(ZERO_CHUNK_WARNING)
        report = (ItemFailureReport.from_record(record) if record is not None else None) or {}
        for stage, counts in report.items():
            parts.append(
                f"{counts['failed']} of {counts['items']} items of stage '{stage}' failed and kept "
                f"no value (see the job's item failures for the causes)."
            )
        return " ".join(parts) or None


__all__ = ["RunWarnings", "ZERO_CHUNK_WARNING"]
