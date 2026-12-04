# ====== Code Summary ======
# ProviderRefusalSignal reads a refused OpenAI-compatible call as a wait: a quota 429 is
# provider_quota until the reset its headers name (one minute when none), a 503 with Retry-After is
# provider_busy for that delay; a billing refusal, a 5xx, an auth error or a transport error is no
# wait at all. The provider's message never reaches the signal.

# ====== Standard Library Imports ======
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
import httpx
import openai
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.pipelines.nodes.openai_compat import (
    DEFAULT_QUOTA_WAIT_SECONDS,
    ProviderRefusalSignal,
)

_NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
_MESSAGE = "quota exceeded for sk-secret-123 at https://internal.example/v1"


def _error(status: int, headers: dict | None = None, body: dict | None = None):
    request = httpx.Request("POST", "https://provider.test/v1/embeddings")
    response = httpx.Response(status, request=request, headers=headers or {})
    cls = {
        429: openai.RateLimitError,
        401: openai.AuthenticationError,
        503: openai.InternalServerError,
        500: openai.InternalServerError,
    }[status]
    return cls(_MESSAGE, response=response, body=body)


def test_a_quota_refusal_waits_until_the_named_reset() -> None:
    headers = {
        "x-ratelimit-limit-tokens": "128000",
        "x-ratelimit-remaining-tokens": "0",
        "x-ratelimit-reset-tokens": "49s",
    }
    signal = ProviderRefusalSignal.of(_error(429, headers), "openweight-medium", _NOW)
    assert signal is not None
    assert signal.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert signal.resume_at == _NOW + timedelta(seconds=49)
    assert signal.scope["model"] == "openweight-medium"
    assert "sk-secret" not in str(signal) and "internal.example" not in str(signal)


def test_a_quota_refusal_without_headers_waits_one_minute() -> None:
    signal = ProviderRefusalSignal.of(_error(429), "m", _NOW)
    assert signal is not None
    assert signal.resume_at == _NOW + timedelta(seconds=DEFAULT_QUOTA_WAIT_SECONDS)


def test_a_busy_provider_waits_its_retry_after() -> None:
    signal = ProviderRefusalSignal.of(_error(503, {"Retry-After": "30"}), "m", _NOW)
    assert signal is not None
    assert signal.reason is QuotaWaitReason.PROVIDER_BUSY
    assert signal.resume_at == _NOW + timedelta(seconds=30)


@pytest.mark.parametrize(
    "error",
    [
        _error(429, body={"code": "insufficient_quota"}),  # the SDK hands the inner error object
        _error(401),
        _error(500),
        _error(503),  # no Retry-After: a plain 5xx, not a named delay
        TimeoutError("read timeout"),
        httpx.ConnectError("refused"),
    ],
    ids=["billing", "auth", "5xx", "503-no-hint", "timeout", "transport"],
)
def test_anything_else_is_not_a_wait(error: BaseException) -> None:
    assert ProviderRefusalSignal.of(error, "m", _NOW) is None


def test_a_url_like_model_stays_out_of_the_scope() -> None:
    signal = ProviderRefusalSignal.of(_error(429), "https://host/v1", _NOW)
    assert signal is not None and "model" not in signal.scope
