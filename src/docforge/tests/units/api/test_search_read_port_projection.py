# ====== Code Summary ======
# CollectionReadPortImpl hydration under a return_fields projection: the reads feeding only unrequested
# hit fields (block geometry, document metadata, document identity) are skipped, a geometry-derived
# field runs only the block-location read, and no projection keeps every read. Facades are doubles.

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.libs.search import CollectionReadPortImpl, HitProjection


def _port_database(doc_uuid: uuid.UUID, chunk_uuid: uuid.UUID) -> SimpleNamespace:
    """A documents facade double whose reads are all AsyncMocks (asserted awaited or not)."""
    row = SimpleNamespace(
        id=chunk_uuid,
        document_id=doc_uuid,
        text="Audit rights.",
        chunk_index=7,
        token_count=12,
        heading_path=[],
    )
    return SimpleNamespace(
        documents=SimpleNamespace(
            get_chunks_by_ids=AsyncMock(return_value=[row]),
            get_by_ids=AsyncMock(
                return_value=[SimpleNamespace(id=doc_uuid, filename="c.pdf", title="C")]
            ),
            get_filterable_metadata_for_documents=AsyncMock(return_value={doc_uuid: {"k": "v"}}),
            get_block_locations_for_chunks=AsyncMock(
                return_value={
                    str(chunk_uuid): [{"block_id": "b1", "page": 2, "bbox": [0, 0, 1, 1]}]
                }
            ),
        )
    )


def test_read_port_skips_unrequested_hydration_reads(fastapi_app) -> None:
    """A text/score-only projection never runs the geometry, metadata or document reads."""

    doc_uuid, chunk_uuid = uuid.uuid4(), uuid.uuid4()
    database = _port_database(doc_uuid, chunk_uuid)
    projection, _ = HitProjection.from_request(["text", "score"], ["text", "score"])
    port = CollectionReadPortImpl(
        database, uuid.uuid4(), max_disabled_exclusions=2000, projection=projection
    )

    hit = asyncio.run(port.hydrate([str(chunk_uuid)]))[str(chunk_uuid)]

    assert hit.text == "Audit rights."
    database.documents.get_block_locations_for_chunks.assert_not_awaited()
    database.documents.get_filterable_metadata_for_documents.assert_not_awaited()
    database.documents.get_by_ids.assert_not_awaited()


def test_read_port_reads_geometry_only_when_a_geometry_field_is_requested(fastapi_app) -> None:
    """page_number is geometry-derived: requesting it runs the block-location read (only that)."""

    doc_uuid, chunk_uuid = uuid.uuid4(), uuid.uuid4()
    database = _port_database(doc_uuid, chunk_uuid)
    projection, _ = HitProjection.from_request(["page_number"], ["page_number"])
    port = CollectionReadPortImpl(
        database, uuid.uuid4(), max_disabled_exclusions=2000, projection=projection
    )

    hit = asyncio.run(port.hydrate([str(chunk_uuid)]))[str(chunk_uuid)]

    assert hit.metadata["page"] == 2
    database.documents.get_block_locations_for_chunks.assert_awaited_once()
    database.documents.get_filterable_metadata_for_documents.assert_not_awaited()


def test_read_port_without_projection_reads_everything(fastapi_app) -> None:
    """No projection (the default) keeps every hydration read — the full hit, unchanged."""

    doc_uuid, chunk_uuid = uuid.uuid4(), uuid.uuid4()
    database = _port_database(doc_uuid, chunk_uuid)
    port = CollectionReadPortImpl(database, uuid.uuid4(), max_disabled_exclusions=2000)
    hit = asyncio.run(port.hydrate([str(chunk_uuid)]))[str(chunk_uuid)]

    assert hit.metadata["document_metadata"] == {"k": "v"}
    assert hit.metadata["filename"] == "c.pdf"
    database.documents.get_block_locations_for_chunks.assert_awaited_once()
