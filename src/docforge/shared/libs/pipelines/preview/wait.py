# ====== Code Summary ======
# PreviewWaitReport — the public view of a dry-run a provider refused until a known instant (the
# engine let RunSuspended out: a quota used up, a busy provider, a schedule window still closed). A
# preview cannot park and resume like an ingestion job, so the wait is served, never the signal's
# text: a fixed sentence per reason code naming the resume instant, and the structured wait (reason,
# resume_at, stage, scope). Shared by the app's inline route (its 503) and the worker preview job (an
# ok=false report), so both paths say the same thing.

# ====== Standard Library Imports ======
from datetime import UTC

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason

# ====== Local Project Imports ======
from .models import PreviewResponse, PreviewWait
from .projector import PreviewProjector

# The fixed, input-free sentence of each wait reason (the resume instant is appended).
_SENTENCES: dict[QuotaWaitReason, str] = {
    QuotaWaitReason.PROVIDER_QUOTA: "The provider quota of a pipeline node is used up",
    QuotaWaitReason.PROVIDER_BUSY: "The provider of a pipeline node is busy",
    QuotaWaitReason.SCHEDULE_WINDOW: "The provider of a pipeline node may only be called inside "
    "its allowed hours, closed",
}


class PreviewWaitReport:
    """Static helper: a RunSuspended signal → the served wait, its sentence and its report."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("PreviewWaitReport is a static-only class and cannot be instantiated.")

    @staticmethod
    def wait(signal: RunSuspended) -> PreviewWait:
        """
        The structured wait of a suspended dry-run (codes and names only, resume instant in UTC).

        Args:
            signal (RunSuspended): The suspension the run ended on.

        Returns:
            PreviewWait: reason, resume_at (UTC), stage and scope.
        """
        return PreviewWait(
            reason=signal.reason.value,
            resume_at=signal.resume_at.astimezone(UTC),
            stage=signal.stage,
            scope=dict(signal.scope),
        )

    @staticmethod
    def sentence(signal: RunSuspended) -> str:
        """
        The fixed sentence of a suspended dry-run, naming when to retry (never the signal's text).

        Args:
            signal (RunSuspended): The suspension the run ended on.

        Returns:
            str: e.g. ``"The provider quota of a pipeline node is used up until <UTC instant> —
                retry after it."``
        """
        resume_at = signal.resume_at.astimezone(UTC).isoformat()
        return f"{_SENTENCES[signal.reason]} until {resume_at} — retry after it."

    @classmethod
    def report(cls, source_filename: str, signal: RunSuspended) -> PreviewResponse:
        """
        The ok=false report of a suspended dry-run: no body, its sentence and its wait.

        Args:
            source_filename (str): The previewed source's filename.
            signal (RunSuspended): The suspension the run ended on.

        Returns:
            PreviewResponse: ok=false, ``error`` the fixed sentence, ``wait`` set.
        """
        failed = PreviewProjector.failed_precheck(source_filename, cls.sentence(signal))
        return failed.model_copy(update={"wait": cls.wait(signal)})


__all__ = ["PreviewWaitReport"]
