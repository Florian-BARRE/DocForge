# ====== Code Summary ======
# The read_technical surface withheld from text-only callers (findings M1, M2, L1, L3).
#
# M1: the search + chunk-browse hits never carry the drawing geometry (block_ids, 0-based page, bbox,
# block_locations) for a key without read_technical, even when ``return_fields`` asks for it —
# page_number (the citation) stays; a technical key still gets it. M2: every route returning a
# collection contract either shapes it through CollectionTechnicalView or demands read_technical (a
# source-level ratchet over the real app), and the shape nulls the blobs on the PATCH response too. L3:
# key creation/rotation refuses the reserved author names "root" / "anonymous". (L1, a job's error
# for a non-technical reader, is covered by test_failure_disclosure.py.)

import inspect
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.routing import APIRoute
from pydantic import ValidationError

from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.libs.search import BrowsePage, FilterResolution, SearchFilterResolver
from backend.routers.auth.models import CreateKeyRequest, RotateKeyRequest
from backend.routers.collections.models import CollectionModel, UpdateCollectionResponse
from backend.routers.collections.technical_view import CollectionTechnicalView
from shared_libs.public_models import FieldType
from shared_libs.public_models.search import Hit, SearchResult

COLL = "33333333-3333-3333-3333-333333333333"
_TECHNICAL_GEOMETRY = {"block_ids", "page", "bbox", "block_locations"}


# ── helpers ──────────────────────────────────────────────────────────────────────────────────────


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


def _principal(capabilities: list[str] | None):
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


def _hit(chunk: int) -> Hit:
    """A hydrated hit carrying the full geometry in its bag (as the read port emits it)."""
    return Hit(
        chunk_id=f"11111111-1111-1111-1111-{chunk:012d}",
        document_id="doc-a",
        score=0.9,
        rank=chunk,
        text=f"chunk {chunk}",
        metadata={
            "chunk_index": chunk,
            "token_count": 9,
            "heading_path": ["H"],
            "filename": "f.pdf",
            "document_title": "T",
            "document_metadata": {"topic": "a"},
            "block_ids": ["b"],
            "page": 2,
            "bbox": [0.1, 0.1, 0.2, 0.2],
            "block_locations": [{"page": 2, "bbox": [0.1, 0.1, 0.2, 0.2]}],
        },
    )


def _wire_reads(monkeypatch) -> None:
    """Patch the collection reads + make the stored-value filter resolution a pass-through."""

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
    schema = [
        SimpleNamespace(
            field_name="topic", filterable=True, field_type=FieldType.STRING, enum_values=None
        )
    ]
    monkeypatch.setattr(CONTEXT.database.collections, "get_schema", AsyncMock(return_value=schema))

    async def _resolve(self, filters, schema, sent=None):
        return FilterResolution(filters=dict(filters or {}), original=dict(sent or {}))

    monkeypatch.setattr(SearchFilterResolver, "resolve", _resolve)


def _wire_search(monkeypatch) -> None:
    _wire_reads(monkeypatch)
    result = SearchResult(query="q", hits=[_hit(1)])
    monkeypatch.setattr(
        CONTEXT.search_service, "search", AsyncMock(return_value=(result, (0, 0, None, 0)))
    )


def _wire_browse(monkeypatch) -> None:
    _wire_reads(monkeypatch)
    browse = AsyncMock(return_value=BrowsePage(hits=[_hit(1)], next_cursor=None))
    monkeypatch.setattr(CONTEXT, "chunk_browser", SimpleNamespace(browse=browse), raising=False)


_GEOMETRY_ASK = ["text", "page_number", *sorted(_TECHNICAL_GEOMETRY)]
_BEARER = {"Authorization": "Bearer df_test"}


# ── M1: geometry ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("return_fields", [None, _GEOMETRY_ASK])
def test_search_withholds_geometry_from_a_text_reader(client, monkeypatch, return_fields) -> None:
    _key_resolves(monkeypatch, ["read_text", "search"])
    _wire_search(monkeypatch)
    body = {"query": "q", "limit": 1}
    if return_fields is not None:
        body["return_fields"] = return_fields

    response = client.post(f"/api/v1/collections/{COLL}/search", json=body, headers=_BEARER)

    assert response.status_code == 200, response.text
    [hit] = response.json()["hits"]
    assert _TECHNICAL_GEOMETRY.isdisjoint(hit)
    assert hit["page_number"] == 3 and hit["text"] == "chunk 1"


def test_search_serves_geometry_to_a_technical_reader(client, monkeypatch) -> None:
    _key_resolves(monkeypatch, ["read_text", "read_technical", "search"])
    _wire_search(monkeypatch)

    response = client.post(
        f"/api/v1/collections/{COLL}/search", json={"query": "q", "limit": 1}, headers=_BEARER
    )

    assert response.status_code == 200, response.text
    [hit] = response.json()["hits"]
    assert _TECHNICAL_GEOMETRY <= set(hit)


@pytest.mark.parametrize(
    ("capabilities", "expect_geometry"),
    [(["read_text"], False), (["read_text", "read_technical"], True)],
)
def test_browse_geometry_follows_read_technical(
    client, monkeypatch, capabilities, expect_geometry
) -> None:
    _key_resolves(monkeypatch, capabilities)
    _wire_browse(monkeypatch)

    response = client.post(
        f"/api/v1/collections/{COLL}/chunks/browse",
        json={"return_fields": _GEOMETRY_ASK},
        headers=_BEARER,
    )

    assert response.status_code == 200, response.text
    [chunk] = response.json()["chunks"]
    assert (_TECHNICAL_GEOMETRY <= set(chunk)) is expect_geometry
    assert _TECHNICAL_GEOMETRY.isdisjoint(chunk) is not expect_geometry
    assert chunk["page_number"] == 3


# ── M2: collection contracts ─────────────────────────────────────────────────────────────────────


def test_every_collection_returning_route_is_shaped_or_technical(fastapi_app) -> None:
    """A route answering a CollectionModel either shapes it or demands read_technical."""

    def _caps(dependant) -> set[str]:
        found: set[str] = set()
        for dependency in dependant.dependencies:
            for cell in getattr(dependency.call, "__closure__", None) or ():
                if type(cell.cell_contents).__name__ == "Capability":
                    found.add(cell.cell_contents.value)
            found |= _caps(dependency)
        return found

    def _walk(routes) -> list:
        found = []
        for route in routes:
            if isinstance(route, APIRoute):
                found.append(route)
            elif hasattr(route, "original_router"):
                found.extend(_walk(route.original_router.routes))
        return found

    unshaped = []
    checked = 0
    for route in _walk(fastapi_app.routes):
        model = route.response_model
        inner = getattr(model, "__args__", (model,))[0]
        if not (inspect.isclass(inner) and issubclass(inner, CollectionModel)):
            continue
        checked += 1
        source = inspect.getsource(inspect.unwrap(route.endpoint))
        if "CollectionTechnicalView.shape" not in source and "read_technical" not in _caps(
            route.dependant
        ):
            unshaped.append(f"{sorted(route.methods)} {route.path}")

    assert checked >= 4  # list, get, create, patch
    assert unshaped == []


def test_shape_nulls_blobs_on_the_patch_response_and_keeps_the_diff(fastapi_app) -> None:
    response = UpdateCollectionResponse.model_construct(
        name="c", pipeline={"nodes": []}, search={"x": 1}, dry_run=True, schema_diff={"added": []}
    )

    [lean] = CollectionTechnicalView.shape([response], _principal(["write"]))
    [full] = CollectionTechnicalView.shape([response], _principal(["write", "read_technical"]))

    assert lean.pipeline is None and lean.search is None
    assert lean.dry_run is True and lean.schema_diff == {"added": []}
    assert full is response


# ── L3: reserved key names ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["root", "anonymous", " Root ", "ANONYMOUS"])
def test_key_create_and_rotate_refuse_reserved_names(fastapi_app, name) -> None:
    with pytest.raises(ValidationError, match="reserved"):
        CreateKeyRequest(name=name)
    with pytest.raises(ValidationError, match="reserved"):
        RotateKeyRequest(name=name)


def test_key_create_route_answers_422_on_a_reserved_name(client) -> None:
    response = client.post("/api/v1/auth/keys", json={"name": "root"})
    assert response.status_code == 422
    assert "reserved" in response.text


def test_regular_key_name_is_accepted(fastapi_app) -> None:
    assert CreateKeyRequest(name="root-ci").name == "root-ci"
