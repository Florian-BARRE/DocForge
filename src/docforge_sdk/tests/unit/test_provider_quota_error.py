# ====== Code Summary ======
# A 503 ``provider_quota_exhausted`` search answer becomes ProviderQuotaExhaustedError, carrying
# when to retry (Retry-After, resume_at) and the quota's scope; a malformed body or header degrades to
# None instead of raising. Any other 503 stays a plain APIStatusError.

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import httpx

# ====== Internal Project Imports ======
from docforge_sdk import APIStatusError, ProviderQuotaExhaustedError
from docforge_sdk._exceptions import exception_from_response

_DETAIL = {
    "code": "provider_quota_exhausted",
    "detail": "The provider quota of the collection's query embedder is used up.",
    "resume_at": "2026-12-04T17:12:30+00:00",
    "scope": {"model": "openweight-embeddings", "window": "day"},
}


def _response(detail: object, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(503, json={"detail": detail}, headers=headers or {})


def test_quota_exhausted_carries_when_to_retry() -> None:
    error = exception_from_response(_response(_DETAIL, {"Retry-After": "3600"}))
    assert isinstance(error, ProviderQuotaExhaustedError)
    assert isinstance(error, APIStatusError) and error.status_code == 503
    assert error.retry_after_seconds == 3600
    assert error.resume_at == datetime(2026, 12, 4, 17, 12, 30, tzinfo=UTC)
    assert error.scope == {"model": "openweight-embeddings", "window": "day"}


def test_malformed_hints_degrade_to_none() -> None:
    detail = {**_DETAIL, "resume_at": "soon", "scope": ["x"]}
    error = exception_from_response(_response(detail, {"Retry-After": "Wed, 21 Oct"}))
    assert isinstance(error, ProviderQuotaExhaustedError)
    assert error.retry_after_seconds is None
    assert error.resume_at is None
    assert error.scope == {}


def test_another_503_stays_a_plain_status_error() -> None:
    error = exception_from_response(_response({"code": "embedder_overloaded", "detail": "busy"}))
    assert type(error) is APIStatusError
