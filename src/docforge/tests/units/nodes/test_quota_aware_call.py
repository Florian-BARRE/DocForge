# ====== Code Summary ======
# QuotaAwareCall with a scripted operation, a recording gate, a fixed clock and a recorded sleep (no
# network, no wait). Off (no policy, or mode off): a plain call, the gate never consulted, errors
# unchanged. Headers: every attempt is admitted with a hold of HOLD_TIMEOUTS timeouts and settled
# exactly once (observe with the headers, or release without an answer, cancellation included); a
# quota or busy refusal waits in place within the budget, else suspends the run with a scope of codes
# only; billing, too-large and no-access refusals fail at once with a named error; anything else
# (5xx, timeout) is re-raised and never resent. No provider message, URL or key reaches an error.

# ====== Standard Library Imports ======
import asyncio
from datetime import UTC, datetime, time, timedelta

# ====== Third-Party Library Imports ======
import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import (
    AllowedHours,
    NoOpQuotaGate,
    QuotaAdmission,
    QuotaGate,
    QuotaMode,
    QuotaPolicy,
    QuotaWaitReason,
)
from shared_libs.pipelines.nodes.llm.openai_compatible.config import LlmOpenAICompatibleConfig
from shared_libs.pipelines.nodes.openai_compat import (
    HOLD_TIMEOUTS,
    ChatTokenEstimate,
    ProviderBillingError,
    ProviderQuotaDeniedError,
    ProviderRequestTooLargeError,
    QuotaAwareCall,
)

NOW = datetime(2026, 12, 4, 11, 0, tzinfo=UTC)  # 12:00 in Paris
URL = "https://provider.example.test/v1"
API_KEY = "sk-live-FAKE-0123456789abcdef"  # gitleaks:allow — a fake key that must never surface
PROVIDER_TEXT = "internal detail http://10.0.0.1/secret"
HEADERS = {"x-ratelimit-limit-requests": "50", "x-ratelimit-remaining-requests": "12"}
HEADERS |= {"x-ratelimit-reset-requests": "30s"}
ON = QuotaPolicy(mode=QuotaMode.HEADERS)


class RecordingGate(QuotaGate):
    """Grants (or answers as told) and records every admission and settlement."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.events: list[tuple] = []

    async def admit(self, key, estimate_tokens, *, hold_seconds=None) -> QuotaAdmission:
        self.events.append(("admit", estimate_tokens, hold_seconds))
        answer = self.answers.pop(0) if self.answers else "grant"
        if answer == "defer":
            return QuotaAdmission.deferred(key, estimate_tokens, NOW + timedelta(seconds=20))
        if answer == "too_large":
            return QuotaAdmission.too_large(key, estimate_tokens, 10)
        return QuotaAdmission.granted(key, estimate_tokens, f"r{len(self.events)}")

    async def observe(self, admission, headers, usage) -> None:
        self.events.append(("observe", headers.requests is not None, usage))

    async def release(self, admission) -> None:
        self.events.append(("release", admission.reservation_id))


def _refusal(status: int, headers: dict | None = None, **error) -> openai.APIStatusError:
    request = httpx2.Request("POST", f"{URL}/chat/completions")
    body = {"message": PROVIDER_TEXT, "type": "test", **error}
    response = httpx2.Response(status, request=request, headers=headers or {}, json={"error": body})
    kind = {429: openai.RateLimitError, 400: openai.BadRequestError}
    return kind.get(status, openai.InternalServerError)(PROVIDER_TEXT, response=response, body=body)


class Script:
    """An operation answering each attempt from a script: an error to raise, else a message."""

    def __init__(self, *steps: object) -> None:
        self.steps = list(steps)
        self.sends = 0

    async def __call__(self) -> AIMessage:
        self.sends += 1
        step = self.steps.pop(0) if self.steps else "ok"
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return await step()
        return AIMessage(
            content="answer",
            response_metadata={"headers": HEADERS},
            usage_metadata={"input_tokens": 40, "output_tokens": 2, "total_tokens": 42},
        )


def _call(policy: QuotaPolicy | None, gate: QuotaGate, sleeps: list[float], timeout=60.0):
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return QuotaAwareCall(
        policy,
        base_url=URL,
        api_key=API_KEY,
        model="org/model-a",
        timeout_seconds=timeout,
        label="llm 'test'",
        gate=gate,
        clock=lambda: NOW,
        sleep=sleep,
    )


def _run(call: QuotaAwareCall, script: Script, estimate: int = 100):
    return asyncio.run(call.run(script, estimate))


# ───── Off: today's behaviour ─────


@pytest.mark.parametrize("policy", [None, QuotaPolicy()])
def test_off_is_a_plain_call_and_never_consults_the_gate(policy) -> None:
    gate, sleeps = RecordingGate(), []
    call = _call(policy, gate, sleeps)
    refusal = _refusal(429, {"x-ratelimit-reset-requests": "20s"})

    with pytest.raises(openai.RateLimitError) as raised:
        _run(call, Script(refusal))

    assert raised.value is refusal and gate.events == [] and sleeps == []
    assert not call.active and call.sdk_max_retries(4) == 4 and call.sdk_max_retries(None) is None


@pytest.mark.parametrize(("base_url", "model"), [("", "m"), (URL, "")])
def test_off_never_builds_a_quota_key(base_url: str, model: str) -> None:
    """An empty base_url or model is a valid stored config: off, the request still goes out."""
    call = QuotaAwareCall(
        None, base_url=base_url, api_key="", model=model, timeout_seconds=1.0, label="t"
    )
    script = Script()
    assert asyncio.run(call.run(script, 1)).content == "answer" and script.sends == 1


def test_an_unset_policy_is_absent_from_the_stored_config() -> None:
    config = LlmOpenAICompatibleConfig(base_url=URL, api_key="k", model="m")
    assert "quota" not in config.model_dump(mode="json")
    stored = LlmOpenAICompatibleConfig(
        base_url=URL, api_key="k", model="m", quota={"mode": "headers"}
    )
    assert stored.model_dump(mode="json")["quota"]["mode"] == "headers"


def test_allowed_hours_need_the_headers_mode() -> None:
    hours = {"start": "22:00", "end": "04:00"}
    with pytest.raises(ValidationError):
        QuotaPolicy(allowed_hours=hours)
    assert QuotaPolicy(mode="headers", allowed_hours=hours).allowed_hours is not None


# ───── Headers: admission and settlement ─────


def test_a_success_is_observed_with_its_headers_and_usage() -> None:
    gate, sleeps = RecordingGate(), []
    call = _call(ON, gate, sleeps, timeout=30.0)

    answer = _run(call, Script())

    assert answer.content == "answer" and call.active and call.sdk_max_retries(4) == 0
    (_, estimate, hold), (_, saw_headers, usage) = gate.events
    assert (estimate, hold) == (100, 30.0 * HOLD_TIMEOUTS)
    assert saw_headers and usage.prompt_tokens == 40 and usage.completion_tokens == 2


def test_a_short_quota_refusal_waits_in_place_then_resends() -> None:
    gate, sleeps = RecordingGate(), []
    script = Script(_refusal(429, _reset("20s")))

    _run(_call(ON, gate, sleeps), script)

    assert script.sends == 2 and sleeps == [20.0]
    assert [event[0] for event in gate.events] == ["admit", "observe", "admit", "observe"]
    assert gate.events[1][2] is None  # a refusal is not counted


def test_a_long_quota_refusal_suspends_the_run_with_a_scope_of_codes() -> None:
    gate, sleeps = RecordingGate(), []
    headers = {"x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "0"}
    script = Script(_refusal(429, headers | {"x-ratelimit-reset-requests": "5h"}))

    with pytest.raises(RunSuspended) as raised:
        _run(_call(ON, gate, sleeps), script)

    suspended = raised.value
    assert suspended.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert suspended.resume_at == NOW + timedelta(hours=5)
    assert suspended.scope == {"model": "org/model-a", "dimension": "requests", "window": "day"}
    assert suspended.__context__ is None and suspended.__cause__ is None
    assert script.sends == 1 and sleeps == []


@pytest.mark.parametrize(("retry_after", "suspends"), [("30", False), ("600", True)])
def test_a_busy_provider_waits_or_suspends(retry_after: str, suspends: bool) -> None:
    gate, sleeps = RecordingGate(), []
    script = Script(_refusal(503, {"retry-after": retry_after}))
    call = _call(ON, gate, sleeps)

    if suspends:
        with pytest.raises(RunSuspended) as raised:
            _run(call, script)
        assert raised.value.reason is QuotaWaitReason.PROVIDER_BUSY
    else:
        _run(call, script)
        assert sleeps == [30.0] and script.sends == 2


def test_the_in_place_budget_and_the_refusal_count_bound_the_waits() -> None:
    policy = QuotaPolicy(mode="headers", max_inline_wait_seconds=50, max_inline_refusals=5)
    gate, sleeps = RecordingGate(), []
    script = Script(*[_refusal(429, _reset("20s")) for _ in range(3)])

    with pytest.raises(RunSuspended) as raised:
        _run(_call(policy, gate, sleeps), script)
    assert sleeps == [20.0, 20.0] and script.sends == 3  # a third 20 s would pass 50 s
    assert raised.value.__context__ is None  # the provider error never rides along

    tight = QuotaPolicy(mode="headers", max_inline_refusals=1)
    with pytest.raises(RunSuspended):
        _run(_call(tight, RecordingGate(), []), Script(_refusal(429), _refusal(429)))


def test_a_refusal_without_a_hint_backs_off() -> None:
    sleeps: list[float] = []
    _run(_call(ON, RecordingGate(), sleeps), Script(_refusal(429), _refusal(429)))
    assert sleeps == [1.0, 2.0]


# ───── Headers: refusals no wait lifts ─────


@pytest.mark.parametrize(
    ("refusal", "error"),
    [
        (_refusal(429, code="insufficient_quota"), ProviderBillingError),
        (_refusal(400, type="insufficient_quota"), ProviderBillingError),
        (
            _refusal(
                429,
                {
                    "x-ratelimit-limit-tokens": "0",
                    "x-ratelimit-remaining-tokens": "0",
                    "x-ratelimit-reset-tokens": "60s",
                },
            ),
            ProviderQuotaDeniedError,
        ),
        (
            _refusal(
                429,
                {
                    "x-ratelimit-limit-tokens": "50",
                    "x-ratelimit-remaining-tokens": "50",
                    "x-ratelimit-reset-tokens": "10s",
                },
            ),
            ProviderRequestTooLargeError,
        ),
    ],
    ids=["billing_code", "billing_type", "no_access", "too_large"],
)
def test_a_refusal_no_wait_lifts_fails_at_once_without_provider_text(refusal, error) -> None:
    gate, sleeps = RecordingGate(), []
    script = Script(refusal)

    with pytest.raises(error) as raised:
        _run(_call(ON, gate, sleeps), script)

    assert script.sends == 1 and sleeps == []
    text = str(raised.value)
    assert "org/model-a" in text
    assert PROVIDER_TEXT not in text and "http" not in text and API_KEY not in text
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_a_call_the_gate_says_is_too_large_is_never_sent() -> None:
    script = Script()
    with pytest.raises(ProviderRequestTooLargeError):
        _run(_call(ON, RecordingGate("too_large"), []), script, estimate=500)
    assert script.sends == 0


@pytest.mark.parametrize(
    "error",
    [_refusal(500), _refusal(400), openai.APITimeoutError(httpx2.Request("POST", URL))],
    ids=["status_500", "status_400", "timeout"],
)
def test_anything_else_is_raised_unchanged_and_never_resent(error) -> None:
    gate, script = RecordingGate(), Script(error)

    with pytest.raises(type(error)) as raised:
        _run(_call(ON, gate, []), script)

    assert raised.value is error and script.sends == 1
    settle = gate.events[-1][0]
    assert settle == ("release" if isinstance(error, openai.APITimeoutError) else "observe")


# ───── Headers: deferrals, allowed hours, bounds ─────


def test_a_deferred_admission_waits_then_sends() -> None:
    gate, sleeps = RecordingGate("defer"), []
    _run(_call(ON, gate, sleeps), Script())
    assert sleeps == [20.0] and [event[0] for event in gate.events] == ["admit", "admit", "observe"]


def test_outside_the_allowed_hours_the_run_suspends_until_the_opening() -> None:
    night = AllowedHours(start=time(22, 0), end=time(4, 0))
    policy = QuotaPolicy(mode="headers", allowed_hours=night)
    gate, script = RecordingGate(), Script()

    with pytest.raises(RunSuspended) as raised:
        _run(_call(policy, gate, []), script)

    assert raised.value.reason is QuotaWaitReason.SCHEDULE_WINDOW
    assert raised.value.resume_at == datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
    assert script.sends == 0 and gate.events == []  # the shared budget is not consulted


def test_an_attempt_never_outlives_its_reservation_and_is_released() -> None:
    gate = RecordingGate()

    async def slow() -> AIMessage:
        await asyncio.sleep(1)
        return AIMessage(content="late")

    with pytest.raises(TimeoutError):
        _run(_call(ON, gate, [], timeout=0.01), Script(slow))
    assert gate.events[-1] == ("release", "r1")


def test_a_cancelled_attempt_releases_its_reservation() -> None:
    gate = RecordingGate()

    async def scenario() -> None:
        async def hang() -> AIMessage:
            await asyncio.sleep(10)
            return AIMessage(content="never")

        task = asyncio.create_task(_call(ON, gate, []).run(Script(hang), 10))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert gate.events[-1] == ("release", "r1")


def test_the_process_gate_is_used_when_none_is_given() -> None:
    call = QuotaAwareCall(ON, base_url=URL, api_key="", model="m", timeout_seconds=1.0, label="t")
    assert isinstance(asyncio.run(call.run(Script(), 1)), AIMessage)
    assert isinstance(NoOpQuotaGate(), QuotaGate)


def test_the_token_estimate_counts_text_images_and_the_completion_cap() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    messages = [
        HumanMessage(content="x" * 400),
        HumanMessage(content=[image, {"type": "text", "text": "abcd"}]),
    ]
    assert ChatTokenEstimate.of(messages, 50) == 100 + 1 + 1_000 + 50
    assert ChatTokenEstimate.of([HumanMessage(content="abc")], None) == 1


def _reset(value: str) -> dict[str, str]:
    return {
        "x-ratelimit-limit-requests": "50",
        "x-ratelimit-remaining-requests": "0",
        "x-ratelimit-reset-requests": value,
    }
