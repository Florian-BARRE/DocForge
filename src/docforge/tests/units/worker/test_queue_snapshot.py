# ====== Code Summary ======
# ArqQueueSnapshot — the bounded read of the arq queue behind the lost-queued reaper pass: a large
# definition (a preview carrying uploaded bytes) is sized with STRLEN and never fetched, the tracked
# row ids are still carried, and a queue past the scan cap is not read at all. fakeredis, no network.

# ====== Standard Library Imports ======
import uuid

# ====== Third-Party Library Imports ======
import fakeredis
import pytest
from arq.connections import ArqRedis
from arq.constants import default_queue_name, job_key_prefix
from arq.jobs import serialize_job


@pytest.fixture
def snapshot_class(worker_jobs_modules):
    """The ArqQueueSnapshot class (imported once the worker jobs package is importable)."""
    import jobs.queue_snapshot as module  # noqa: PLC0415

    return module.ArqQueueSnapshot


async def _redis_with(messages: dict[str, bytes]) -> ArqRedis:
    redis = ArqRedis(connection_pool=fakeredis.FakeAsyncRedis().connection_pool)
    for member, payload in messages.items():
        await redis.zadd(default_queue_name, {member: 0})
        await redis.set(job_key_prefix + member, payload)
    return redis


async def test_a_large_definition_is_never_fetched(snapshot_class, monkeypatch) -> None:
    row = str(uuid.uuid4())
    preview = serialize_job("preview_pipeline", ("p", "c", None, b"x" * 1_048_576), {}, 1, 0)
    redis = await _redis_with(
        {"tracked": serialize_job("ingest_document", ("doc-1", row), {}, 1, 0), "big": preview}
    )
    fetched: list[str] = []
    real_mget = redis.mget

    async def _spy_mget(keys):
        fetched.extend(keys)
        return await real_mget(keys)

    monkeypatch.setattr(redis, "mget", _spy_mget)

    carried = await snapshot_class(redis, max_scan=1000).tracked_job_ids()

    assert carried == {row}
    assert fetched == [job_key_prefix + "tracked"]


async def test_a_queue_past_the_cap_is_not_read(snapshot_class) -> None:
    redis = await _redis_with(
        {f"m{i}": serialize_job("ingest_document", ("d", str(i)), {}, 1, 0) for i in range(3)}
    )

    assert await snapshot_class(redis, max_scan=2).tracked_job_ids() is None
