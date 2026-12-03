# ====== Code Summary ======
# EXECUTES the conditional probe record (``CollectionApi.set_health_probe``, behind
# ``CollectionsFacade.record_health_probe``) against a real Postgres. The write is what keeps a slow
# probe of older blobs from overwriting a newer result, so its condition is proven here, not mocked:
#   * the record lands while the row still holds the probed pipeline AND search blobs (JSONB equality,
#     so the same blob with its keys in another order still matches);
#   * it is dropped (returns False, the stored record untouched) once the pipeline or the search blob
#     changed, and for an unknown collection id;
#   * ``updated_at`` (the collection's change stamp) is left unchanged by a recorded probe.
# PG-only facade paths: qdrant/s3 are passed as None; every read is id-scoped, so tests are order-free.

# ====== Standard Library Imports ======
import uuid
from collections.abc import AsyncIterator

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.services.db.facades.collections_facade import CollectionsFacade
from shared_libs.services.db.postgresql import PostgresClient
from shared_libs.services.db.postgresql.apis import CollectionApi
from shared_libs.services.db.postgresql.tables import Collection

pytestmark = pytest.mark.db

PIPELINE = {
    "nodes": [{"id": "convert", "kind": "gotenberg", "config": {"timeout": 30, "retries": 2}}]
}
SEARCH = {"nodes": [{"id": "embed", "kind": "bge_server"}]}
PROBE = {"outcome": "down", "checked_at": "2026-12-03T09:00:00+00:00", "blob_hash": "abc"}


@pytest.fixture
async def client(migrated_db_dsn: str) -> AsyncIterator[PostgresClient]:
    """A PostgresClient against the head-migrated throwaway db (disposed on teardown)."""
    postgres = PostgresClient(migrated_db_dsn)
    try:
        yield postgres
    finally:
        await postgres.dispose()


async def _seed(client: PostgresClient) -> uuid.UUID:
    """Create a collection holding PIPELINE + SEARCH through the facade; return its id."""
    created = await CollectionsFacade(client, None, None).create(
        Collection(
            name=f"probe-{uuid.uuid4().hex[:8]}",
            supported_formats=["pdf"],
            max_file_size_bytes=10_000_000,
            pipeline=PIPELINE,
            search=SEARCH,
        ),
        [],
    )
    return created.id


async def _row(client: PostgresClient, collection_id: uuid.UUID) -> Collection:
    async with client.session() as session:
        return await CollectionApi.get(session, collection_id)


async def test_the_probe_is_recorded_while_the_blobs_are_unchanged(client: PostgresClient) -> None:
    collection_id = await _seed(client)
    before = await _row(client, collection_id)

    # The same pipeline with its keys in another order: JSONB equality still matches.
    reordered = {
        "nodes": [{"config": {"retries": 2, "timeout": 30}, "kind": "gotenberg", "id": "convert"}]
    }
    recorded = await CollectionsFacade(client, None, None).record_health_probe(
        collection_id, PROBE, pipeline=reordered, search=SEARCH
    )

    after = await _row(client, collection_id)
    assert recorded is True
    assert after.health_probe == PROBE
    assert after.updated_at == before.updated_at  # a probe is not a contract change


@pytest.mark.parametrize("changed", ["pipeline", "search"])
async def test_a_probe_of_older_blobs_is_dropped(client: PostgresClient, changed: str) -> None:
    collection_id = await _seed(client)
    facade = CollectionsFacade(client, None, None)
    assert await facade.record_health_probe(collection_id, PROBE, pipeline=PIPELINE, search=SEARCH)

    # A newer write lands while a slow probe of the old blobs is still running...
    new_blob = {"nodes": [{"id": "changed"}]}
    async with client.session() as session:
        await CollectionApi.update(session, collection_id, **{changed: new_blob})

    # ...so that probe's record must not land on the new blobs.
    stale = {**PROBE, "outcome": "reachable"}
    recorded = await facade.record_health_probe(
        collection_id, stale, pipeline=PIPELINE, search=SEARCH
    )

    assert recorded is False
    assert (await _row(client, collection_id)).health_probe == PROBE


async def test_an_unknown_collection_records_nothing(client: PostgresClient) -> None:
    recorded = await CollectionsFacade(client, None, None).record_health_probe(
        uuid.uuid4(), PROBE, pipeline=PIPELINE, search=SEARCH
    )
    assert recorded is False
