# ====== Code Summary ======
# The public failure categories served instead of raw error texts. A failure text recorded from a
# provider (an exception message carrying a fake secret, an internal URL, a host:port and a file path)
# never reaches a caller without read_technical: the job list, the job detail and a document's failure
# reason serve the category of the stored class name with the job reference (old rows included, since
# the rule applies at read time); the search route's 424 / 503 / 504 / 422 serve a fixed sentence and
# the request's correlation id. A read_technical caller keeps the raw diagnostic text.

import importlib
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.libs.error_redaction import (
    FailureCategory,
    FailureCategoryClassifier,
    JobErrorDisclosure,
)
from backend.libs.search import (
    QueryEmbedderProbe,
    SearchRunError,
    SearchRunTimeout,
    SearchUnavailableError,
)
from backend.routers.jobs.job_routes import get_job
from backend.routers.jobs.router import list_jobs
from shared_libs.observability import ConfigDumpHelpers
from shared_libs.pipelines.nodes.openai_compat import (
    ProviderBillingError,
    ProviderQuotaDeniedError,
    ProviderRequestTooLargeError,
)
from shared_libs.pipelines.reachability import ProbeStatus
from shared_libs.services.db.postgresql.tables import DocumentStatus, JobKind, JobStatus

COLL = "33333333-3333-3333-3333-333333333333"
_FAKE_SECRET = "sk-live-0123456789abcdef"  # gitleaks:allow — a deliberate fake secret
_RAW_ERROR = (
    f"ConnectError: Client error '502 Bad Gateway' for url "
    f"'http://bge_server:8000/embed?api_key={_FAKE_SECRET}' "
    "(HTTPConnectionPool(host='paddle_server', port=8080)) peer 10.0.3.7:9000/v1 "
    "while reading /srv/docforge/uploads/contract.pdf"
)
# Every fragment of _RAW_ERROR that must never reach a caller without read_technical.
_LEAKS = (
    _FAKE_SECRET,
    "bge_server",
    "8000",
    "/embed",
    "paddle_server",
    "10.0.3.7",
    "/srv/docforge",
    "502 Bad Gateway",
)
_BEARER = {"Authorization": "Bearer df_test"}


# ── helpers ──────────────────────────────────────────────────────────────────────────────────────


def _principal(capabilities: list[str] | None) -> AuthPrincipal:
    """A scoped principal (None = full access)."""
    key = SimpleNamespace(
        id=uuid.uuid4(),
        name="k",
        prefix="df_k",
        permissions=None
        if capabilities is None
        else {"capabilities": capabilities, "collections": ["*"]},
        revoked_at=None,
        user_id="u",
    )
    return AuthPrincipal(
        user=SimpleNamespace(is_active=True), key=key, is_full_access=capabilities is None
    )


def _key_resolves(monkeypatch, capabilities: list[str]) -> None:
    """Turn auth ON and make every bearer resolve to a wildcard key holding ``capabilities``."""
    monkeypatch.setattr(CONTEXT.auth_settings, "enabled", True)
    key = SimpleNamespace(
        id=uuid.uuid4(),
        name="k",
        prefix="df_k",
        permissions={"capabilities": capabilities, "collections": ["*"]},
        revoked_at=None,
        user_id=uuid.uuid4(),
        expires_at=None,
        last_used_at=None,
    )
    auth = CONTEXT.database.auth
    monkeypatch.setattr(
        auth, "get_key_with_user", AsyncMock(return_value=(key, SimpleNamespace(is_active=True)))
    )
    monkeypatch.setattr(auth, "touch_key_last_used", AsyncMock())
    monkeypatch.setattr(CONTEXT.authenticator.key_cache, "get", lambda _hash: (False, None))


def _failed_job(error_type: str | None = "ConnectError"):
    return SimpleNamespace(
        id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        collection_id=uuid.UUID(COLL),
        status=JobStatus.FAILED,
        kind=JobKind.INGEST,
        cancel_requested=False,
        progress=40,
        current_stage="embed",
        error=_RAW_ERROR,
        attempt=1,
        started_at=None,
        finished_at=None,
        updated_at=datetime(2026, 10, 1, tzinfo=UTC),
        total_prompt_tokens=0,
        total_completion_tokens=0,
        cost_usd=0,
        items_done=None,
        items_total=None,
        failed_node_id="embed",
        failed_node_kind="bge_server",
        failed_item_index=None,
        error_type=error_type,
    )


def _assert_no_leak(text: str) -> None:
    for leak in _LEAKS:
        assert leak not in text, (leak, text)


# ── categories ───────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("error_type", "category"),
    [
        ("ConnectError", FailureCategory.PROVIDER_UNREACHABLE),
        ("EndpointNotReadyError", FailureCategory.PROVIDER_UNREACHABLE),
        ("EndpointAuthError", FailureCategory.PROVIDER_AUTH_FAILED),
        ("RateLimitError", FailureCategory.PROVIDER_BUSY),
        ("ReadTimeout", FailureCategory.TIMEOUT),
        ("job_timeout_exceeded", FailureCategory.TIMEOUT),
        ("CancelledError", FailureCategory.CANCELLED),
        ("BlobNormalizationError", FailureCategory.INVALID_CONFIGURATION),
        ("ParseSubprocessError", FailureCategory.DOCUMENT_UNPROCESSABLE),
        ("worker_killed", FailureCategory.WORKER_INTERRUPTED),
        ("lost_from_queue", FailureCategory.WORKER_INTERRUPTED),
        ("SomethingNobodyKnows", FailureCategory.INTERNAL),
        (None, FailureCategory.INTERNAL),
        # The quota-aware calls' final refusals, by their real class names.
        (ProviderBillingError.__name__, FailureCategory.PROVIDER_BILLING),
        (ProviderRequestTooLargeError.__name__, FailureCategory.PROVIDER_REQUEST_TOO_LARGE),
        (ProviderQuotaDeniedError.__name__, FailureCategory.PROVIDER_AUTH_FAILED),
    ],
)
def test_classifier_maps_the_stored_class_name(error_type, category) -> None:
    assert FailureCategoryClassifier.from_error_type(error_type) is category


def test_every_category_has_its_own_fixed_sentence() -> None:
    labels = [category.label for category in FailureCategory]
    assert len(set(labels)) == len(labels)
    assert all(label.endswith(".") for label in labels)


# ── jobs: list, detail, document failure reason ──────────────────────────────────────────────────


async def _job_reads(monkeypatch, job, principal):
    """Serve ``job`` through GET /jobs/{id}, GET /jobs and a document's failure reason."""
    entry = SimpleNamespace(
        job=job,
        document_filename="f.pdf",
        document_title=None,
        collection_name="c",
        document_display_title=None,
    )
    jobs = SimpleNamespace(
        get_with_names=AsyncMock(return_value=entry),
        list_jobs_with_names=AsyncMock(return_value=[entry]),
        count_jobs=AsyncMock(return_value=1),
        get_latest_for_document=AsyncMock(return_value=job),
    )
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    single = await get_job(job_id=job.id, principal=principal)
    page = await list_jobs(
        collection_id=uuid.UUID(COLL),
        status=None,
        stage=None,
        error_type=None,
        search=None,
        created_after=None,
        created_before=None,
        sort="created",
        order="newest",
        limit=10,
        offset=0,
        principal=principal,
    )
    explorer = importlib.import_module("backend.routers.explorer.document_routes")
    document = SimpleNamespace(id=job.document_id, status=DocumentStatus.FAILED)
    reason = await explorer._failure_reason(document, principal)
    return [single.error, page.jobs[0].error, reason], single


@pytest.mark.parametrize("capabilities", [["read_text"], ["read_text", "write", "search"]])
async def test_job_reads_serve_the_category_without_read_technical(
    fastapi_app, monkeypatch, capabilities
) -> None:
    job = _failed_job()
    served, single = await _job_reads(monkeypatch, job, _principal(capabilities))

    expected = JobErrorDisclosure.public_error("ConnectError", str(job.id))
    for text in served:
        _assert_no_leak(text)
        assert text == expected
        assert "[provider_unreachable]" in text and str(job.id) in text
    # The structured fields stay served to every reader.
    assert single.error_type == "ConnectError"
    assert single.failed_node_id == "embed" and single.current_stage == "embed"


@pytest.mark.parametrize("capabilities", [["read_technical"], None])
async def test_job_reads_keep_the_raw_text_for_read_technical(
    fastapi_app, monkeypatch, capabilities
) -> None:
    served, _ = await _job_reads(monkeypatch, _failed_job(), _principal(capabilities))

    # The diagnostic text stays, minus its credential.
    assert served == [ConfigDumpHelpers.redact_text(_RAW_ERROR)] * 3
    for text in served:
        assert _FAKE_SECRET not in text and "api_key=***" in text and "bge_server" in text


async def test_an_old_row_without_error_type_is_served_as_internal(
    fastapi_app, monkeypatch
) -> None:
    served, _ = await _job_reads(
        monkeypatch, _failed_job(error_type=None), _principal(["read_text"])
    )

    for text in served:
        _assert_no_leak(text)
        assert text.startswith(FailureCategory.INTERNAL.label)


# ── search ───────────────────────────────────────────────────────────────────────────────────────


def _wire_search_failure(monkeypatch, exc: Exception, probe: ProbeStatus | None) -> None:
    """A collection with an embedder whose search run raises ``exc`` (probe = embedder outcome)."""
    pipeline = {
        "node_type": "group",
        "id": "root",
        "nodes": [
            {
                "node_type": "action",
                "id": "embed",
                "family": "embed",
                "kind": "bge_server",
                "config": {"model": "BAAI/bge-m3", "base_url": "http://bge:8008"},
            }
        ],
        "transitions": [],
        "bindings": {},
    }
    collection = SimpleNamespace(pipeline=pipeline, search={}, title_field=None)
    monkeypatch.setattr(CONTEXT.database.collections, "get", AsyncMock(return_value=collection))
    monkeypatch.setattr(CONTEXT.database.collections, "get_schema", AsyncMock(return_value=[]))
    monkeypatch.setattr(CONTEXT.search_service, "search", AsyncMock(side_effect=exc))
    if probe is not None:
        monkeypatch.setattr(QueryEmbedderProbe, "classify", AsyncMock(return_value=probe))


_SEARCH_FAILURES = [
    (SearchUnavailableError(_RAW_ERROR), ProbeStatus.UNREACHABLE, 424, "embedder_unreachable"),
    (SearchUnavailableError(_RAW_ERROR), ProbeStatus.AUTH_FAILED, 424, "embedder_auth_failed"),
    (SearchUnavailableError(_RAW_ERROR), ProbeStatus.OK, 503, "embedder_overloaded"),
    (SearchRunTimeout(_RAW_ERROR), None, 504, "search_timeout"),
    (SearchRunError(_RAW_ERROR), None, 422, None),
]


@pytest.mark.parametrize(("exc", "probe", "status", "code"), _SEARCH_FAILURES)
def test_search_failure_serves_a_fixed_sentence_to_a_search_key(
    client, monkeypatch, exc, probe, status, code
) -> None:
    _key_resolves(monkeypatch, ["search"])
    _wire_search_failure(monkeypatch, exc, probe)

    response = client.post(
        f"/api/v1/collections/{COLL}/search",
        json={"query": "q"},
        headers={**_BEARER, "X-Request-ID": "req-leak-probe-1"},
    )

    assert response.status_code == status, response.text
    _assert_no_leak(response.text)
    detail = response.json()["detail"]
    text = detail if code is None else detail["detail"]
    if code is not None:
        assert detail["code"] == code
    assert text.endswith("(reference: req-leak-probe-1)"), text


@pytest.mark.parametrize(("exc", "probe", "status", "code"), _SEARCH_FAILURES)
def test_search_failure_keeps_the_raw_text_for_read_technical(
    client, monkeypatch, exc, probe, status, code
) -> None:
    _key_resolves(monkeypatch, ["search", "read_technical"])
    _wire_search_failure(monkeypatch, exc, probe)

    response = client.post(
        f"/api/v1/collections/{COLL}/search", json={"query": "q"}, headers=_BEARER
    )

    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    text = detail if code is None else detail["detail"]
    assert text.endswith(f"({ConfigDumpHelpers.redact_text(_RAW_ERROR)})"), text
    assert _FAKE_SECRET not in response.text
