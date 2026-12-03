# ====== Code Summary ======
# The harness's benchmark blob against the CURRENT blob models — no stack, no network.
#
# `DocForgeClient.chunk_blob` is driven through the real FastAPI app (a TestClient: the design and
# stage routes are pure, the stores connect lazily), then its blob goes through the exact validation
# POST /collections runs before any store touch. A harness override the pipeline's node configs no
# longer accept (issue #223: `timeout_seconds` on the dense_sparse embed node) fails here, not as a
# 422 in the retrieval gate. The fusion comparison's requests (its collection and search bodies, and
# its branch knob on the stock rerank search blob) go through the same app models and validator.
# Run with: `python -m pytest tests/rag_eval/test_harness_blob.py`.

import pathlib
import sys

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from tests.rag_eval.fusion_benchmark import FusionBenchmark, FusionStrategy
from tests.rag_eval.harness import DocForgeClient
from tests.rag_eval.support.fake_api import FakeApi

_APP_DIR = pathlib.Path(__file__).resolve().parents[2] / "app"


@pytest.fixture(scope="module")
def app_modules():
    """The real app and its collection-blob helpers, imported once app/ is on sys.path."""
    if str(_APP_DIR) not in sys.path:
        sys.path.insert(0, str(_APP_DIR))
    from entrypoint import app  # noqa: PLC0415

    from backend.routers.collections.blob_helpers import CollectionBlobHelpers  # noqa: PLC0415

    return app, CollectionBlobHelpers


@pytest.fixture
def harness(app_modules, monkeypatch) -> DocForgeClient:
    """A DocForgeClient over the real app, auth off whatever the ambient .env says."""
    from backend.context import CONTEXT  # noqa: PLC0415 — app/ is on sys.path by now

    monkeypatch.setattr(CONTEXT.auth_settings, "enabled", False)
    monkeypatch.setattr(CONTEXT.audit_settings, "enabled", False)
    app, _ = app_modules
    return DocForgeClient("", "", http=TestClient(app, base_url="http://testserver/api/v1"))


@pytest.mark.parametrize(
    ("min_tokens", "target_tokens"),
    [(None, None), (0, None), (64, 256)],
    ids=["product-default", "strict", "custom"],
)
def test_chunk_blob_passes_collection_creation_validation(
    harness: DocForgeClient, app_modules, min_tokens: int | None, target_tokens: int | None
) -> None:
    blob = harness.chunk_blob(min_tokens, target_tokens)

    _, blob_helpers = app_modules
    blob_helpers.canonical_pipeline(blob)  # raises the 422 POST /collections would answer


def test_chunk_blob_keeps_its_cpu_safe_embed_overrides(harness: DocForgeClient) -> None:
    blob = harness.chunk_blob(0, None)

    nodes = {node["id"]: node.get("config", {}) for node in blob["nodes"]}
    assert nodes["chunk"]["min_tokens"] == 0
    assert nodes["embed"]["batch_size"] == 8
    assert nodes["embed"]["dense"]["timeout_seconds"] == 180.0
    assert "timeout_seconds" not in nodes["embed"]


def test_the_fusion_requests_pass_the_app_request_models(app_modules) -> None:
    from backend.routers.collections.models import CreateCollectionRequest  # noqa: PLC0415
    from backend.routers.search.models import SearchRequest  # noqa: PLC0415

    api = FakeApi()
    http = httpx.Client(transport=httpx.MockTransport(api.handle), base_url="http://api/api/v1")
    FusionBenchmark(DocForgeClient("", "", http=http)).run(tuple(FusionStrategy))

    # What the benchmark actually sent: a body a route would refuse fails here, not at run time.
    CreateCollectionRequest.model_validate(api.created)
    for body in api.searches:
        SearchRequest.model_validate(body)


def test_branch_measure_on_the_rerank_preset_passes_search_blob_validation(
    harness: DocForgeClient, app_modules
) -> None:
    from backend.routers.collections.helpers import CollectionHelpers  # noqa: PLC0415

    _, blob_helpers = app_modules
    pipeline = blob_helpers.canonical_pipeline(harness.chunk_blob(None, None))
    search = FusionBenchmark.with_branch_measure(blob_helpers.search_preset_blob("hybrid_rerank"))

    CollectionHelpers.validate_search_blob(search, pipeline)
    # The validator does check node configs: an unknown key in the same place is refused.
    broken = FusionBenchmark.with_branch_measure(search)
    next(n for n in broken["nodes"] if n.get("family") == "retrieve")["config"]["bogus"] = True
    with pytest.raises(HTTPException, match="bogus: Extra inputs are not permitted"):
        CollectionHelpers.validate_search_blob(broken, pipeline)
