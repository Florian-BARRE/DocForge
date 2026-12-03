# ====== Code Summary ======
# QueueClient.enqueue_ingest — the queued message is IDS ONLY. arq has no per-message job timeout
# (``enqueue_job`` accepts only ``_job_id``/``_queue_name``/``_defer_*``/``_expires``), so a budget is
# NEVER passed to it — passing an unknown ``_job_timeout`` kwarg would land as a task arg and crash
# ``ingest_document``. The per-collection budget is applied by the WORKER (it reads
# ``collection.job_timeout_seconds`` and hands it to the engine). The lazy pool carries the configured
# message expiry (arq's 24h default would drop a deep backlog unrun). The pool is faked, so no Redis
# is touched.

from unittest.mock import AsyncMock

from backend.utils.queue import QueueClient


def _queue_with_fake_pool(fastapi_app) -> tuple:
    """A QueueClient whose lazy pool is pre-seeded with an AsyncMock, so enqueue_job is captured.

    Depends on ``fastapi_app`` only to guarantee the APP's ``backend`` package is the one on
    sys.path (the worker suite can otherwise register a competing ``backend`` — see worker conftest).
    """

    client = QueueClient("redis://localhost:6379", job_expires_seconds=86400)
    pool = AsyncMock()
    client._pool = pool  # skip the lazy create_pool — the pool is a mock
    return client, pool


async def test_enqueue_ingest_message_is_ids_only(fastapi_app) -> None:
    client, pool = _queue_with_fake_pool(fastapi_app)

    await client.enqueue_ingest("doc-1", "job-1")

    # IDS ONLY plus the ``force`` task flag (a NORMAL task kwarg ingest_document declares, NOT an arq
    # control kwarg): no _job_timeout or any other _-prefixed control kwarg — arq has no per-message
    # timeout, and an unknown control kwarg would be serialized as a task arg and blow up dispatch.
    pool.enqueue_job.assert_awaited_once_with("ingest_document", "doc-1", "job-1", force=False)


async def test_enqueue_ingest_never_passes_a_timeout_kwarg(fastapi_app) -> None:
    client, pool = _queue_with_fake_pool(fastapi_app)

    await client.enqueue_ingest("doc-1", "job-1")

    _, kwargs = pool.enqueue_job.await_args
    # Only ``force`` (a declared task kwarg) rides — never an arq CONTROL kwarg like _job_timeout.
    assert kwargs == {"force": False}, "enqueue_ingest must pass no arq control kwargs"
    assert not any(key.startswith("_") for key in kwargs), "no reserved arq control kwarg"


async def test_pool_carries_the_configured_message_expiry(fastapi_app, monkeypatch) -> None:
    # arq drops a queued message unrun after expires_extra_ms (its own default: 24h, shorter than a
    # deep backlog drains): the pool must be created with the configured expiry, not arq's default.
    import backend.utils.queue as queue_module  # noqa: PLC0415

    created = AsyncMock(return_value=AsyncMock())
    monkeypatch.setattr(queue_module, "create_pool", created)
    client = QueueClient("redis://localhost:6379", job_expires_seconds=1209600)

    await client.enqueue_ingest("doc-1", "job-1")

    assert created.await_args.kwargs["expires_extra_ms"] == 1209600 * 1000


async def test_tracked_messages_get_the_long_expiry_and_previews_24h(
    fastapi_app, monkeypatch
) -> None:
    # A preview message carries the uploaded bytes and Redis runs without eviction: only the tracked
    # jobs (whose rows the reaper watches) may wait 14 days; a preview keeps arq's 24h.
    import fakeredis  # noqa: PLC0415
    from arq.connections import ArqRedis  # noqa: PLC0415
    from arq.constants import job_key_prefix  # noqa: PLC0415

    import backend.utils.queue as queue_module  # noqa: PLC0415

    fake = fakeredis.FakeAsyncRedis()

    async def _create_pool(_settings, *, expires_extra_ms):
        return ArqRedis(connection_pool=fake.connection_pool, expires_extra_ms=expires_extra_ms)

    monkeypatch.setattr(queue_module, "create_pool", _create_pool)
    client = QueueClient("redis://localhost:6379", job_expires_seconds=1209600)
    try:
        await client.enqueue_ingest("doc-1", "job-1")
        await client.enqueue_preview("preview-1", "coll-1", None, b"x", {}, "f.pdf", None, None)
        ttls = {}
        async for key in fake.scan_iter(job_key_prefix + "*"):
            ttls[key.decode()] = await fake.pttl(key)
    finally:
        await fake.aclose()

    day_ms = 86_400_000
    preview_ttl = ttls.pop(job_key_prefix + "preview-1")
    (ingest_ttl,) = ttls.values()
    assert 13 * day_ms < ingest_ttl <= 14 * day_ms
    assert 0 < preview_ttl <= day_ms
