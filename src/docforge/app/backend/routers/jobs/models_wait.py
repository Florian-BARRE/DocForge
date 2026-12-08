# ====== Code Summary ======
# JobWait — why and until when a WAITING job is parked, as the jobs API serves it: a closed set of
# codes (reason, scope dimension and window, a stage-id shape) and a model name that never looks like a
# host, so a provider message, a URL or a key never reaches a response. Moved out of models.py
# unchanged.

# ====== Standard Library Imports ======
import re
from datetime import datetime
from typing import Any

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field

# ====== Internal Project Imports ======
from shared_libs.observability import ConfigDumpHelpers
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import (
    QuotaDimension,
    QuotaWaitReason,
    QuotaWindow,
    WaitScopeKey,
)
from shared_libs.services.db.postgresql.tables import JobStatus as JobStatusEnum

# The reason served for a stored code this server does not know (never the stored text itself).
_UNKNOWN_REASON = "unknown"
# A served wait is a closed set: the codes of each enum-valued scope key, and the stage-id shape.
_SCOPE_CODES: dict[str, frozenset[str]] = {
    WaitScopeKey.DIMENSION.value: frozenset(d.value for d in QuotaDimension),
    WaitScopeKey.WINDOW.value: frozenset(w.value for w in QuotaWindow),
}
_STAGE_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# What a model name never is: an IPv4 address or a host with a numeric port (``host:8443``).
_HOST_LIKE = re.compile(r"(?:^|[^0-9])\d{1,3}(?:\.\d{1,3}){3}(?:[^0-9]|$)|:\d{2,5}(?:/|$)")


class JobWait(BaseModel):
    """
    Why and until when a WAITING job is parked; set only while the job's status is ``waiting``.

    Attributes:
        reason (str): The fixed reason code: provider_quota, provider_busy or schedule_window.
        resume_at (datetime | None): When the job is due again (UTC).
        since (datetime | None): When the job's FIRST wait started (the base of the wait ceiling).
        count (int): How many times the job waited (this wait included).
        stage (str | None): The pipeline stage the job stopped in.
        scope (dict[str, str]): What the wait is about: ``model``, ``dimension``, ``window`` only.
    """

    reason: str = Field(
        description="Why the job waits — a fixed code: 'provider_quota' (the account's quota for "
        "the model is used up until its window resets), 'provider_busy' (the provider is overloaded "
        "and asked for a delay) or 'schedule_window' (the provider may only be called inside the "
        "collection's allowed hours, closed now). 'unknown' for a code this server does not know."
    )
    resume_at: datetime | None = Field(
        default=None, description="When the job is due again (UTC); it resumes by itself."
    )
    since: datetime | None = Field(
        default=None,
        description="When the job's first wait started; a job waiting longer than the wait ceiling "
        "(14 days) fails as provider_quota_wait_expired.",
    )
    count: int = Field(default=1, description="How many times the job waited, this wait included.")
    stage: str | None = Field(default=None, description="The pipeline stage the job stopped in.")
    scope: dict[str, str] = Field(
        default_factory=dict,
        description="What the wait is about — a closed set: 'model' (the model name configured on "
        "the node), 'dimension' ('requests' or 'tokens') and 'window' ('minute' or 'day'). Never a "
        "URL, a host, a key or a provider message.",
    )

    @classmethod
    def from_row(cls, job: Any) -> "JobWait | None":
        """
        The wait of a job row, or None when the job is not WAITING.

        Args:
            job (Any): The job row (its ``status`` and ``wait_*`` columns).

        Returns:
            JobWait | None: The served wait; None for any other status.
        """
        # 1. Only a parked job has a wait to show: a claim clears the current one.
        status = getattr(job, "status", None)
        if getattr(status, "value", status) != JobStatusEnum.WAITING.value:
            return None
        # 2. Serve only known codes and well-formed scope entries: the row is data, never trusted.
        return cls(
            reason=cls.served_reason(getattr(job, "wait_reason", None)),
            resume_at=getattr(job, "wait_resume_at", None),
            since=getattr(job, "wait_since", None),
            # A waiting job has waited at least once, this wait included (a NULL count reads 1).
            count=max(1, int(getattr(job, "wait_count", 0) or 0)),
            stage=cls.served_stage(getattr(job, "wait_stage", None)),
            scope=cls.served_scope(getattr(job, "wait_scope", None)),
        )

    @staticmethod
    def served_reason(raw: object) -> str:
        """The stored reason when it is a known code, else ``unknown``."""
        known = {reason.value for reason in QuotaWaitReason}
        return raw if isinstance(raw, str) and raw in known else _UNKNOWN_REASON

    @staticmethod
    def served_stage(raw: object) -> str | None:
        """The stage when it is a stage id (lowercase code), else None."""
        return raw if isinstance(raw, str) and _STAGE_ID.match(raw) else None

    @staticmethod
    def served_scope(raw: object) -> dict[str, str]:
        """The closed set (dimension/window codes, a model name); also filters a search's wait."""
        if not isinstance(raw, dict):
            return {}
        served: dict[str, str] = {}
        for key, value in raw.items():
            if key in _SCOPE_CODES and value in _SCOPE_CODES[key]:
                served[key] = value
            elif key == WaitScopeKey.MODEL.value and JobWait._is_model_name(value):
                served[key] = value
        return served

    @staticmethod
    def _is_model_name(value: object) -> bool:
        """A model name: a short scope value, not host-like, unchanged by the credential redactor."""
        return (
            RunSuspended.is_scope_value(value)
            and isinstance(value, str)
            and not _HOST_LIKE.search(value)
            and ConfigDumpHelpers.redact_text(value) == value
        )


__all__ = ["JobWait"]
