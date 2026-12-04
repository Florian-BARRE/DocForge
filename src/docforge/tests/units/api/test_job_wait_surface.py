# ====== Code Summary ======
# The WAITING state on the read surface, no live stack: the public ``wait`` object of a parked job
# (built from the row, only while it waits, never a URL, a key or an unknown code), the same object on
# the job poll model, the SSE status frame and the document detail, the ``status=waiting`` filter of
# the jobs list, the waiting count of GET /jobs/queue, the /metrics waiting gauge, and the arq queue
# depth that counts only the members due now (a parked job's deferred resume task is not backlog).

import importlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from arq.constants import default_queue_name

from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.routers.jobs.models import JobStatus as JobStatusModel
from backend.routers.jobs.models import JobWait
from backend.routers.jobs.stream import stream_job_events
from backend.utils.queue import QueueClient
from shared_libs.services.db.postgresql.apis.job_api import QueueCounts
from shared_libs.services.db.postgresql.tables import DocumentStatus, JobKind, JobStatus

_RESUME_AT = datetime(2026, 12, 4, 14, 30, tzinfo=UTC)
_SINCE = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
_FAKE_KEY = "sk-fake-0123456789abcdef"  # gitleaks:allow — a deliberate fake secret


def _waiting_job(**overrides) -> SimpleNamespace:
    """A WAITING ingest job row stand-in, parked on a daily token quota."""
    row = SimpleNamespace(
        id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        collection_id=uuid.uuid4(),
        status=JobStatus.WAITING,
        kind=JobKind.INGEST,
        cancel_requested=False,
        progress=55,
        current_stage="enrich",
        error=None,
        attempt=1,
        started_at=_SINCE,
        finished_at=None,
        updated_at=_SINCE,
        total_prompt_tokens=1200,
        total_completion_tokens=300,
        cost_usd=0,
        items_done=None,
        items_total=None,
        failed_node_id=None,
        failed_node_kind=None,
        failed_item_index=None,
        error_type=None,
        wait_reason="provider_quota",
        wait_resume_at=_RESUME_AT,
        wait_since=_SINCE,
        wait_count=2,
        wait_stage="enrich",
        wait_scope={"model": "openweight-medium", "dimension": "tokens", "window": "day"},
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def _full_access() -> AuthPrincipal:
    key = SimpleNamespace(permissions=None, revoked_at=None, user_id="user-1")
    return AuthPrincipal(user=SimpleNamespace(is_active=True), key=key, is_full_access=True)


# ── the wait object ──────────────────────────────────────────────────────────────────────────────


def test_a_waiting_job_serves_its_wait() -> None:
    wait = JobWait.from_row(_waiting_job())

    assert wait is not None
    assert wait.reason == "provider_quota"
    assert wait.resume_at == _RESUME_AT
    assert wait.since == _SINCE
    assert wait.count == 2
    assert wait.stage == "enrich"
    assert wait.scope == {"model": "openweight-medium", "dimension": "tokens", "window": "day"}


@pytest.mark.parametrize("status", [s for s in JobStatus if s is not JobStatus.WAITING])
def test_only_a_waiting_job_has_a_wait(status: JobStatus) -> None:
    # A resumed job keeps wait_since / wait_count on its row: they are not a current wait.
    assert JobWait.from_row(_waiting_job(status=status)) is None


def test_an_unknown_stored_reason_is_served_as_unknown_never_as_its_text() -> None:
    wait = JobWait.from_row(_waiting_job(wait_reason=f"429 from provider, key {_FAKE_KEY}"))

    assert wait is not None
    assert wait.reason == "unknown"
    assert _FAKE_KEY not in wait.model_dump_json()


def test_only_the_closed_scope_set_is_served() -> None:
    row = _waiting_job(
        wait_scope={
            "model": "mistralai/Ministral-3-8B",
            "dimension": "tokens",
            "window": "day",
            "api_key": _FAKE_KEY,
            "base_url": "10.0.3.7:8000/v1",
            "host": "internal-llm.corp.local:8443",
            "Token": "ghp_x",
        },
        wait_stage="enrich",
    )
    wait = JobWait.from_row(row)

    assert wait is not None
    assert wait.scope == {
        "model": "mistralai/Ministral-3-8B",
        "dimension": "tokens",
        "window": "day",
    }
    assert wait.stage == "enrich"


@pytest.mark.parametrize(
    "scope",
    [
        {"model": _FAKE_KEY},
        {"model": "10.0.3.7:8000/v1"},
        {"model": "internal-llm.corp.local:8443"},
        {"model": "https://user:pw@10.0.3.7:8000/v1"},
        {"model": "m (raw text)"},
        {"dimension": "10.0.3.7:8000/v1"},
        {"window": "week"},
        {"api_key": "m"},
        {"count": 3},
    ],
)
def test_a_scope_entry_outside_the_closed_set_is_dropped(scope) -> None:
    wait = JobWait.from_row(_waiting_job(wait_scope=scope))

    assert wait is not None
    assert wait.scope == {}
    served = wait.model_dump_json()
    for fragment in ("10.0.3.7", _FAKE_KEY, "corp.local", "://"):
        assert fragment not in served


@pytest.mark.parametrize(
    "stage", ["10.0.3.7:8000", "internal-llm.corp.local:8443", _FAKE_KEY.upper(), "Enrich at x", ""]
)
def test_a_stage_that_is_not_a_stage_id_is_dropped(stage) -> None:
    wait = JobWait.from_row(_waiting_job(wait_stage=stage))

    assert wait is not None and wait.stage is None


def test_model_names_with_an_org_or_a_tag_are_served() -> None:
    for model in ("openweight-medium", "google/gemma-4-31B-it", "llama3:8b", "gpt-4o-mini"):
        wait = JobWait.from_row(_waiting_job(wait_scope={"model": model}))
        assert wait is not None and wait.scope == {"model": model}


def test_a_malformed_scope_column_reads_as_empty() -> None:
    wait = JobWait.from_row(_waiting_job(wait_scope=["model", "x"], wait_count=None))

    assert wait is not None
    assert wait.scope == {}
    assert wait.count == 1  # a waiting job has waited at least once


# ── the job poll model and the SSE frame ─────────────────────────────────────────────────────────


def test_the_job_status_carries_the_wait_and_is_never_stalled() -> None:
    job = _waiting_job(updated_at=datetime.now(UTC) - timedelta(days=1))
    status = JobStatusModel.from_row(job)

    assert status.status == "waiting"
    assert status.stalled is False
    assert status.wait is not None and status.wait.resume_at == _RESUME_AT


def test_a_running_job_has_no_wait_in_its_status() -> None:
    assert JobStatusModel.from_row(_waiting_job(status=JobStatus.RUNNING)).wait is None


async def test_the_sse_status_frame_carries_the_wait() -> None:
    job = _waiting_job()
    done = _waiting_job(id=job.id, status=JobStatus.DONE)
    reads = iter([job, done])
    jobs = SimpleNamespace(
        get=AsyncMock(side_effect=lambda _id: next(reads)),
        list_events=AsyncMock(return_value=[]),
    )

    frames = [frame async for frame in stream_job_events(jobs, job.id, sleep=AsyncMock())]

    first = json.loads(frames[0].removeprefix("data: "))
    last = json.loads(frames[-1].removeprefix("data: "))
    assert first["status"] == "waiting"
    assert first["wait"]["reason"] == "provider_quota"
    assert first["wait"]["resume_at"].startswith("2026-12-04T14:30:00")
    assert last["status"] == "done" and last["wait"] is None


# ── the document detail ──────────────────────────────────────────────────────────────────────────


async def test_a_waiting_document_detail_serves_its_job_wait(monkeypatch) -> None:
    job = _waiting_job()
    jobs = SimpleNamespace(get_latest_for_document=AsyncMock(return_value=job))
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    routes = importlib.import_module("backend.routers.explorer.document_routes")

    document = SimpleNamespace(id=job.document_id, status=DocumentStatus.WAITING)
    wait = await routes._wait(document)

    assert wait is not None and wait.reason == "provider_quota"
    jobs.get_latest_for_document.assert_awaited_once_with(job.document_id)


@pytest.mark.parametrize("status", [s for s in DocumentStatus if s is not DocumentStatus.WAITING])
async def test_another_document_status_has_no_wait_and_reads_no_job(monkeypatch, status) -> None:
    jobs = SimpleNamespace(get_latest_for_document=AsyncMock())
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    routes = importlib.import_module("backend.routers.explorer.document_routes")

    assert await routes._wait(SimpleNamespace(id=uuid.uuid4(), status=status)) is None
    jobs.get_latest_for_document.assert_not_awaited()


async def test_a_waiting_document_whose_job_moved_on_has_no_wait(monkeypatch) -> None:
    job = _waiting_job(status=JobStatus.RUNNING)
    jobs = SimpleNamespace(get_latest_for_document=AsyncMock(return_value=job))
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    routes = importlib.import_module("backend.routers.explorer.document_routes")

    document = SimpleNamespace(id=job.document_id, status=DocumentStatus.WAITING)
    assert await routes._wait(document) is None


# ── the jobs list filter and the queue counts ────────────────────────────────────────────────────


def test_the_jobs_list_status_filter_admits_waiting(fastapi_app) -> None:
    parameters = fastapi_app.openapi()["paths"]["/api/v1/jobs"]["get"]["parameters"]
    status = next(p for p in parameters if p["name"] == "status")

    allowed = status["schema"]["anyOf"][0]["items"]["enum"]
    assert set(allowed) == {s.value for s in JobStatus}


async def test_the_jobs_list_passes_the_waiting_status_to_the_data_layer(
    fastapi_app, monkeypatch
) -> None:
    jobs = SimpleNamespace(
        list_jobs_with_names=AsyncMock(return_value=[]), count_jobs=AsyncMock(return_value=0)
    )
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    routes = importlib.import_module("backend.routers.jobs.router")

    await routes.list_jobs(
        collection_id=None,
        status=["waiting"],
        stage=None,
        error_type=None,
        search=None,
        created_after=None,
        created_before=None,
        sort="created",
        order="newest",
        limit=50,
        offset=0,
        principal=_full_access(),
    )

    assert jobs.list_jobs_with_names.await_args.kwargs["statuses"] == [JobStatus.WAITING]


async def test_the_queue_route_serves_the_waiting_count(fastapi_app, monkeypatch) -> None:
    jobs = SimpleNamespace(queue_depth=AsyncMock(return_value=QueueCounts(3, 1, 4)))
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    routes = importlib.import_module("backend.routers.jobs.monitoring_routes")

    depth = await routes.queue_depth(collection_id=None, principal=_full_access())

    assert (depth.pending, depth.running, depth.waiting) == (3, 1, 4)


async def test_the_arq_depth_counts_only_the_members_due_now(monkeypatch) -> None:
    pool = SimpleNamespace(zcount=AsyncMock(return_value=5), zcard=AsyncMock(return_value=9))
    client = QueueClient("redis://localhost:6379/0", job_expires_seconds=60)
    monkeypatch.setattr(client, "_QueueClient__get_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr("backend.utils.queue.timestamp_ms", lambda: 1_000)

    assert await client.queue_depth() == 5
    pool.zcount.assert_awaited_once_with(default_queue_name, "-inf", 1_000)
    pool.zcard.assert_not_awaited()


async def test_the_arq_depth_leaves_out_a_deferred_task(monkeypatch) -> None:
    """With arq's own enqueue: one job due now and one deferred an hour give a depth of 1."""
    import fakeredis  # noqa: PLC0415
    from arq.connections import ArqRedis  # noqa: PLC0415

    fake = fakeredis.FakeAsyncRedis()
    pool = ArqRedis(connection_pool=fake.connection_pool)
    await pool.enqueue_job("ingest_document", "due")
    await pool.enqueue_job("ingest_document", "parked", _defer_by=3600)
    client = QueueClient("redis://localhost:6379/0", job_expires_seconds=60)
    monkeypatch.setattr(client, "_QueueClient__get_pool", AsyncMock(return_value=pool))

    assert await pool.zcard(default_queue_name) == 2
    assert await client.queue_depth() == 1
