# ====== Code Summary ======
# The worker preview job on a run its provider refused until a known instant: the engine lets
# RunSuspended out, and a preview never parks. The job must still RETURN a report (a poll resolves to
# 'done', never 'failed' with the signal's internal text): ok=false, a fixed sentence naming the
# resume instant, and the structured wait (reason, resume_at, stage, scope). Nothing is written.

# ====== Standard Library Imports ======
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import RunSuspended
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.pipelines.preview import PreviewResponse


def _context() -> SimpleNamespace:
    """A CONTEXT with one known collection, the preview bounds, and observable writes."""
    database = MagicMock()
    database.collections.get = AsyncMock(
        return_value=SimpleNamespace(
            id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
            name="demo",
            supported_formats=["pdf"],
            max_file_size_bytes=10 * 1024 * 1024,
            pipeline=None,
            estimate_overrides=None,
            job_timeout_seconds=None,
        )
    )
    database.collections.get_schema = AsyncMock(return_value=[])
    database.ingestion.save = AsyncMock()
    database.jobs.mark_failed = AsyncMock()
    settings = SimpleNamespace(
        preview=SimpleNamespace(
            run_timeout_seconds=300.0,
            max_chunks=20,
            chunk_text_max_chars=2000,
            max_bytes=10 * 1024 * 1024,
        ),
        # The ingestion settings a preview shares (its preflight policy and timeout ceiling).
        ingest=SimpleNamespace(
            preflight_enabled=False, egress_policy=None, job_timeout_max_seconds=7200.0
        ),
    )
    return SimpleNamespace(
        database=database, jobs_settings=settings, job_timeout_seconds=1800.0, logger=MagicMock()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "sentence"),
    [
        (QuotaWaitReason.PROVIDER_QUOTA, "The provider quota of a pipeline node is used up until"),
        (QuotaWaitReason.PROVIDER_BUSY, "The provider of a pipeline node is busy until"),
        (
            QuotaWaitReason.SCHEDULE_WINDOW,
            "may only be called inside its allowed hours, closed until",
        ),
    ],
)
async def test_a_suspended_preview_is_a_report_with_its_wait(
    monkeypatch, jobs_preview, reason, sentence
):
    context = _context()
    monkeypatch.setattr(jobs_preview, "CONTEXT", context)
    resume_at = datetime(2026, 12, 4, 18, 3, tzinfo=UTC) + timedelta(hours=1)
    signal = RunSuspended(
        reason, resume_at, {"model": "albert-large", "window": "day"}, stage="enrich"
    )
    monkeypatch.setattr(jobs_preview._RUNNER, "run", AsyncMock(side_effect=signal))

    result = await jobs_preview.preview_pipeline(
        {},
        "preview-1",
        "11111111-1111-1111-1111-111111111111",
        content=b"%PDF-fake",
        filename="demo.pdf",
    )

    # 1. A report, never a raised signal: the poll resolves to 'done' with ok=false.
    report = PreviewResponse(**result)
    assert report.ok is False
    assert report.source_filename == "demo.pdf"
    # 2. The fixed sentence names the instant; the signal's own text never reaches the report.
    assert report.error is not None and sentence in report.error
    assert resume_at.isoformat() in report.error
    assert "run suspended" not in report.error
    # 3. The structured wait, for a client to schedule its retry.
    assert report.wait is not None
    assert report.wait.reason == reason.value
    assert report.wait.resume_at == resume_at
    assert report.wait.stage == "enrich"
    assert report.wait.scope == {"model": "albert-large", "window": "day"}
    # 4. Nothing durable was written.
    assert not context.database.ingestion.save.called
    assert not context.database.jobs.mark_failed.called
