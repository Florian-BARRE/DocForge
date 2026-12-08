# ====== Code Summary ======
# EXECUTES ChunkApi.get_metadata_for_chunks against a real Postgres: the search / browse hydration read
# of a hit page's requested chunk-scope fields — one query, only the named fields, only the given
# chunks, a chunk with none of them absent from the map.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

# ====== Internal Project Imports ======
from shared_libs.public_models import FieldOrigin, FieldScope, FieldType
from shared_libs.services.db.postgresql.apis import ChunkApi
from shared_libs.services.db.postgresql.tables import (
    Chunk,
    ChunkMetadata,
    Collection,
    Document,
    DocumentStatus,
    MetadataField,
    SourceKind,
)

pytestmark = pytest.mark.db


def _chunk(document_id: uuid.UUID, index: int) -> Chunk:
    return Chunk(
        id=uuid.uuid4(),
        document_id=document_id,
        config_hash="c",
        chunk_index=index,
        strategy="s",
        text="t",
        token_count=1,
    )


async def test_reads_only_the_named_fields_of_the_given_chunks(migrated_db_dsn: str) -> None:
    engine = create_async_engine(migrated_db_dsn)
    try:
        async with AsyncSession(engine) as session:
            # 1. One collection, two chunk-scope fields, one document with three chunks.
            collection = Collection(
                name=f"chunkmeta-{uuid.uuid4().hex[:8]}",
                supported_formats=["pdf"],
                max_file_size_bytes=1,
            )
            session.add(collection)
            await session.flush()
            fields = {
                name: MetadataField(
                    collection_id=collection.id,
                    field_name=name,
                    field_type=FieldType.STRING,
                    origin=FieldOrigin.GENERATED,
                    scope=FieldScope.CHUNK,
                )
                for name in ("summary", "label")
            }
            session.add_all(fields.values())
            document = Document(
                collection_id=collection.id,
                source_hash=f"h-{uuid.uuid4().hex}",
                filename="d.pdf",
                format="pdf",
                mime_type="application/pdf",
                file_size=1,
                source_kind=SourceKind.DIGITAL_BORN,
                status=DocumentStatus.DONE,
                pipeline_version="v1",
            )
            session.add(document)
            await session.flush()
            chunks = [_chunk(document.id, index) for index in range(3)]
            session.add_all(chunks)
            await session.flush()
            for chunk, summary in zip(chunks[:2], ("s0", "s1"), strict=True):
                session.add(
                    ChunkMetadata(chunk_id=chunk.id, field_id=fields["summary"].id, value=summary)
                )
            session.add(
                ChunkMetadata(chunk_id=chunks[0].id, field_id=fields["label"].id, value="L")
            )
            # Read the ids BEFORE commit expires the ORM rows (a lazy reload would need a greenlet).
            ids = [chunk.id for chunk in chunks]
            await session.commit()

        # 2. Read "summary" for chunks 1 and 2: chunk 2 has none, "label" is never read.
        async with AsyncSession(engine) as session:
            values = await ChunkApi.get_metadata_for_chunks(session, ids[1:], ["summary"])
            both = await ChunkApi.get_metadata_for_chunks(session, ids, ["summary", "label"])
            nothing = await ChunkApi.get_metadata_for_chunks(session, ids, [])

        assert values == {ids[1]: {"summary": "s1"}}
        assert both == {ids[0]: {"summary": "s0", "label": "L"}, ids[1]: {"summary": "s1"}}
        assert nothing == {}
    finally:
        await engine.dispose()
