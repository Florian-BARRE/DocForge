# ====== Code Summary ======
# CollectionTransferFacade.remove_tag — a DONE import clears the ``incomplete-import`` tag its
# collection was created with: only that tag goes (the user's tags stay, in order), and a collection
# already without it, or gone, is left alone. Postgres and CollectionApi are mocked.

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from shared_libs.services.db.facades import CollectionTransferFacade
from shared_libs.services.db.facades import transfer_facade as facade_module


def _facade(monkeypatch, collection) -> tuple[CollectionTransferFacade, AsyncMock]:
    @asynccontextmanager
    async def _session():
        yield MagicMock()

    postgres = MagicMock()
    postgres.session = _session
    monkeypatch.setattr(facade_module.CollectionApi, "get", AsyncMock(return_value=collection))
    update = AsyncMock()
    monkeypatch.setattr(facade_module.CollectionApi, "update", update)
    return CollectionTransferFacade(postgres, MagicMock(), MagicMock()), update


async def test_remove_tag_drops_only_that_tag(monkeypatch) -> None:
    collection = SimpleNamespace(tags=["finance", "incomplete-import", "q3"])
    facade, update = _facade(monkeypatch, collection)
    collection_id = uuid.uuid4()

    await facade.remove_tag(collection_id, "incomplete-import")

    assert update.await_args.args[1] == collection_id
    assert update.await_args.kwargs == {"tags": ["finance", "q3"]}


@pytest.mark.parametrize("collection", [None, SimpleNamespace(tags=["finance"])])
async def test_remove_tag_leaves_a_collection_without_it_alone(monkeypatch, collection) -> None:
    facade, update = _facade(monkeypatch, collection)

    await facade.remove_tag(uuid.uuid4(), "incomplete-import")

    update.assert_not_awaited()
