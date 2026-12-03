# ====== Code Summary ======
# CollectionsFacade config listeners — the hook the app's background health probe hangs on. A listener
# runs after every COMMITTED blob write (create, config update, a PATCH touching a blob), not after a
# PATCH that leaves the blobs alone nor after a write that failed, and a listener that raises never
# fails the write. Also pins the conditional probe record: the write goes through CollectionApi with
# the probed blobs as its condition. Stores are mocks; the session mirrors PostgresClient.session.

# ====== Standard Library Imports ======
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.services.db.facades import CollectionUpdateSpec
from shared_libs.services.db.facades import collections_facade as cf_module
from shared_libs.services.db.facades.collections_facade import CollectionsFacade

COLLECTION_ID = uuid.UUID("00000000-0000-4000-8000-0000000000c1")


class _Session:
    def __init__(self) -> None:
        self.committed = False

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        pass


def _facade() -> tuple[CollectionsFacade, _Session]:
    session = _Session()

    @asynccontextmanager
    async def _session():
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    postgres = MagicMock()
    postgres.session = _session
    return CollectionsFacade(postgres, MagicMock(), MagicMock()), session


def _listening(facade: CollectionsFacade, session: _Session) -> list[tuple[uuid.UUID, bool]]:
    """Register a listener recording (collection id, whether the write had committed)."""
    heard: list[tuple[uuid.UUID, bool]] = []
    facade.add_config_listener(lambda cid: heard.append((cid, session.committed)))
    return heard


async def test_create_notifies_after_the_write() -> None:
    facade, session = _facade()
    heard = _listening(facade, session)
    facade._creator.create = AsyncMock(return_value=SimpleNamespace(id=COLLECTION_ID))

    await facade.create(MagicMock(), [])

    assert heard == [(COLLECTION_ID, False)]  # the creator commits in its own session


async def test_update_config_notifies_after_the_commit(monkeypatch) -> None:
    facade, session = _facade()
    heard = _listening(facade, session)
    monkeypatch.setattr(cf_module.CollectionConfigWriter, "apply", AsyncMock())
    monkeypatch.setattr(
        cf_module.CollectionConfigWriter, "sync_needs_reindex", AsyncMock(return_value=True)
    )

    needs_reindex = await facade.update_config(COLLECTION_ID, pipeline={"nodes": []})

    assert needs_reindex is True
    assert heard == [(COLLECTION_ID, True)]


async def test_a_failed_update_config_notifies_nobody(monkeypatch) -> None:
    facade, session = _facade()
    heard = _listening(facade, session)
    monkeypatch.setattr(
        cf_module.CollectionConfigWriter, "apply", AsyncMock(side_effect=RuntimeError("conflict"))
    )

    with pytest.raises(RuntimeError):
        await facade.update_config(COLLECTION_ID, pipeline={"nodes": []})

    assert heard == []


@pytest.mark.parametrize(("config_touched", "expected"), [(True, 1), (False, 0)])
async def test_a_patch_notifies_only_when_it_touches_a_blob(config_touched, expected) -> None:
    facade, session = _facade()
    heard = _listening(facade, session)
    facade._updater.apply_update = AsyncMock(return_value=SimpleNamespace())

    await facade.apply_update(COLLECTION_ID, CollectionUpdateSpec(config_touched=config_touched))

    assert len(heard) == expected


async def test_a_raising_listener_never_fails_the_write(monkeypatch) -> None:
    facade, session = _facade()
    monkeypatch.setattr(cf_module.CollectionConfigWriter, "apply", AsyncMock())
    monkeypatch.setattr(
        cf_module.CollectionConfigWriter, "sync_needs_reindex", AsyncMock(return_value=False)
    )
    facade.add_config_listener(MagicMock(side_effect=RuntimeError("no running event loop")))
    after = _listening(facade, session)

    assert await facade.update_config(COLLECTION_ID, search={}) is False
    assert after == [(COLLECTION_ID, True)]  # later listeners still run


async def test_record_health_probe_is_conditional_on_the_probed_blobs(monkeypatch) -> None:
    facade, session = _facade()
    set_probe = AsyncMock(return_value=False)
    monkeypatch.setattr(cf_module.CollectionApi, "set_health_probe", set_probe)

    recorded = await facade.record_health_probe(
        COLLECTION_ID, {"outcome": "down"}, pipeline={"p": 1}, search={}
    )

    assert recorded is False
    set_probe.assert_awaited_once_with(
        session, COLLECTION_ID, {"outcome": "down"}, pipeline={"p": 1}, search={}
    )
