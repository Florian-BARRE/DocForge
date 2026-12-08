# ====== Code Summary ======
# PreviewTimeLimit — the time limit of one worker preview and the setting it comes from. A preview runs
# the full ingest graph on one document, so it gets the time that document's ingestion would get (the
# collection's job_timeout_seconds, else the worker default WORKER_JOB_TIMEOUT_SECONDS, under the
# WORKER_JOB_TIMEOUT_MAX_SECONDS ceiling: RunLimits, the ingestion's own resolution), optionally lowered
# for every preview by WORKER_PREVIEW_RUN_TIMEOUT_SECONDS. A preview stopped by it says which limit
# stopped it and how to lift it, instead of a bare "pipeline exceeded N s".

# ====== Standard Library Imports ======
from dataclasses import dataclass

# ====== Local Project Imports ======
from .ingest.run_limits import RunLimits


@dataclass(frozen=True, slots=True)
class PreviewTimeLimit:
    """
    One preview's time limit and where it comes from.

    Attributes:
        seconds (float): The wall-clock limit of the whole preview (preflight included).
        source (str): The setting that fixed it, named for the caller.
        remedy (str): How to give the preview more time.
    """

    seconds: float
    source: str
    remedy: str

    @classmethod
    def resolve(
        cls,
        collection_job_timeout: float | None,
        default_job_timeout: float,
        max_job_timeout: float,
        preview_cap: float,
    ) -> "PreviewTimeLimit":
        """
        Resolve a preview's time limit exactly as the ingestion resolves its job timeout.

        Args:
            collection_job_timeout (float | None): The collection's job_timeout_seconds (None → default).
            default_job_timeout (float): The worker default (WORKER_JOB_TIMEOUT_SECONDS).
            max_job_timeout (float): The ceiling (WORKER_JOB_TIMEOUT_MAX_SECONDS).
            preview_cap (float): WORKER_PREVIEW_RUN_TIMEOUT_SECONDS; <= 0 means no extra cap.

        Returns:
            PreviewTimeLimit: The limit, its source and its remedy.

        Raises:
            ValueError: The collection's job timeout exceeds the ceiling (as for an ingestion).
        """
        # 1. The ingestion's own job timeout (fails above the ceiling, exactly like a real run).
        seconds = RunLimits.resolve_job_timeout(
            collection_job_timeout, default_job_timeout, max_job_timeout
        )
        if collection_job_timeout:
            source = "the collection's job_timeout_seconds"
            remedy = "raise the collection's job_timeout_seconds"
        else:
            source = "the worker default WORKER_JOB_TIMEOUT_SECONDS"
            remedy = "set the collection's job_timeout_seconds"

        # 2. The optional preview-only cap wins when it is lower.
        if 0 < preview_cap < seconds:
            return cls(
                preview_cap,
                "WORKER_PREVIEW_RUN_TIMEOUT_SECONDS",
                "raise or unset WORKER_PREVIEW_RUN_TIMEOUT_SECONDS",
            )
        return cls(seconds, source, f"{remedy} (at most WORKER_JOB_TIMEOUT_MAX_SECONDS)")

    def message(self) -> str:
        """The sentence a preview stopped by this limit reports."""
        return (
            f"The preview stopped at its time limit of {self.seconds:g} s, set by {self.source}: "
            f"{self.remedy} to give it more time."
        )


__all__ = ["PreviewTimeLimit"]
