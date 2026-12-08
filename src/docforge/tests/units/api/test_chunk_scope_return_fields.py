# ====== Code Summary ======
# return_fields ``metadata.<field>`` for chunk-scope fields (values generated per chunk), on POST /search
# and POST /chunks/browse. A chunk-scope name is returnable: the read port reads the hit page's values
# in ONE query and merges them into each hit's metadata; a name that is neither a filterable document
# field nor a chunk-scope field is a 422 listing the returnable names (it used to come back as {}).
# The whole ``metadata`` keeps its document-only content. Stores and the search service are doubles.

# ====== Standard Library Imports ======
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.context import CONTEXT
from backend.libs.search import BrowsePage, CollectionReadPortImpl, HitProjection
from shared_libs.public_models import FieldScope, FieldType
from shared_libs.public_models.search import Hit, SearchResult

_COLLECTION = "33333333-3333-3333-3333-333333333333"
_SEARCH = f"/api/v1/collections/{_COLLECTION}/search"
_BROWSE = f"/api/v1/collections/{_COLLECTION}/chunks/browse"


def _field(name: str, scope: FieldScope, filterable: bool) -> SimpleNamespace:
    return SimpleNamespace(
        field_name=name,
        scope=scope,
        filterable=filterable,
        field_type=FieldType.STRING,
        enum_values=None,
    )


# A filterable document field, a non-filterable one (never on a hit) and a chunk-scope field.
_SCHEMA = [
    _field("topic", FieldScope.DOCUMENT, True),
    _field("notes", FieldScope.DOCUMENT, False),
    _field("chunk_summary", FieldScope.CHUNK, False),
]


def _hit() -> Hit:
    return Hit(
        chunk_id="11111111-1111-1111-1111-000000000001",
        document_id="doc-a",
        score=0.9,
        text="t",
        metadata={"document_metadata": {"topic": "a", "chunk_summary": "s1"}},
    )


@pytest.fixture
def wired(fastapi_app, monkeypatch) -> SimpleNamespace:
    """Patch the collection reads, the search service and the chunk browser."""
    embed = {"node_type": "action", "id": "embed", "family": "embed", "kind": "bge_server"}
    embed["config"] = {"model": "BAAI/bge-m3", "base_url": "http://bge:8008"}
    pipeline = {"node_type": "group", "id": "root", "nodes": [embed], "transitions": []}
    pipeline["bindings"] = {}
    collection = SimpleNamespace(pipeline=pipeline, search={}, title_field=None)
    monkeypatch.setattr(CONTEXT.database.collections, "get", AsyncMock(return_value=collection))
    monkeypatch.setattr(CONTEXT.database.collections, "get_schema", AsyncMock(return_value=_SCHEMA))
    search = AsyncMock(return_value=(SearchResult(query="q", hits=[_hit()]), (0, 0, None, 0)))
    monkeypatch.setattr(CONTEXT.search_service, "search", search)
    browse = AsyncMock(return_value=BrowsePage(hits=[_hit()], next_cursor=None))
    monkeypatch.setattr(CONTEXT, "chunk_browser", SimpleNamespace(browse=browse), raising=False)
    return SimpleNamespace(search=search, browse=browse)


@pytest.mark.parametrize("url", [_SEARCH, _BROWSE])
@pytest.mark.parametrize("name", ["metadata.unknown", "metadata.notes"])
def test_a_metadata_key_that_is_not_returnable_is_422(client, wired, url, name) -> None:
    """Unknown, or a document field that is not filterable: never a silent {} again."""
    body = {"return_fields": [name]} | ({"query": "q"} if url == _SEARCH else {})
    response = client.post(url, json=body)

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert name.split(".", 1)[1] in detail and "chunk_summary" in detail and "topic" in detail
    wired.search.assert_not_awaited()
    wired.browse.assert_not_awaited()


def test_search_returns_a_requested_chunk_scope_field(client, wired) -> None:
    response = client.post(
        _SEARCH, json={"query": "q", "return_fields": ["metadata.chunk_summary", "text"]}
    )

    assert response.status_code == 200, response.text
    assert response.json()["hits"][0]["metadata"] == {"chunk_summary": "s1"}
    projection = wired.search.await_args.kwargs["projection"]
    assert projection.chunk_metadata_keys == frozenset({"chunk_summary"})


def test_browse_returns_a_requested_chunk_scope_field(client, wired) -> None:
    response = client.post(
        _BROWSE, json={"return_fields": ["metadata.chunk_summary", "metadata.topic"]}
    )

    assert response.status_code == 200, response.text
    assert response.json()["chunks"][0]["metadata"] == {"chunk_summary": "s1", "topic": "a"}
    projection = wired.browse.await_args.kwargs["projection"]
    assert projection.chunk_metadata_keys == frozenset({"chunk_summary"})


def _port(chunk_ids: list[uuid.UUID], doc_uuid: uuid.UUID) -> SimpleNamespace:
    rows = [
        SimpleNamespace(
            id=chunk_id,
            document_id=doc_uuid,
            text="t",
            chunk_index=index,
            token_count=1,
            heading_path=[],
        )
        for index, chunk_id in enumerate(chunk_ids)
    ]
    return SimpleNamespace(
        documents=SimpleNamespace(
            get_chunks_by_ids=AsyncMock(return_value=rows),
            get_by_ids=AsyncMock(return_value=[]),
            get_filterable_metadata_for_documents=AsyncMock(
                return_value={doc_uuid: {"topic": "a"}}
            ),
            get_chunk_metadata_for_chunks=AsyncMock(
                return_value={chunk_ids[0]: {"chunk_summary": "s0"}}
            ),
            get_block_locations_for_chunks=AsyncMock(return_value={}),
        )
    )


def _scoped(return_fields: list[str]) -> HitProjection:
    projection, _ = HitProjection.from_request(return_fields, ["text"])
    assert projection is not None
    scoped, unknown = projection.scoped(["topic"], ["chunk_summary"])
    assert unknown == []
    return scoped


def test_read_port_reads_chunk_values_once_for_the_page_and_merges_them(fastapi_app) -> None:
    doc_uuid, chunk_ids = uuid.uuid4(), [uuid.uuid4(), uuid.uuid4()]
    database = _port(chunk_ids, doc_uuid)
    port = CollectionReadPortImpl(
        database,
        uuid.uuid4(),
        max_disabled_exclusions=10,
        projection=_scoped(["metadata.chunk_summary", "metadata.topic"]),
    )

    hits = asyncio.run(port.hydrate([str(chunk_id) for chunk_id in chunk_ids]))

    database.documents.get_chunk_metadata_for_chunks.assert_awaited_once_with(
        chunk_ids, ["chunk_summary"]
    )
    first, second = (hits[str(chunk_id)].metadata["document_metadata"] for chunk_id in chunk_ids)
    assert first == {"topic": "a", "chunk_summary": "s0"}
    assert second == {"topic": "a"}


def test_read_port_skips_the_document_read_when_only_chunk_fields_are_asked(fastapi_app) -> None:
    doc_uuid, chunk_ids = uuid.uuid4(), [uuid.uuid4()]
    database = _port(chunk_ids, doc_uuid)
    port = CollectionReadPortImpl(
        database,
        uuid.uuid4(),
        max_disabled_exclusions=10,
        projection=_scoped(["metadata.chunk_summary"]),
    )

    asyncio.run(port.hydrate([str(chunk_ids[0])]))

    database.documents.get_filterable_metadata_for_documents.assert_not_awaited()
    database.documents.get_chunk_metadata_for_chunks.assert_awaited_once()


def test_whole_metadata_never_reads_chunk_values(fastapi_app) -> None:
    doc_uuid, chunk_ids = uuid.uuid4(), [uuid.uuid4()]
    database = _port(chunk_ids, doc_uuid)
    port = CollectionReadPortImpl(
        database, uuid.uuid4(), max_disabled_exclusions=10, projection=_scoped(["metadata"])
    )

    asyncio.run(port.hydrate([str(chunk_ids[0])]))

    database.documents.get_chunk_metadata_for_chunks.assert_not_awaited()


def test_scoped_keeps_the_chunk_keys_through_without() -> None:
    projection, _ = HitProjection.from_request(["metadata.chunk_summary", "bbox"], ["bbox"])
    assert projection is not None
    scoped, _ = projection.scoped([], ["chunk_summary"])

    narrowed = HitProjection.without(scoped, ["bbox"], frozenset({"bbox"}))

    assert narrowed.chunk_metadata_keys == frozenset({"chunk_summary"})
    assert "bbox" not in narrowed.fields
