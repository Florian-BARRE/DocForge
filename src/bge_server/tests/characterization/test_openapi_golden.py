# ====== Code Summary ======
# Characterization (safety net) of the bge_server HTTP surface: the OpenAPI document of create_app()
# is pinned to a committed golden (goldens/openapi.json), so the route set, the request and response
# schemas and the declared status codes cannot change unnoticed. It records TODAY's behaviour on main:
# a diff is a refactor decision to review (shared-core extraction, router moves), never a test to
# fix by regenerating blindly. The app is built without running its lifespan, so no model loads.
#
# R-27 step 2 (bge adopts model_server_core): the inference routes are byte-identical; only GET /health
# changed, because it is now the core HealthRoute (schema BgeHealthResponse = core HealthResponse +
# the two model ids, so the body gains a `detail: null` field; operationId and summary follow the
# core handler). The typed 500 is not declared in OpenAPI (see test_inference_routes_golden.py).
#
# Model build in the background (port open first): GET /health gained `load` (the build's phase and
# duration) and `components` (each model part's state); no other route changed.
#
# To regenerate after a REVIEWED, intended contract change (from src/bge_server):
#   uv run --no-sync python -c "import json; from backend import BgeServer; \
#     from config_loader import BgeServerConfig; print(json.dumps( \
#     BgeServer(BgeServerConfig).create_app().openapi(), indent=2, sort_keys=True, \
#     ensure_ascii=False))" \
#     > tests/characterization/goldens/openapi.json

# ====== Standard Library Imports ======
import json
from pathlib import Path

# ====== Third-Party Library Imports ======
from fastapi import FastAPI

# ====== Internal Project Imports ======
from backend import BgeServer
from config_loader import BgeServerConfig


def create_app() -> FastAPI:
    return BgeServer(BgeServerConfig).create_app()


GOLDEN_PATH = Path(__file__).parent / "goldens" / "openapi.json"

# (method, path) -> sorted declared response status codes: a readable view of the route set that
# fails with a clear message before the full-document diff does.
EXPECTED_ROUTES = {
    ("GET", "/health"): ["200"],
    ("POST", "/embed"): ["200", "422"],
    ("POST", "/embed_all"): ["200", "422"],
    ("POST", "/embed_colbert"): ["200", "422"],
    ("POST", "/embed_sparse"): ["200", "422"],
    ("POST", "/rerank"): ["200", "422"],
}


def _routes(schema: dict) -> dict[tuple[str, str], list[str]]:
    """Flatten an OpenAPI document into {(METHOD, path): sorted status codes}."""
    return {
        (method.upper(), path): sorted(operation["responses"])
        for path, item in schema["paths"].items()
        for method, operation in item.items()
    }


def test_route_set_and_declared_status_codes_match_the_recorded_surface() -> None:
    assert _routes(create_app().openapi()) == EXPECTED_ROUTES


def test_openapi_document_matches_the_committed_golden() -> None:
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert create_app().openapi() == golden


def test_openapi_golden_file_is_the_canonical_serialization() -> None:
    """The golden is stored sorted and indented, so a regeneration produces a minimal diff."""
    raw = GOLDEN_PATH.read_text(encoding="utf-8")
    canonical = json.dumps(json.loads(raw), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert raw == canonical
