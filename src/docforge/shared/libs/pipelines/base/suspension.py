# ====== Code Summary ======
# RunSuspended — the signal a node raises when its run cannot go on before a known instant (an
# exhausted provider quota whose reset is far, a schedule window still closed). It is control flow, not
# a failure: the engine never records it as a FAILED node, never follows an OnFailure edge or a SKIP
# policy for it, and lets it out of ``FlowEngine.execute`` (stamped with the root stage it stopped in),
# so the caller parks the job and resumes it at ``resume_at``. A ForEach that sees one item suspend
# cancels its other items and suspends as a whole. The signal carries codes and names only: never a
# provider message, a URL or a key (it reaches the job row and, later, the API).

# ====== Standard Library Imports ======
from collections.abc import Iterable, Mapping
from datetime import datetime
from enum import StrEnum


class SuspensionReason(StrEnum):
    """
    Why a run was suspended (the job's ``wait_reason``).

    Attributes:
        PROVIDER_QUOTA: A provider quota is exhausted until its reset.
        SCHEDULE_WINDOW: The collection's allowed hours are closed until the window opens.
    """

    PROVIDER_QUOTA = "provider_quota"
    SCHEDULE_WINDOW = "schedule_window"


class RunSuspended(Exception):  # noqa: N818 — a control-flow signal, like StopIteration, not an error
    """
    Raised by a node to suspend the whole run until ``resume_at``; the engine propagates it.

    Nodes must let it through: a node that catches every exception re-raises this one.

    Attributes:
        reason (SuspensionReason): Why the run stops.
        resume_at (datetime): When the run may go on (timezone-aware).
        scope (dict[str, str]): What the wait is about (codes and names only, e.g. the quota's
            profile and model), never a provider message, a URL or a key.
        stage (str | None): The root stage the run stopped in, stamped by the engine.
    """

    def __init__(
        self,
        reason: SuspensionReason,
        resume_at: datetime,
        scope: Mapping[str, str] | None = None,
        stage: str | None = None,
    ) -> None:
        """
        Args:
            reason (SuspensionReason): Why the run stops.
            resume_at (datetime): When the run may go on; must be timezone-aware.
            scope (Mapping[str, str] | None): What the wait is about (codes and names only).
            stage (str | None): The root stage, when the raiser knows it (the engine sets it).

        Raises:
            ValueError: ``resume_at`` is naive (its instant would depend on the worker's zone).
        """
        if resume_at.tzinfo is None or resume_at.utcoffset() is None:
            raise ValueError("RunSuspended.resume_at must be timezone-aware")
        super().__init__(f"run suspended ({reason.value}) until {resume_at.isoformat()}")
        self.reason = reason
        self.resume_at = resume_at
        self.scope: dict[str, str] = dict(scope or {})
        self.stage = stage

    def in_stage(self, stage: str) -> "RunSuspended":
        """
        Stamp the root stage the run stopped in, unless one is already set (the innermost wins).

        Args:
            stage (str): The root stage id.

        Returns:
            RunSuspended: This signal (for ``raise exc.in_stage(...)``).
        """
        if self.stage is None:
            self.stage = stage
        return self

    @staticmethod
    def latest(signals: Iterable["RunSuspended"]) -> "RunSuspended":
        """
        The signal that resumes last among several (fan-out items suspended together).

        Resuming at the latest instant is the only choice under which no item is refused again.

        Args:
            signals (Iterable[RunSuspended]): At least one signal.

        Returns:
            RunSuspended: The one with the latest ``resume_at`` (the first of equals).

        Raises:
            ValueError: No signal given.
        """
        ordered = list(signals)
        if not ordered:
            raise ValueError("RunSuspended.latest needs at least one signal")
        return max(ordered, key=lambda signal: signal.resume_at)


__all__ = ["RunSuspended", "SuspensionReason"]
