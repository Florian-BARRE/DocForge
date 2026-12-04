# ====== Code Summary ======
# ProviderWaitResponse — how the API serves a run its provider refused until a known instant, on
# the routes that cannot park it (search, the inline dry-run preview): a 503 carrying ``Retry-After``
# (whole seconds, at least 1), ``resume_at`` (UTC) and the wait's scope, filtered like a waiting
# job's (codes and a short model name only). Also filters the wait of a worker preview report read
# back from the queue (it is data, never trusted). One owner for these hints, so search and preview
# say "retry after" the same way.

# ====== Standard Library Imports ======
import math
from collections.abc import Mapping
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
from fastapi import HTTPException

# ====== Internal Project Imports ======
from shared_libs.pipelines.preview import PreviewResponse

# ====== Local Project Imports ======
from .models import JobWait


class ProviderWaitResponse:
    """Static helper: the 503 of a refused run, and the served wait of a preview report."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ProviderWaitResponse is a static-only class and cannot be instantiated.")

    @staticmethod
    def http_error(
        code: str, detail: str, resume_at: datetime, scope: Mapping[str, str]
    ) -> HTTPException:
        """
        The 503 of a run its provider refused until ``resume_at``, saying when to retry.

        Args:
            code (str): The machine-readable error code (e.g. ``provider_quota_exhausted``).
            detail (str): The served text (already following the disclosure rule).
            resume_at (datetime): When the provider accepts calls again (timezone-aware).
            scope (Mapping[str, str]): The wait's scope (filtered here before it is served).

        Returns:
            HTTPException: The 503 with ``Retry-After`` and ``{code, detail, resume_at, scope}``.
        """
        resume_utc = resume_at.astimezone(UTC)
        retry_after = max(1, math.ceil((resume_utc - datetime.now(UTC)).total_seconds()))
        return HTTPException(
            status_code=503,
            detail={
                "code": code,
                "detail": detail,
                "resume_at": resume_utc.isoformat(),
                "scope": JobWait.served_scope(dict(scope)),
            },
            headers={"Retry-After": str(retry_after)},
        )

    @staticmethod
    def served_preview(response: PreviewResponse) -> PreviewResponse:
        """
        A preview report whose wait (when set) holds only known codes and well-formed names.

        Args:
            response (PreviewResponse): The report (computed inline or read from the queue).

        Returns:
            PreviewResponse: The report, its wait filtered like a waiting job's.
        """
        wait = response.wait
        if wait is None:
            return response
        served = wait.model_copy(
            update={
                "reason": JobWait.served_reason(wait.reason),
                "stage": JobWait.served_stage(wait.stage),
                "scope": JobWait.served_scope(wait.scope),
            }
        )
        return response.model_copy(update={"wait": served})


__all__ = ["ProviderWaitResponse"]
