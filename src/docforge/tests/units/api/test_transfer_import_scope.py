# ====== Code Summary ======
# GET /transfers/{id} for an IMPORT: the import records the collection it is building on its row as
# soon as that collection exists (so a hard-killed import can be rolled back by the reaper). That id
# must stay invisible until the import is DONE — not served, and not used for scope, so a list-scoped
# key (not yet granted the new collection) keeps polling its import as before — and a done import
# serves it and is scoped by it, as always.

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.context import CONTEXT
from backend.libs.auth.principal import AuthPrincipal
from backend.routers.transfers.router import download_transfer, get_transfer
from shared_libs.services.db.postgresql.tables import TransferKind, TransferStatus

OTHER_COLLECTION = "33333333-3333-3333-3333-333333333333"


def _scoped_elsewhere() -> AuthPrincipal:
    """A key scoped to another collection (the one importing has not been granted the new one)."""
    key = SimpleNamespace(
        permissions={"capabilities": ["read", "create"], "collections": [OTHER_COLLECTION]},
        revoked_at=None,
        user_id="user-1",
    )
    return AuthPrincipal(user=SimpleNamespace(is_active=True), key=key, is_full_access=False)


def _import_row(status: TransferStatus) -> SimpleNamespace:
    """An IMPORT row that already carries the id of the collection it creates."""
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    return SimpleNamespace(
        id=uuid.uuid4(),
        kind=TransferKind.IMPORT,
        status=status,
        collection_id=uuid.uuid4(),
        collection_name=None,
        s3_key="collection-imports/x.dcexport",
        size_bytes=None,
        format_version=None,
        dense_dim=None,
        progress=10,
        stage="restore",
        counts=None,
        error=None,
        expires_at=None,
        started_at=now,
        finished_at=None,
        created_at=now,
        updated_at=now,
    )


def _serve(monkeypatch, row) -> None:
    tracker = SimpleNamespace(get=AsyncMock(return_value=row))
    monkeypatch.setattr(CONTEXT, "database", SimpleNamespace(transfer_tracker=tracker))


@pytest.mark.parametrize("status", [TransferStatus.RUNNING, TransferStatus.FAILED])
async def test_unfinished_import_hides_its_collection_and_skips_scope(
    fastapi_app, monkeypatch, status
) -> None:
    row = _import_row(status)
    _serve(monkeypatch, row)

    result = await get_transfer(transfer_id=row.id, principal=_scoped_elsewhere())

    assert result.collection_id is None
    assert result.status == str(status)


async def test_done_import_serves_its_collection_and_is_scoped_by_it(
    fastapi_app, monkeypatch
) -> None:
    row = _import_row(TransferStatus.DONE)
    _serve(monkeypatch, row)

    with pytest.raises(HTTPException) as exc:
        await get_transfer(transfer_id=row.id, principal=_scoped_elsewhere())

    assert exc.value.status_code == 403


async def test_download_of_an_unfinished_import_is_404_not_403(fastapi_app, monkeypatch) -> None:
    row = _import_row(TransferStatus.RUNNING)
    _serve(monkeypatch, row)

    with pytest.raises(HTTPException) as exc:
        await download_transfer(transfer_id=row.id, principal=_scoped_elsewhere())

    assert exc.value.status_code == 404
