# ====== Code Summary ======
# The job's item-failure warning on the jobs API (GET /jobs/{id}, GET /jobs): the stored per-stage
# counts by exception class (``job.item_failures``) are served per stage by PUBLIC category — the same
# classifier as a job failure (output_truncated, timeout, provider_busy, invalid_output…) — and the
# class names themselves only to a read_technical caller. Nothing stored (an older job) or an
# unreadable value serves null, never a 500.

# ====== Standard Library Imports ======
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.routers.jobs.job_routes import get_job
from backend.routers.jobs.models_item_failures import JobItemFailures
from backend.routers.jobs.router import list_jobs
from shared_libs.services.db.postgresql.tables import JobKind, JobStatus

COLL = "33333333-3333-3333-3333-333333333333"

# The reindex that motivated it: 65 of 104 chunk-metadata calls absorbed by the skip branch.
_STORED = {
    "meta_chunk_loop": {
        "items": 104,
        "failed": 65,
        "by_error_type": {
            "OpenAITimeoutError": 30,
            "LengthFinishReasonError": 20,
            "InternalServerError": 15,
        },
    }
}


def _principal(capabilities: list[str] | None) -> AuthPrincipal:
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


def _done_job(item_failures) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        collection_id=uuid.UUID(COLL),
        status=JobStatus.DONE,
        kind=JobKind.INGEST,
        cancel_requested=False,
        progress=100,
        current_stage=None,
        error=None,
        attempt=1,
        started_at=None,
        finished_at=None,
        updated_at=datetime(2026, 12, 8, tzinfo=UTC),
        total_prompt_tokens=0,
        total_completion_tokens=0,
        cost_usd=0,
        items_done=None,
        items_total=None,
        failed_node_id=None,
        failed_node_kind=None,
        failed_item_index=None,
        error_type=None,
        item_failures=item_failures,
    )


async def _reads(monkeypatch, job, principal):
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
    return single.item_failures, page.jobs[0].item_failures


async def test_a_reader_gets_the_counts_by_public_category(fastapi_app, monkeypatch) -> None:
    single, listed = await _reads(monkeypatch, _done_job(_STORED), _principal(["read_text"]))

    for served in (single, listed):
        assert (served.items, served.failed) == (104, 65)
        stage = served.stages[0]
        assert stage.stage == "meta_chunk_loop"
        assert stage.by_category == {"timeout": 30, "output_truncated": 20, "provider_busy": 15}
        assert stage.by_error_type is None


async def test_a_technical_reader_also_gets_the_class_names(fastapi_app, monkeypatch) -> None:
    single, _ = await _reads(monkeypatch, _done_job(_STORED), _principal(None))

    assert single.stages[0].by_error_type == _STORED["meta_chunk_loop"]["by_error_type"]


@pytest.mark.parametrize("stored", [None, {}, "oops", {"s": {"items": "x"}}])
async def test_nothing_or_an_unreadable_value_serves_null(fastapi_app, monkeypatch, stored) -> None:
    single, listed = await _reads(monkeypatch, _done_job(stored), _principal(["read_text"]))

    assert single is None and listed is None


def test_an_unknown_class_name_is_served_as_internal() -> None:
    served = JobItemFailures.from_column(
        {"s": {"items": 2, "failed": 1, "by_error_type": {"SomethingNew": 1}}}
    )

    assert served.stages[0].by_category == {"internal": 1}
