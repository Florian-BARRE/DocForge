# ====== Code Summary ======
# The worker preview job applies the ingestion's provider preflight and the ingestion's time limit.
# Preflight: a provider leaf an ingestion would refuse (e.g. an empty key on the metadata prep) makes the
# preview ok=false BEFORE any spend, with the ingestion's message (it used to pass, the failing calls
# being absorbed by a fail-soft branch); WORKER_PREFLIGHT_ENABLED=false skips it, as for an ingestion.
# Time limit: the collection's job_timeout_seconds, else WORKER_JOB_TIMEOUT_SECONDS, optionally capped
# by WORKER_PREVIEW_RUN_TIMEOUT_SECONDS (it used to be a fixed 300 s); a collection above the ceiling is
# refused as an ingestion refuses it; a preview stopped by the limit names it and how to lift it.

# ====== Standard Library Imports ======
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import ErrorInfo, NodeExecutionRecord, NodeStatus

_COLLECTION = "11111111-1111-1111-1111-111111111111"


def _context(job_timeout_seconds=None, preview_cap=0.0, preflight_enabled=True) -> SimpleNamespace:
    database = MagicMock()
    database.collections.get = AsyncMock(
        return_value=SimpleNamespace(
            id=uuid.UUID(_COLLECTION),
            name="demo",
            supported_formats=["pdf"],
            max_file_size_bytes=10 * 1024 * 1024,
            pipeline=None,
            estimate_overrides=None,
            job_timeout_seconds=job_timeout_seconds,
        )
    )
    database.collections.get_schema = AsyncMock(return_value=[])
    settings = SimpleNamespace(
        preview=SimpleNamespace(
            run_timeout_seconds=preview_cap,
            max_chunks=20,
            chunk_text_max_chars=2000,
            max_bytes=10 * 1024 * 1024,
        ),
        ingest=SimpleNamespace(
            preflight_enabled=preflight_enabled,
            egress_policy=None,
            job_timeout_max_seconds=7200.0,
        ),
    )
    return SimpleNamespace(
        database=database, jobs_settings=settings, job_timeout_seconds=1800.0, logger=MagicMock()
    )


async def _preview(jobs_preview) -> dict:
    return await jobs_preview.preview_pipeline(
        {}, "preview-1", _COLLECTION, content=b"%PDF-1.4", filename="demo.pdf"
    )


# ---------------------------------------------------------------- preflight


@pytest.mark.asyncio
async def test_a_failing_provider_leaf_refuses_the_preview_before_any_spend(
    monkeypatch, jobs_preview
) -> None:
    monkeypatch.setattr(jobs_preview, "CONTEXT", _context())
    failures = AsyncMock(return_value=["meta_chunk_prep (metagen_chunk_prep): rejected the key"])
    monkeypatch.setattr(jobs_preview._PREFLIGHT, "failures", failures)
    execute = AsyncMock()
    monkeypatch.setattr(jobs_preview._RUNNER._engine, "execute", execute)

    result = await _preview(jobs_preview)

    assert result["ok"] is False
    assert result["error"].startswith("preflight failed for 1 node(s) before any spend")
    assert "meta_chunk_prep" in result["error"]
    failures.assert_awaited_once()
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_preflight_disabled_skips_the_sweep(monkeypatch, jobs_preview) -> None:
    monkeypatch.setattr(jobs_preview, "CONTEXT", _context(preflight_enabled=False))
    failures = AsyncMock(return_value=["never"])
    monkeypatch.setattr(jobs_preview._PREFLIGHT, "failures", failures)
    record = NodeExecutionRecord(node_id="r", kind="group", status=NodeStatus.FAILED, duration_ms=1)
    monkeypatch.setattr(
        jobs_preview._RUNNER._engine, "execute", AsyncMock(return_value=(None, record))
    )

    await _preview(jobs_preview)

    failures.assert_not_awaited()


# ---------------------------------------------------------------- time limit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("collection_timeout", "cap", "expected"),
    [(None, 0.0, 1800.0), (3600.0, 0.0, 3600.0), (3600.0, 600.0, 600.0), (300.0, 600.0, 300.0)],
)
async def test_the_preview_gets_the_ingestion_time_limit(
    monkeypatch, jobs_preview, collection_timeout, cap, expected
) -> None:
    monkeypatch.setattr(jobs_preview, "CONTEXT", _context(collection_timeout, cap))
    record = NodeExecutionRecord(node_id="r", kind="group", status=NodeStatus.FAILED, duration_ms=1)
    run = AsyncMock(return_value=(None, record))
    monkeypatch.setattr(jobs_preview._RUNNER, "run", run)

    await _preview(jobs_preview)

    assert run.await_args.kwargs["timeout_seconds"] == expected
    assert run.await_args.kwargs["preflight"] is not None


@pytest.mark.asyncio
async def test_a_collection_above_the_ceiling_is_refused_like_an_ingestion(
    monkeypatch, jobs_preview
) -> None:
    monkeypatch.setattr(jobs_preview, "CONTEXT", _context(job_timeout_seconds=14400.0))
    run = AsyncMock()
    monkeypatch.setattr(jobs_preview._RUNNER, "run", run)

    result = await _preview(jobs_preview)

    assert result["ok"] is False
    assert "WORKER_JOB_TIMEOUT_MAX_SECONDS" in result["error"]
    run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("collection_timeout", "cap", "named"),
    [
        (3600.0, 0.0, "collection's job_timeout_seconds"),
        (None, 0.0, "WORKER_JOB_TIMEOUT_SECONDS"),
        (3600.0, 300.0, "WORKER_PREVIEW_RUN_TIMEOUT_SECONDS"),
    ],
)
async def test_a_preview_stopped_by_its_limit_names_it(
    monkeypatch, jobs_preview, collection_timeout, cap, named
) -> None:
    monkeypatch.setattr(jobs_preview, "CONTEXT", _context(collection_timeout, cap))
    record = NodeExecutionRecord(
        node_id="r",
        kind="group",
        status=NodeStatus.FAILED,
        duration_ms=1,
        error=ErrorInfo(error_type="TimeoutError", message="pipeline exceeded 300s"),
    )
    monkeypatch.setattr(jobs_preview._RUNNER, "run", AsyncMock(return_value=(None, record)))

    result = await _preview(jobs_preview)

    assert result["ok"] is False
    assert "time limit" in result["error"] and named in result["error"]
