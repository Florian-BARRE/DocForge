# ====== Code Summary ======
# The wait of a dry-run preview a provider refused until a known instant: a polled worker report
# carries it as ``PreviewResponse.wait`` (reason, resume_at, stage, scope), and an inline preview
# refused for its quota raises the same ``ProviderQuotaExhaustedError`` as a search. A report from a
# server without the field still parses (``wait`` is None).

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import httpx

# ====== Internal Project Imports ======
from docforge_sdk import PreviewJobResult, PreviewWait, ProviderQuotaExhaustedError
from docforge_sdk._exceptions import exception_from_response

_REPORT = {
    "ok": False,
    "source_filename": "demo.pdf",
    "ir": None,
    "chunk_count": 0,
    "chunks": [],
    "chunks_truncated": False,
    "vector_set_count": 0,
    "cost": {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": None, "priced_call_count": 0},
    "trace": [],
    "warnings": [],
    "error": "The provider quota of a pipeline node is used up until 2026-12-04T18:03:00+00:00.",
}


def test_a_polled_report_carries_its_wait() -> None:
    payload = {
        **_REPORT,
        "wait": {
            "reason": "provider_quota",
            "resume_at": "2026-12-04T18:03:00Z",
            "stage": "enrich",
            "scope": {"model": "albert-large", "window": "day"},
        },
    }
    poll = PreviewJobResult.model_validate(
        {"preview_id": "p-1", "status": "done", "result": payload}
    )
    assert poll.result is not None
    wait = poll.result.wait
    assert isinstance(wait, PreviewWait)
    assert wait.reason == "provider_quota"
    assert wait.resume_at == datetime(2026, 12, 4, 18, 3, tzinfo=UTC)
    assert wait.scope == {"model": "albert-large", "window": "day"}


def test_a_report_without_wait_still_parses() -> None:
    poll = PreviewJobResult.model_validate(
        {"preview_id": "p-1", "status": "done", "result": _REPORT}
    )
    assert poll.result is not None and poll.result.wait is None


def test_an_inline_preview_quota_refusal_is_the_quota_error() -> None:
    response = httpx.Response(
        503,
        headers={"Retry-After": "120"},
        json={
            "detail": {
                "code": "provider_quota_exhausted",
                "detail": "The provider quota of a pipeline node is used up until ...",
                "resume_at": "2026-12-04T18:03:00+00:00",
                "scope": {"model": "albert-large"},
            }
        },
        request=httpx.Request("POST", "http://x/api/v1/collections/c/pipeline/preview"),
    )
    error = exception_from_response(response)
    assert isinstance(error, ProviderQuotaExhaustedError)
    assert error.retry_after_seconds == 120
