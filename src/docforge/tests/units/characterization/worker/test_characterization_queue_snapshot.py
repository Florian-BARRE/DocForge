# ====== Code Summary ======
# CHARACTERIZATION of the contract between the API's enqueue side and the worker's lost-queued reaper
# pass. The reaper's ArqQueueSnapshot recognises a tracked job by its task name and the row id it
# carries as its SECOND positional argument; QueueClient decides both. Every ``enqueue_*`` method is
# called through the real QueueClient over fakeredis with distinct ids, and the snapshot must carry
# exactly the row ids of the tracked tasks: a renamed task, or a row id moved to a kwarg or to
# ``_job_id``, fails here instead of making the reaper fail every queued job. Every JobKind must also
# have its tracked task (a new kind of job row would otherwise always look lost).

# ====== Third-Party Library Imports ======
import fakeredis
import pytest
from arq.connections import ArqRedis
from characterization_worker_app_loader import WorkerAppLoader

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import JobKind

# One call per enqueue method, each with its own ids; the tracked ones name their job-row id.
_CALLS = {
    "enqueue_backfill": lambda client: client.enqueue_backfill("backfill-coll"),
    "enqueue_document_metadata_sync": lambda client: client.enqueue_document_metadata_sync(
        "meta-doc", "row-metadata-sync"
    ),
    "enqueue_export": lambda client: client.enqueue_export("export-coll", "export-transfer"),
    "enqueue_import": lambda client: client.enqueue_import("b.zip", "import-transfer", None, None),
    "enqueue_ingest": lambda client: client.enqueue_ingest("ingest-doc", "row-ingest"),
    "enqueue_preview": lambda client: client.enqueue_preview(
        "preview-1", "preview-coll", None, b"x", {}, "f.pdf", None, None
    ),
    "enqueue_rebuild_index": lambda client: client.enqueue_rebuild_index(
        "rebuild-coll", "row-rebuild"
    ),
}
_TRACKED_ROW_IDS = {"row-ingest", "row-metadata-sync", "row-rebuild"}


@pytest.fixture
def queue_snapshot(worker_jobs_package):
    """The worker's queue_snapshot module (imported under the fake backend.context)."""
    import jobs.queue_snapshot as module  # noqa: PLC0415

    return module


async def test_the_snapshot_carries_exactly_the_tracked_row_ids_the_client_enqueues(
    queue_snapshot,
) -> None:
    queue_client_class = WorkerAppLoader.load_queue_client()
    fake = fakeredis.FakeAsyncRedis()
    client = queue_client_class("redis://localhost:6379", job_expires_seconds=1209600)
    client._pool = ArqRedis(connection_pool=fake.connection_pool)
    try:
        # Every enqueue method is exercised (a new one must be added here on purpose).
        assert sorted(n for n in dir(client) if n.startswith("enqueue_")) == sorted(_CALLS)
        for call in _CALLS.values():
            await call(client)

        carried = await queue_snapshot.ArqQueueSnapshot(client._pool, 1000).tracked_job_ids()
    finally:
        await fake.aclose()

    assert carried == _TRACKED_ROW_IDS


def test_every_job_kind_has_its_tracked_task(queue_snapshot) -> None:
    assert set(queue_snapshot.TRACKED_TASKS) == set(JobKind)
