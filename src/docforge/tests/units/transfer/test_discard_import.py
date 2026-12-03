# ====== Code Summary ======
# CollectionTransferFacade.discard_import — the one rule both the worker and the reaper apply to the
# collection of an import that did not finish: roll it back when nobody else wrote to it, keep it
# (logged, never deleted) when someone did since the import was claimed. Postgres and the
# collection deleter are mocked; the activity probe's SQL runs in tests/db.

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from shared_libs.services.db.facades import CollectionTransferFacade
from shared_libs.services.db.facades import transfer_facade as facade_module


def _facade(monkeypatch, *, written: bool) -> tuple[CollectionTransferFacade, AsyncMock, AsyncMock]:
    @asynccontextmanager
    async def _session():
        yield MagicMock()

    postgres = MagicMock()
    postgres.session = _session
    probe = AsyncMock(return_value=written)
    monkeypatch.setattr(facade_module.TransferLifecycleApi, "collection_written_since", probe)
    facade = CollectionTransferFacade(postgres, MagicMock(), MagicMock())
    rollback = AsyncMock()
    monkeypatch.setattr(facade, "rollback_collection", rollback)
    return facade, probe, rollback


@pytest.mark.parametrize(("written", "rolled_back"), [(False, True), (True, False)])
async def test_discard_import_rolls_back_only_an_untouched_collection(
    monkeypatch, written, rolled_back
) -> None:
    facade, probe, rollback = _facade(monkeypatch, written=written)
    collection_id, since = uuid.uuid4(), datetime.now(UTC)

    result = await facade.discard_import(collection_id, since)

    assert result is rolled_back
    assert probe.await_args.args[1:] == (collection_id, since)
    assert rollback.await_count == (1 if rolled_back else 0)
