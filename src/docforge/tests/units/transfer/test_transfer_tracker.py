# ====== Code Summary ======
# TransferTrackerFacade — every lifecycle write is a CONDITIONAL transition (TransferLifecycleApi):
#
#   * the claim takes only a PENDING row, the progress/attach/artifact/done writes only a RUNNING one,
#     and a failure only an open (PENDING or RUNNING) one — each reports whether it took;
#   * ``mark_done`` stamps the new collection's id AND name, and leaves unset fields out of the write;
#   * ``mark_failed`` can add that the import kept the incomplete collection it created;
#   * ``reap_stale`` hands the single-statement reap its horizon and returns, per reaped row, the
#     incomplete collection an IMPORT left (never an export's source);
#   * the statements themselves: each transition gates on the row's status in its WHERE and RETURNs,
#     and the reap gates on RUNNING plus the frozen updated_at (real-Postgres races: tests/db).
# Postgres is mocked (the same session-yielding stub the other facade tests use).

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from shared_libs.services.db.facades import TransferTrackerFacade
from shared_libs.services.db.facades import transfer_tracker_facade as facade_module
from shared_libs.services.db.postgresql.apis import TransferLifecycleApi
from shared_libs.services.db.postgresql.tables import TransferKind, TransferStatus

PENDING, RUNNING = TransferStatus.PENDING, TransferStatus.RUNNING


def _postgres_yielding(session: MagicMock) -> MagicMock:
    """A postgres mock whose session() is an async context manager yielding ``session``."""

    @asynccontextmanager
    async def _session():
        yield session

    postgres = MagicMock()
    postgres.session = _session
    return postgres


def _facade(monkeypatch, *, took: bool = True) -> tuple[TransferTrackerFacade, AsyncMock]:
    """A tracker whose conditional transition is stubbed to report ``took``."""
    transition = AsyncMock(return_value=took)
    monkeypatch.setattr(facade_module.TransferLifecycleApi, "transition", transition)
    return TransferTrackerFacade(_postgres_yielding(MagicMock())), transition


@pytest.mark.parametrize(
    ("call", "allowed"),
    [
        (lambda f, t: f.mark_running(t, datetime.now(UTC)), (PENDING,)),
        (lambda f, t: f.attach_collection(t, uuid.uuid4()), (RUNNING,)),
        (lambda f, t: f.mark_done(t, datetime.now(UTC)), (RUNNING,)),
        (lambda f, t: f.mark_failed(t, "boom", datetime.now(UTC)), (PENDING, RUNNING)),
        (
            lambda f, t: f.set_artifact(
                t, s3_key="k", size_bytes=1, format_version=1, dense_dim=4, counts={}
            ),
            (RUNNING,),
        ),
    ],
)
async def test_each_transition_is_conditional_and_reports_whether_it_took(
    monkeypatch, call, allowed
) -> None:
    facade, transition = _facade(monkeypatch, took=False)
    transfer_id = uuid.uuid4()

    took = await call(facade, transfer_id)

    assert took is False
    assert transition.await_args.args[1] == transfer_id
    assert tuple(transition.await_args.args[2]) == allowed


async def test_mark_done_stamps_collection_id_and_name(monkeypatch) -> None:
    facade, transition = _facade(monkeypatch)
    transfer_id, collection_id = uuid.uuid4(), uuid.uuid4()

    took = await facade.mark_done(
        transfer_id,
        datetime.now(UTC),
        collection_id=collection_id,
        collection_name="DemoCollection (imported)",
        counts={"documents": 2},
    )

    assert took is True
    values = transition.await_args.kwargs
    assert values["status"] == TransferStatus.DONE
    assert values["progress"] == 100
    assert values["collection_id"] == collection_id
    assert values["collection_name"] == "DemoCollection (imported)"


async def test_mark_done_leaves_unset_fields_out_of_the_write(monkeypatch) -> None:
    facade, transition = _facade(monkeypatch)

    await facade.mark_done(uuid.uuid4(), datetime.now(UTC))

    assert set(transition.await_args.kwargs) == {"status", "progress", "finished_at"}


async def test_attach_collection_records_the_new_collection_only(monkeypatch) -> None:
    facade, transition = _facade(monkeypatch)
    collection_id = uuid.uuid4()

    await facade.attach_collection(uuid.uuid4(), collection_id)

    # Only the id is written: the status stays RUNNING, nothing terminal is stamped.
    assert transition.await_args.kwargs == {"collection_id": collection_id}


async def test_mark_collection_kept_rewrites_only_a_failed_row(monkeypatch) -> None:
    facade, transition = _facade(monkeypatch)

    await facade.mark_collection_kept(uuid.uuid4())

    assert tuple(transition.await_args.args[2]) == (TransferStatus.FAILED,)
    assert transition.await_args.kwargs["error"] == facade_module.KEPT_COLLECTION_MESSAGE


@pytest.mark.parametrize("kept", [False, True])
async def test_mark_failed_says_whether_the_collection_was_kept(monkeypatch, kept) -> None:
    facade, transition = _facade(monkeypatch)

    await facade.mark_failed(
        uuid.uuid4(), "import interrupted (cancelled)", datetime.now(UTC), collection_kept=kept
    )

    error = transition.await_args.kwargs["error"]
    assert error.startswith("import interrupted (cancelled)")
    assert ("incomplete-import" in error) is kept


async def test_reap_stale_names_the_collection_a_reaped_import_left_behind(monkeypatch) -> None:
    # Only an IMPORT's recorded collection is half-built; an export's is its intact source.
    half_built, source, claimed = uuid.uuid4(), uuid.uuid4(), datetime.now(UTC)
    rows = [
        SimpleNamespace(
            id=uuid.uuid4(), kind=TransferKind.IMPORT, collection_id=half_built, started_at=claimed
        ),
        SimpleNamespace(
            id=uuid.uuid4(), kind=TransferKind.EXPORT, collection_id=source, started_at=claimed
        ),
    ]
    reap = AsyncMock(return_value=rows)
    monkeypatch.setattr(facade_module.TransferLifecycleApi, "reap_stale", reap)
    facade = TransferTrackerFacade(_postgres_yielding(MagicMock()))

    reaped = await facade.reap_stale(10800)

    assert reap.await_args.args[1] == 10800
    assert "reaped" in reap.await_args.args[2]
    assert [transfer.transfer_id for transfer in reaped] == [rows[0].id, rows[1].id]
    assert [transfer.incomplete_collection_id for transfer in reaped] == [half_built, None]


async def test_reap_stale_is_a_noop_when_nothing_is_stale(monkeypatch) -> None:
    monkeypatch.setattr(
        facade_module.TransferLifecycleApi, "reap_stale", AsyncMock(return_value=[])
    )
    facade = TransferTrackerFacade(_postgres_yielding(MagicMock()))

    assert await facade.reap_stale(10800) == []


def _session_recording() -> MagicMock:
    result = MagicMock()
    result.first.return_value = None
    result.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


async def test_transition_statement_gates_on_status_and_returns() -> None:
    session = _session_recording()

    took = await TransferLifecycleApi.transition(
        session, uuid.uuid4(), (RUNNING,), status=TransferStatus.DONE
    )

    assert took is False  # no row returned: refused
    sql = str(session.execute.await_args.args[0]).lower()
    assert sql.startswith("update collection_transfer")
    where = sql.split("where", 1)[1]
    assert "status in" in where and "returning" in where


async def test_reap_statement_gates_on_running_and_frozen_updated_at() -> None:
    """The staleness discrimination is the WHERE of ONE update: only RUNNING rows whose updated_at
    froze past the horizon match, and the reaped rows come back through RETURNING."""
    session = _session_recording()

    await TransferLifecycleApi.reap_stale(session, 10800, "reaped", datetime.now(UTC))

    sql = str(session.execute.await_args.args[0]).lower()
    assert sql.startswith("update collection_transfer")
    where = sql.split("where", 1)[1]
    assert "status" in where and "updated_at" in where
    assert "returning" in where and "collection_id" in where
