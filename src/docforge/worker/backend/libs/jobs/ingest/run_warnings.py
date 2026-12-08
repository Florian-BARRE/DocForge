# ====== Code Summary ======
# RunWarnings — the non-fatal warning a DONE document carries (``document.warning_reason``), shared by
# the full run and the replay run. Two causes, joined when both apply: zero chunks (nothing retrievable
# was created) and items a fail-soft stage absorbed (their provider chain failed, they kept no value).
# The sentence carries counts and stage ids only, never an exception class or a provider message: the
# per-cause breakdown is the job's ``item_failures``, served by the API with its public categories.
# A replay runs only the downstream stages on the persisted chunks: the item-failure sentences of the
# stages it did NOT run are carried over from the document's current warning (their chunks still have
# no value), those of the stages it ran are recomputed from its record.

# ====== Standard Library Imports ======
import re
from collections.abc import Collection
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ItemFailureReport

ZERO_CHUNK_WARNING = (
    "Ingestion completed but produced 0 chunks — nothing retrievable was created "
    "(the document may be empty or image-only with no extractable text)."
)


# One item-failure sentence as ``__stage_sentence`` writes it (the stage id captured).
_STAGE_SENTENCE = re.compile(
    r"\d+ of \d+ items of stage '(?P<stage>[^']+)' failed and kept no value "
    r"\(see the job's item failures for the causes\)\."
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
        parts.extend(RunWarnings.__stage_sentence(stage, c) for stage, c in report.items())
        return " ".join(parts) or None

    @staticmethod
    def replay_reason(
        previous: str | None, bundle: Any, record: Any, replayed_stages: Collection[str]
    ) -> str | None:
        """
        The document's warning after a replay: carried-over stages + the stages the replay ran.

        Args:
            previous (str | None): The document's warning before the replay.
            bundle (Any): The replay's delivery (zero-chunk warning).
            record (Any): The replay's (downstream-only) execution record.
            replayed_stages (Collection[str]): The root stage ids the replay ran.

        Returns:
            str | None: The zero-chunk warning, the kept sentences of the stages the replay did not
                run, then the sentences of the stages it ran; None when nothing is left.
        """
        # 1. The stages the replay did not run keep their sentence: their chunks are the persisted ones.
        kept = [
            match.group(0)
            for match in _STAGE_SENTENCE.finditer(previous or "")
            if match.group("stage") not in set(replayed_stages)
        ]
        # 2. The replay's own warning (zero chunks + the stages it ran), the kept ones in between.
        fresh = RunWarnings.reason(bundle, record)
        if fresh is not None and fresh.startswith(ZERO_CHUNK_WARNING):
            head, tail = ZERO_CHUNK_WARNING, fresh[len(ZERO_CHUNK_WARNING) :].strip()
        else:
            head, tail = "", fresh or ""
        return " ".join(part for part in (head, *kept, tail) if part) or None

    @staticmethod
    def __stage_sentence(stage: str, counts: dict[str, Any]) -> str:
        """The item-failure sentence of one stage (``_STAGE_SENTENCE`` reads it back)."""
        return (
            f"{counts['failed']} of {counts['items']} items of stage '{stage}' failed and kept "
            f"no value (see the job's item failures for the causes)."
        )


__all__ = ["RunWarnings", "ZERO_CHUNK_WARNING"]
