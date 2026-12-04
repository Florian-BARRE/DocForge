# ====== Code Summary ======
# QuotaAwareCall — one OpenAI-compatible chat call made under the node's QuotaPolicy. With the policy
# off (the default) it is a plain ``await operation()``: the client, its SDK retries and every error
# stay exactly as before. With ``mode=headers`` each attempt:
#   1. asks the gate (the shared budget, windowed by the node's allowed hours) for admission, holding
#      the reservation longer than the attempt can last; a deferral waits in place or suspends;
#   2. sends the request (the client's SDK retries are off, its response headers are read), bounded
#      by that same hold so it can never outlive its reservation;
#   3. settles the reservation: ``observe`` with the response headers (success or refusal) or
#      ``release`` when no answer came (timeout, transport error, cancellation).
# A refusal is classified (ProviderRefusalClassifier) and only a REFUSAL is sent again: a quota or
# busy refusal (429, 503 with Retry-After: nothing was processed, nothing was counted) waits in place
# within the policy's budget, else suspends the run (RunSuspended, reason and resume time, a scope of
# codes and names only). A billing refusal, a request larger than the per-minute limit and a 429 with
# no access to the model fail at once with a named error whose public category says why. Anything
# else (a timeout, a transport error, a 5xx, another 4xx) is re-raised unchanged and never resent
# here: it may have been processed. No provider message, URL or key reaches a raised error or a log.

# ====== Standard Library Imports ======
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TypeVar

# ====== Third-Party Library Imports ======
import openai
from loggerplusplus import loggerplusplus

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import (
    MIN_WAIT_SECONDS,
    AdmissionOutcome,
    ProviderRefusalClassifier,
    QuotaAdmission,
    QuotaGate,
    QuotaGateRegistry,
    QuotaKey,
    QuotaPolicy,
    QuotaUsage,
    QuotaWaitReason,
    RateLimitHeaders,
    RefusalClass,
    RefusalVerdict,
    ScheduleWindowGate,
    WaitScopeKey,
)
from shared_libs.public_models import OpenAICompatConfig

# ====== Local Project Imports ======
from .quota_errors import (
    ProviderBillingError,
    ProviderQuotaDeniedError,
    ProviderRequestTooLargeError,
)

_Result = TypeVar("_Result")

# How many request timeouts one attempt may last at most (the connect-phase self-heal, then the
# connect, write and read phases of the resend): the reservation is held, and the attempt bounded, by
# this many timeouts.
HOLD_TIMEOUTS = 4
_TOO_MANY_REQUESTS = 429
_WAITING = frozenset(
    {RefusalClass.QUOTA_SHORT, RefusalClass.QUOTA_LONG, RefusalClass.PROVIDER_BUSY}
)


class QuotaAwareCall:
    """Runs one chat call under a node's quota policy (a plain call when the policy is off)."""

    logger = loggerplusplus.bind(identifier="QuotaAwareCall")

    def __init__(
        self,
        policy: QuotaPolicy | None,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        label: str,
        gate: QuotaGate | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """
        Args:
            policy (QuotaPolicy | None): The node's quota policy; None = mode off.
            base_url (str): The endpoint called (folded into the quota key, never stored as is).
            api_key (str): The key used (only its fingerprint is kept, and only when active).
            model (str): The model requested (the quota is per model).
            timeout_seconds (float): The client's per-request timeout.
            label (str): A short caller identity for the log lines ("llm 'openai_compatible'").
            gate (QuotaGate | None): The gate to admit with; None = the process-wide one.
            clock (Callable[[], datetime] | None): Current timezone-aware instant; None = UTC now.
            sleep (Callable[[float], Awaitable[None]] | None): The in-place wait; None = asyncio.
        """
        self._policy = policy if policy is not None and policy.active else None
        # The quota key exists only for a quota-aware call: off, an endpoint the key cannot be built
        # from (an empty base_url or model, a valid stored config) must reach the provider as before.
        self._key = QuotaKey.for_account(base_url, api_key, model) if self._policy else None
        self._model = model
        self._hold_seconds = timeout_seconds * HOLD_TIMEOUTS
        self._label = label
        self._gate = gate
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep or asyncio.sleep

    @classmethod
    def for_endpoint(
        cls, policy: QuotaPolicy | None, endpoint: OpenAICompatConfig, label: str
    ) -> "QuotaAwareCall":
        """
        The call of a node on ``endpoint`` under ``policy``.

        Args:
            policy (QuotaPolicy | None): The node's quota policy; None = mode off.
            endpoint (OpenAICompatConfig): The endpoint called (url, key, model, timeout).
            label (str): A short caller identity for the log lines.

        Returns:
            QuotaAwareCall: The call, bound to the process-wide gate.
        """
        return cls(
            policy,
            base_url=endpoint.base_url,
            api_key=endpoint.api_key,
            model=endpoint.model,
            timeout_seconds=endpoint.timeout_seconds,
            label=label,
        )

    # ───── What the client is built with ─────

    @property
    def active(self) -> bool:
        """Whether the call is quota-aware (``mode=headers``)."""
        return self._policy is not None

    def sdk_max_retries(self, configured: int | None) -> int | None:
        """The SDK retry count to build the client with: 0 when quota-aware (this loop decides)."""
        return 0 if self.active else configured

    # ───── The call ─────

    async def run(
        self, operation: Callable[[], Awaitable[_Result]], estimate_tokens: int
    ) -> _Result:
        """
        Run ``operation`` (one chat request) under the policy.

        Args:
            operation (Callable[[], Awaitable]): Sends the request once; re-invoked for a resend.
            estimate_tokens (int): The request's token estimate (prompt, images, completion cap).

        Returns:
            The operation's result.

        Raises:
            RunSuspended: The quota (or the allowed hours) needs a wait longer than the budget.
            ProviderBillingError | ProviderRequestTooLargeError | ProviderQuotaDeniedError: A refusal
                that no wait can lift.
            Exception: Any other error of the operation, unchanged.
        """
        if self._policy is None or self._key is None:
            return await operation()
        policy, key = self._policy, self._key
        gate = ScheduleWindowGate.wrap(
            self._gate or QuotaGateRegistry.current(), policy.allowed_hours
        )
        classifier = ProviderRefusalClassifier(
            max_inline_wait_seconds=policy.max_inline_wait_seconds,
            minute_token_limit=policy.minute_token_limit,
        )
        waited, refusals = 0.0, 0
        while True:
            # 1. Admission against the shared budget (and the allowed hours).
            admission = await gate.admit(key, estimate_tokens, hold_seconds=self._hold_seconds)
            if admission.outcome is AdmissionOutcome.TOO_LARGE:
                raise ProviderRequestTooLargeError(self._model, estimate_tokens, admission.limit)
            if admission.outcome is AdmissionOutcome.DEFERRED:
                # A deferral always carries both (QuotaAdmission's invariants).
                reason = admission.reason or QuotaWaitReason.PROVIDER_QUOTA
                resume_at = admission.resume_at or self._clock()
                wait = (resume_at - self._clock()).total_seconds()
                waited = await self._wait_or_suspend(reason, resume_at, wait, waited)
                continue
            # 2. One request, settled whatever happens.
            try:
                result = await self._send(gate, admission, operation)
            except openai.APIStatusError as error:
                verdict = await self._settle_refusal(gate, admission, error, classifier)
                if verdict.refusal_class not in _WAITING:
                    self._raise_final(error, verdict, estimate_tokens)
            else:
                return result
            # The refusal is handled OUTSIDE its except block, so a suspension raised from here never
            # carries the provider error (and its message) as context.
            refusals += 1
            # 3. A quota or busy refusal: wait in place within the budget, else suspend.
            wait = verdict.wait_seconds or self._backoff(refusals)
            reason = (
                QuotaWaitReason.PROVIDER_BUSY
                if verdict.refusal_class is RefusalClass.PROVIDER_BUSY
                else QuotaWaitReason.PROVIDER_QUOTA
            )
            resume_at = self._clock() + timedelta(seconds=wait)
            if verdict.suspends or refusals > policy.max_inline_refusals:
                raise self._suspension(reason, resume_at, verdict)
            waited = await self._wait_or_suspend(reason, resume_at, wait, waited, verdict)

    async def _send(
        self,
        gate: QuotaGate,
        admission: QuotaAdmission,
        operation: Callable[[], Awaitable[_Result]],
    ) -> _Result:
        """Send once, bounded by the hold; observe a success, release a call that got no answer."""
        try:
            async with asyncio.timeout(self._hold_seconds):
                result = await operation()
        except openai.APIStatusError:
            raise  # an answer: settled by the caller with its headers
        except BaseException:
            await self._release(gate, admission)
            raise
        headers = RateLimitHeaders.parse(self._headers(result), self._clock())
        await gate.observe(admission, headers, self._usage(result))
        return result

    async def _settle_refusal(
        self,
        gate: QuotaGate,
        admission: QuotaAdmission,
        error: openai.APIStatusError,
        classifier: ProviderRefusalClassifier,
    ) -> RefusalVerdict:
        """Feed the refusal's headers to the budget, then classify it."""
        headers = RateLimitHeaders.parse(self._error_headers(error), self._clock())
        await gate.observe(admission, headers, None)
        return classifier.classify(
            error.status_code,
            headers,
            estimate_tokens=admission.estimate_tokens,
            error_code=getattr(error, "code", None),
            error_type=getattr(error, "type", None),
        )

    def _raise_final(
        self, error: openai.APIStatusError, verdict: RefusalVerdict, estimate_tokens: int
    ) -> None:
        """Fail a refusal no wait can lift with a named error; re-raise anything else unchanged."""
        refusal = verdict.refusal_class
        self.logger.warning(
            f"{self._label} provider refusal (status={error.status_code}, class={refusal}, "
            f"model={self._model})"
        )
        if refusal is RefusalClass.BILLING:
            raise ProviderBillingError(self._model) from None
        if refusal is RefusalClass.REQUEST_TOO_LARGE:
            raise ProviderRequestTooLargeError(self._model, estimate_tokens, None) from None
        if refusal is RefusalClass.PERMANENT and error.status_code == _TOO_MANY_REQUESTS:
            raise ProviderQuotaDeniedError(self._model) from None
        raise error

    async def _wait_or_suspend(
        self,
        reason: QuotaWaitReason,
        resume_at: datetime,
        wait: float,
        waited: float,
        verdict: RefusalVerdict | None = None,
    ) -> float:
        """Wait ``wait`` seconds in place when the budget allows, else suspend until ``resume_at``."""
        budget = self._policy.max_inline_wait_seconds if self._policy is not None else 0.0
        wait = max(wait, MIN_WAIT_SECONDS)
        if waited + wait > budget:
            raise self._suspension(reason, resume_at, verdict)
        self.logger.info(
            f"{self._label} waits {wait:.1f}s in place ({reason.value}, model={self._model})"
        )
        await self._sleep(wait)
        return waited + wait

    def _suspension(
        self, reason: QuotaWaitReason, resume_at: datetime, verdict: RefusalVerdict | None
    ) -> RunSuspended:
        """The signal that parks the run until ``resume_at``, with a scope of codes and names."""
        scope: dict[str, str] = {}
        if RunSuspended.is_scope_value(self._model):
            scope[WaitScopeKey.MODEL.value] = self._model
        if verdict is not None and verdict.dimension is not None:
            scope[WaitScopeKey.DIMENSION.value] = verdict.dimension.value
        if verdict is not None and verdict.window is not None:
            scope[WaitScopeKey.WINDOW.value] = verdict.window.value
        self.logger.info(
            f"{self._label} suspends the run ({reason.value}, model={self._model}) until "
            f"{resume_at.isoformat()}"
        )
        return RunSuspended(reason, resume_at, scope)

    @staticmethod
    async def _release(gate: QuotaGate, admission: QuotaAdmission) -> None:
        """Release a reservation even while the task is being cancelled (bounded by the gate)."""
        await asyncio.shield(gate.release(admission))

    @staticmethod
    def _backoff(refusals: int) -> float:
        """The wait after a refusal that gave no hint: 1, 2, 4, 8… seconds."""
        return MIN_WAIT_SECONDS * 2 ** (refusals - 1)

    @staticmethod
    def _headers(result: object) -> Mapping[str, str]:
        """The response headers of a chat answer (or of a structured output's raw message)."""
        message = result.get("raw") if isinstance(result, dict) else result
        metadata = getattr(message, "response_metadata", None)
        headers = metadata.get("headers") if isinstance(metadata, dict) else None
        return headers if isinstance(headers, Mapping) else {}

    @staticmethod
    def _error_headers(error: openai.APIStatusError) -> Mapping[str, str]:
        """The headers of a refusal's response ({} when the error carries none)."""
        headers = getattr(getattr(error, "response", None), "headers", None)
        return headers if isinstance(headers, Mapping) else {}

    @staticmethod
    def _usage(result: object) -> QuotaUsage | None:
        """What a successful call consumed, from its usage metadata (None when unreadable)."""
        message = result.get("raw") if isinstance(result, dict) else result
        meta = getattr(message, "usage_metadata", None)
        if not isinstance(meta, Mapping):
            return None
        try:
            details = meta.get("input_token_details") or {}
            prompt = int(meta["input_tokens"])
            return QuotaUsage(
                prompt_tokens=prompt,
                completion_tokens=int(meta["output_tokens"]),
                cached_tokens=min(int(details.get("cache_read") or 0), prompt),
            )
        except (KeyError, TypeError, ValueError):
            return None


__all__ = ["HOLD_TIMEOUTS", "QuotaAwareCall"]
