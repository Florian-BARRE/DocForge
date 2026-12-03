# ====== Code Summary ======
# The other read paths of a failure text, one leak test each. To a caller without read_technical: a
# document's warning after a failed replay (explorer list and detail, the corpus grid row), old raw
# rows included; a chunk toggle's search-store sync error; a cancelled job and a cancelled
# document's failure reason read ``cancelled``. On the read_technical surface, which keeps the raw
# text: no credential (URL userinfo, secret parameter) in a job's error, a stage event's detail
# (trace and stream), a transfer's error, a preview's error and trace, a health build error.

import importlib
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.libs.corpus.mapper import CorpusMapper
from backend.libs.health.graph_builds import CollectionGraphBuilder
from backend.routers.explorer.helpers import ExplorerHelpers
from backend.routers.jobs.models import JobStatus as JobStatusModel
from backend.routers.jobs.models_trace import JobEvent
from backend.routers.transfers.models import TransferStatus
from shared_libs.pipelines.preview import PreviewResponse
from shared_libs.services.db.facades import ChunkToggle, ReplayFailureWarning
from shared_libs.services.db.facades.payloads import ChunkToggleResult
from shared_libs.services.db.postgresql.tables import DocumentStatus, JobKind, JobStatus

_FAKE_KEY = "fake-key-0123456789"  # gitleaks:allow — a deliberate fake secret
_FAKE_PW = "fake-pw-987"  # gitleaks:allow — a deliberate fake secret
_RAW = (
    f"ConnectError: refused by http://svc:{_FAKE_PW}@10.0.3.7:8000/embed?api_key={_FAKE_KEY} "
    "while reading /srv/docforge/uploads/contract.pdf"
)
_SECRETS = (_FAKE_KEY, _FAKE_PW)
_TOPOLOGY = ("10.0.3.7", "8000", "/embed", "/srv/docforge")


def _principal(capabilities: list[str]) -> AuthPrincipal:
    key = SimpleNamespace(
        id=uuid.uuid4(),
        name="k",
        prefix="df_k",
        permissions={"capabilities": capabilities, "collections": ["*"]},
        revoked_at=None,
        user_id="u",
    )
    return AuthPrincipal(user=SimpleNamespace(is_active=True), key=key, is_full_access=False)


def _assert_no(fragments, text: str) -> None:
    for fragment in fragments:
        assert fragment not in text, (fragment, text)


# ── a failed replay's document warning ───────────────────────────────────────────────────────────

_LEGACY_WARNING = (
    f"Replay from 'chunk' failed ({_RAW}) — the previous chunks and vectors are still served; "
    "re-run the replay or a full reingest."
)


def _document(warning: str | None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        collection_id=uuid.uuid4(),
        filename="f.pdf",
        format="pdf",
        mime_type="application/pdf",
        status=DocumentStatus.DONE,
        page_count=1,
        file_size=10,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        title="T",
        language="en",
        enabled=True,
        chunk_count=3,
        warning_reason=warning,
        source_kind="digital_born",
        source_hash="h",
        pdf_blob_hash=None,
        simhash=None,
        pipeline_version="1",
        role=None,
    )


def test_an_old_raw_replay_warning_is_served_as_the_fixed_sentence() -> None:
    document = _document(_LEGACY_WARNING)
    served = [
        ExplorerHelpers.list_item(document).warning_reason,
        ExplorerHelpers.detail(document, []).warning_reason,
        CorpusMapper.grid_row(document, [], {}).warning_reason,
    ]
    for text in served:
        _assert_no(_SECRETS + _TOPOLOGY + ("ConnectError",), text)
        assert text == ReplayFailureWarning.build("chunk")


def test_a_non_replay_warning_is_served_unchanged() -> None:
    zero_chunk = "The pipeline ran to completion but produced 0 chunks."
    assert ExplorerHelpers.list_item(_document(zero_chunk)).warning_reason == zero_chunk
    assert ReplayFailureWarning.served(ReplayFailureWarning.build("embed")) == (
        ReplayFailureWarning.build("embed")
    )


# ── chunk toggle: search-store sync error ────────────────────────────────────────────────────────


def _wire_toggle(monkeypatch) -> uuid.UUID:
    chunk_id = uuid.uuid4()
    outcome = ChunkToggle(chunk_id=chunk_id, enabled=False, reindex_required=False)
    result = ChunkToggleResult(outcomes=[outcome], search_sync_pending=True, search_sync_error=_RAW)
    enablement = SimpleNamespace(set_chunks_enabled=AsyncMock(return_value=result))
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(enablement=enablement), raising=False)
    guards = importlib.import_module("backend.routers.explorer.guards").ExplorerGuards
    monkeypatch.setattr(guards, "assert_chunk_scope", AsyncMock())
    return chunk_id


@pytest.mark.parametrize(
    ("capabilities", "technical"), [(["write"], False), (["write", "read_technical"], True)]
)
async def test_chunk_toggle_sync_error_follows_the_disclosure_rule(
    fastapi_app, monkeypatch, capabilities, technical
) -> None:
    routes = importlib.import_module("backend.routers.explorer.write_routes")
    models = importlib.import_module("backend.routers.explorer.models")
    chunk_id = _wire_toggle(monkeypatch)
    principal = _principal(capabilities)

    single = await routes.set_chunk_enabled(
        chunk_id, models.ChunkEnabledPatch(enabled=False), principal=principal
    )
    bulk = await routes.set_chunks_enabled(
        models.BulkChunkEnabledPatch(chunk_ids=[chunk_id], enabled=False), principal=principal
    )

    for text in (single.search_sync_error, bulk.search_sync_error):
        _assert_no(_SECRETS, text)
        if technical:
            assert "10.0.3.7:8000/embed" in text and "api_key=***" in text
        else:
            _assert_no(_TOPOLOGY + ("ConnectError",), text)
            assert text.startswith("The search store could not be updated")


# ── cancelled jobs ───────────────────────────────────────────────────────────────────────────────


def _cancelled_job():
    return SimpleNamespace(
        id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        collection_id=uuid.uuid4(),
        status=JobStatus.CANCELLED,
        kind=JobKind.INGEST,
        cancel_requested=True,
        progress=40,
        current_stage="embed",
        error=f"cancelled: {_RAW}",
        attempt=1,
        started_at=None,
        finished_at=None,
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        total_prompt_tokens=0,
        total_completion_tokens=0,
        cost_usd=0,
        items_done=None,
        items_total=None,
        failed_node_id=None,
        failed_node_kind=None,
        failed_item_index=None,
        error_type=None,
    )


async def test_a_cancelled_job_and_document_read_cancelled(fastapi_app, monkeypatch) -> None:
    job = _cancelled_job()
    entry = SimpleNamespace(
        job=job,
        document_filename="f.pdf",
        document_title=None,
        collection_name="c",
        document_display_title=None,
    )
    jobs = SimpleNamespace(
        get_with_names=AsyncMock(return_value=entry),
        get_latest_for_document=AsyncMock(return_value=job),
    )
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(jobs=jobs), raising=False)
    principal = _principal(["read_text"])
    job_routes = importlib.import_module("backend.routers.jobs.job_routes")
    explorer = importlib.import_module("backend.routers.explorer.document_routes")

    status = await job_routes.get_job(job_id=job.id, principal=principal)
    document = SimpleNamespace(id=job.document_id, status=DocumentStatus.CANCELLED)
    reason = await explorer._failure_reason(document, principal)

    for text in (status.error, reason):
        _assert_no(_SECRETS + _TOPOLOGY, text)
        assert "[cancelled]" in text


# ── read_technical surface: never a credential ───────────────────────────────────────────────────


def test_job_status_and_stream_snapshot_carry_no_credential() -> None:
    job = _cancelled_job()
    job.status, job.error = JobStatus.FAILED, _RAW
    error = JobStatusModel.from_row(job).error
    _assert_no(_SECRETS, error)
    assert "10.0.3.7:8000/embed" in error


def test_stage_event_detail_carries_no_credential() -> None:
    event = SimpleNamespace(
        id=uuid.uuid4(),
        stage="embed",
        status="failed",
        node_kind="bge_server",
        started_at=None,
        finished_at=None,
        detail=_RAW,
        prompt_tokens=None,
        completion_tokens=None,
        cost_usd=None,
        score=None,
        node_path="embed",
        depth=0,
        parent_path=None,
        item_index=None,
        has_full_input=False,
        has_full_output=False,
    )
    detail = JobEvent.from_row(event, include_summaries=False).detail
    _assert_no(_SECRETS, detail)
    assert "api_key=***" in detail and "10.0.3.7:8000" in detail


def test_transfer_error_carries_no_credential() -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(),
        kind="export",
        status="failed",
        progress=10,
        stage=None,
        counts=None,
        error=_RAW,
        collection_id=None,
        collection_name="c",
        size_bytes=None,
        format_version=None,
        dense_dim=None,
        expires_at=None,
        started_at=None,
        finished_at=None,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    error = TransferStatus.from_row(row).error
    _assert_no(_SECRETS, error)
    assert "/srv/docforge" in error


def _failed_preview() -> dict:
    trace_node = {
        "node_id": "embed",
        "kind": "bge_server",
        "status": "failed",
        "duration_ms": 1.0,
        "depth": 0,
        "node_path": "embed",
        "parent_path": None,
        "item_index": None,
        "score": None,
        "error_type": "ConnectError",
        "error_message": _RAW,
    }
    return {
        "ok": False,
        "source_filename": "f.pdf",
        "ir": None,
        "chunk_count": 0,
        "chunks": [],
        "chunks_truncated": False,
        "vector_set_count": 0,
        "cost": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_usd": None,
            "priced_call_count": 0,
        },
        "trace": [trace_node],
        "warnings": [],
        "failed_node_id": "embed",
        "failed_node_kind": "bge_server",
        "error": _RAW,
    }


async def test_preview_routes_carry_no_credential(fastapi_app, monkeypatch) -> None:
    routes = importlib.import_module("backend.routers.collections.preview_routes")
    collections = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4())))
    queue = SimpleNamespace(
        get_preview_result=AsyncMock(return_value=("done", _failed_preview(), _RAW))
    )
    monkeypatch.setattr(
        CONTEXT, "database", SimpleNamespace(collections=collections), raising=False
    )
    monkeypatch.setattr(CONTEXT, "queue", queue, raising=False)

    polled = await routes.get_preview_job(
        collection_id=uuid.uuid4(), preview_id="p1", principal=_principal(["write"])
    )
    inline = routes.TechnicalTextRedactor.preview(PreviewResponse(**_failed_preview()))

    for text in (
        polled.error,
        polled.result.error,
        polled.result.trace[0].error_message,
        inline.error,
        inline.trace[0].error_message,
    ):
        _assert_no(_SECRETS, text)
        assert "10.0.3.7:8000/embed" in text


def test_health_build_error_carries_no_credential(monkeypatch) -> None:
    builds = importlib.import_module("backend.libs.health.graph_builds")
    monkeypatch.setattr(
        builds.BlobNormalizer, "normalize", lambda blob: (_ for _ in ()).throw(RuntimeError(_RAW))
    )
    outcome = CollectionGraphBuilder.build_ingest(SimpleNamespace(), SimpleNamespace(), {})
    assert not outcome.buildable
    _assert_no(_SECRETS, outcome.error)
    assert outcome.error.startswith("RuntimeError: ConnectError")
