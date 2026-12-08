# ====== Code Summary ======
# JobStatus.from_row — the ``stalled`` derivation + the ``updated_at`` passthrough.
#
# Only a RUNNING job can stall (its ``updated_at`` freezes when progress stops); a RUNNING row idle
# past STALLED_AFTER_SECONDS is an EARLY wedge warning the UI shows before the worker reaper hard-fails
# it. done/failed/pending are never stalled, however old their ``updated_at`` is.
#
# The trace model module (models_trace.py) is loaded by FILE PATH (it depends only on pydantic + the
# shared_libs ORM enum); the status model module imports its sibling models (models_wait.py,
# models_item_failures.py), so it is imported as a package module.

import importlib
import importlib.util
import pathlib
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from shared_libs.services.db.postgresql.tables import JobKind
from shared_libs.services.db.postgresql.tables import JobStatus as JobStatusEnum

_MODELS_DIR = pathlib.Path(__file__).resolve().parents[2] / "app" / "backend" / "routers" / "jobs"


def _load_by_path(module_name: str, filename: str):
    """Load one router model module by file path (pydantic + the ORM enum only)."""
    spec = importlib.util.spec_from_file_location(module_name, _MODELS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def jobs_models():
    """The job status model module (imported as a package module: it imports its sibling models)."""
    return importlib.import_module("backend.routers.jobs.models")


@pytest.fixture(scope="module")
def trace_models():
    """The loaded job trace model module (JobEvent)."""
    return _load_by_path("_jobs_trace_models_under_test", "models_trace.py")


@pytest.fixture(scope="module")
def job_model(jobs_models):
    """(JobStatus, STALLED_AFTER_SECONDS) loaded straight from the router model file."""
    return jobs_models.JobStatus, jobs_models.STALLED_AFTER_SECONDS


def _row(status: JobStatusEnum, *, idle_seconds: float) -> SimpleNamespace:
    updated_at = datetime.now(UTC) - timedelta(seconds=idle_seconds)
    return SimpleNamespace(
        id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        collection_id=uuid.uuid4(),
        status=status,
        kind=JobKind.INGEST,
        progress=42,
        current_stage="parse",
        error=None,
        attempt=1,
        started_at=updated_at,
        finished_at=None,
        updated_at=updated_at,
        total_prompt_tokens=1200,
        total_completion_tokens=340,
        cost_usd=Decimal("0.123456"),
        items_done=3,
        items_total=8,
        failed_node_id=None,
        failed_node_kind=None,
        failed_item_index=None,
        error_type=None,
    )


def test_old_running_job_is_stalled_and_maps_updated_at(job_model) -> None:
    JobStatus, stalled_after = job_model
    row = _row(JobStatusEnum.RUNNING, idle_seconds=stalled_after + 60)

    model = JobStatus.from_row(row)

    assert model.stalled is True
    assert model.updated_at == row.updated_at


def test_recent_running_job_is_not_stalled(job_model) -> None:
    JobStatus, stalled_after = job_model
    row = _row(JobStatusEnum.RUNNING, idle_seconds=stalled_after - 60)

    assert JobStatus.from_row(row).stalled is False


def test_done_job_is_never_stalled_even_when_old(job_model) -> None:
    JobStatus, stalled_after = job_model
    row = _row(JobStatusEnum.DONE, idle_seconds=stalled_after + 3600)

    assert JobStatus.from_row(row).stalled is False


def test_failed_job_is_never_stalled_even_when_old(job_model) -> None:
    JobStatus, stalled_after = job_model
    row = _row(JobStatusEnum.FAILED, idle_seconds=stalled_after + 3600)

    assert JobStatus.from_row(row).stalled is False


def test_pending_job_is_never_stalled(job_model) -> None:
    JobStatus, stalled_after = job_model
    row = _row(JobStatusEnum.PENDING, idle_seconds=stalled_after + 3600)

    assert JobStatus.from_row(row).stalled is False


def test_job_status_maps_the_token_cost_meter(job_model) -> None:
    """The per-document meter columns are surfaced (cost cast Decimal → float for JSON)."""
    JobStatus, _ = job_model
    model = JobStatus.from_row(_row(JobStatusEnum.RUNNING, idle_seconds=1))

    assert model.total_prompt_tokens == 1200
    assert model.total_completion_tokens == 340
    assert model.cost_usd == pytest.approx(0.123456)


def test_job_status_maps_fan_out_counter(job_model) -> None:
    """items_done/items_total pass through untouched for the currently-running fan-out stage."""
    JobStatus, _ = job_model
    model = JobStatus.from_row(_row(JobStatusEnum.RUNNING, idle_seconds=1))

    assert model.items_done == 3
    assert model.items_total == 8


def test_job_status_maps_failure_breadcrumb(job_model) -> None:
    """The structured failure breadcrumb (node id/kind, item index, error type) passes through."""
    JobStatus, _ = job_model
    row = _row(JobStatusEnum.FAILED, idle_seconds=1)
    row.failed_node_id = "vlm_describe"
    row.failed_node_kind = "vlm"
    row.failed_item_index = 12
    row.error_type = "TimeoutError"

    model = JobStatus.from_row(row)

    assert model.failed_node_id == "vlm_describe"
    assert model.failed_node_kind == "vlm"
    assert model.failed_item_index == 12
    assert model.error_type == "TimeoutError"


def test_job_event_maps_tokens_and_cost(trace_models) -> None:
    """JobEvent.from_row lifts the per-stage token/cost columns; a NULL cost stays None."""
    JobEvent = trace_models.JobEvent
    event_id = uuid.uuid4()
    row = SimpleNamespace(
        id=event_id,
        stage="metagen",
        status="success",
        node_kind="llm",
        started_at=None,
        finished_at=None,
        detail="120 ms",
        prompt_tokens=800,
        completion_tokens=210,
        cost_usd=Decimal("0.045000"),
        score=0.82,
        node_path="metagen",
        depth=0,
        parent_path=None,
        item_index=None,
        input_summary={"type": "DocumentIR", "hash": "abc"},
        output_summary={"type": "Chunks", "item_count": 12},
        has_full_input=True,
        has_full_output=False,
    )

    event = JobEvent.from_row(row)
    assert (event.prompt_tokens, event.completion_tokens) == (800, 210)
    assert event.cost_usd == pytest.approx(0.045)
    assert event.node_kind == "llm"
    assert event.score == pytest.approx(0.82)
    assert (event.node_path, event.depth) == ("metagen", 0)
    # The stable row id is exposed as event_id (the handle the payload-fetch route addresses), and the
    # shape summaries + has_full flags surface for the UI's "load payload" affordance.
    assert event.event_id == str(event_id)
    assert event.input_summary == {"type": "DocumentIR", "hash": "abc"}
    assert event.output_summary == {"type": "Chunks", "item_count": 12}
    assert event.has_full_input is True
    assert event.has_full_output is False


def test_job_event_null_meter_stays_none(trace_models) -> None:
    """A stage that made no paid call surfaces None tokens + None cost (not a fabricated 0)."""
    JobEvent = trace_models.JobEvent
    row = SimpleNamespace(
        id=uuid.uuid4(),
        stage="chunk",
        status="success",
        node_kind=None,
        started_at=None,
        finished_at=None,
        detail="12 ms",
        prompt_tokens=None,
        completion_tokens=None,
        cost_usd=None,
        score=None,
        node_path="chunk",
        depth=0,
        parent_path=None,
        item_index=None,
        input_summary=None,
        output_summary=None,
        has_full_input=None,
        has_full_output=None,
    )

    event = JobEvent.from_row(row)
    assert event.prompt_tokens is None
    assert event.completion_tokens is None
    assert event.cost_usd is None
    assert event.node_kind is None
    assert event.score is None
    # A legacy / trace-off row carries no summaries or full-payload flags (None passes through).
    assert event.input_summary is None
    assert event.output_summary is None
    assert event.has_full_input is None
    assert event.has_full_output is None


@pytest.mark.parametrize("kind", [JobKind.INGEST, JobKind.METADATA_SYNC])
def test_job_status_maps_the_job_kind_to_its_string_value(job_model, kind) -> None:
    job_status, _ = job_model
    row = _row(JobStatusEnum.RUNNING, idle_seconds=1)
    row.kind = kind

    assert job_status.from_row(row).kind == kind.value
