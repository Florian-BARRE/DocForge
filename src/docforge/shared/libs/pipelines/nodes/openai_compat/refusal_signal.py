# ====== Code Summary ======
# ProviderRefusalSignal — turns a refused OpenAI-compatible call into the RunSuspended signal of a
# caller that cannot wait for it (an inline search answers now or not at all), and builds the wait
# scope every suspension carries. A quota refusal (429 under a quota) becomes ``provider_quota``
# until the binding window resets, a busy refusal (503 with Retry-After) ``provider_busy`` until the
# delay it asks for. Any other error is not a wait: no signal. Only the status, the rate-limit headers
# and the error body's code and type are read; the provider's message never reaches the signal.

# ====== Standard Library Imports ======
from collections.abc import Mapping
from datetime import datetime, timedelta

# ====== Third-Party Library Imports ======
import openai

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import (
    ProviderRefusalClassifier,
    QuotaWaitReason,
    RateLimitHeaders,
    RefusalClass,
    RefusalVerdict,
    WaitScopeKey,
)

# The wait assumed for a quota refusal that names no reset (no header): one minute window.
DEFAULT_QUOTA_WAIT_SECONDS = 60.0

# The refusal classes that mean "wait", and the reason a suspension names for each.
_WAIT_REASONS: dict[RefusalClass, QuotaWaitReason] = {
    RefusalClass.QUOTA_SHORT: QuotaWaitReason.PROVIDER_QUOTA,
    RefusalClass.QUOTA_LONG: QuotaWaitReason.PROVIDER_QUOTA,
    RefusalClass.PROVIDER_BUSY: QuotaWaitReason.PROVIDER_BUSY,
}


class ProviderRefusalSignal:
    """Static reading of a refused provider call as a wait (its reason, end and scope)."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ProviderRefusalSignal is a static-only class and cannot be instantiated.")

    @staticmethod
    def scope(model: str, verdict: RefusalVerdict | None) -> dict[str, str]:
        """
        The scope of a wait: the model when it is a short name, the binding dimension and window.

        Args:
            model (str): The model name configured on the node.
            verdict (RefusalVerdict | None): The classified refusal, when there was one.

        Returns:
            dict[str, str]: Codes and names only (``WaitScopeKey`` keys), never a URL or a message.
        """
        scope: dict[str, str] = {}
        if RunSuspended.is_scope_value(model):
            scope[WaitScopeKey.MODEL.value] = model
        if verdict is not None and verdict.dimension is not None:
            scope[WaitScopeKey.DIMENSION.value] = verdict.dimension.value
        if verdict is not None and verdict.window is not None:
            scope[WaitScopeKey.WINDOW.value] = verdict.window.value
        return scope

    @classmethod
    def of(cls, error: BaseException, model: str, now: datetime) -> RunSuspended | None:
        """
        The suspension a refused call means, or None when the error is not a quota or busy refusal.

        Args:
            error (BaseException): What the call raised.
            model (str): The model name the call asked for (the scope's ``model``).
            now (datetime): The current instant, timezone-aware (the base of ``resume_at``).

        Returns:
            RunSuspended | None: ``provider_quota`` or ``provider_busy`` until the provider's reset or
                delay; None for a timeout, a transport error, a billing refusal or any other status.
        """
        # 1. Only an answered refusal carries a status and headers to read.
        if not isinstance(error, openai.APIStatusError):
            return None
        raw_headers = getattr(getattr(error, "response", None), "headers", None)
        headers = RateLimitHeaders.parse(
            raw_headers if isinstance(raw_headers, Mapping) else {}, now
        )
        # 2. Classified with no in-place budget: the caller cannot wait, every wait is a suspension.
        verdict = ProviderRefusalClassifier(max_inline_wait_seconds=0.0).classify(
            error.status_code,
            headers,
            error_code=getattr(error, "code", None),
            error_type=getattr(error, "type", None),
        )
        reason = _WAIT_REASONS.get(verdict.refusal_class)
        if reason is None:
            return None
        # 3. Until the reset the provider named, else one minute window.
        wait = (
            verdict.wait_seconds if verdict.wait_seconds is not None else DEFAULT_QUOTA_WAIT_SECONDS
        )
        return RunSuspended(reason, now + timedelta(seconds=wait), cls.scope(model, verdict))


__all__ = ["DEFAULT_QUOTA_WAIT_SECONDS", "ProviderRefusalSignal"]
