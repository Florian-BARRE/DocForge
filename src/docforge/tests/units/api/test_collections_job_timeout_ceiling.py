# ====== Code Summary ======
# A collection's job_timeout_seconds is bounded by the worker's job-timeout ceiling
# (WORKER_JOB_TIMEOUT_MAX_SECONDS, read by the API from the same environment): create and PATCH
# (dry_run included) refuse a value above it with a 422 that names the ceiling, BEFORE any store read;
# the contract schema the UI form renders carries the ceiling as the field's maximum. Before this
# guard such a value was stored and every job of the collection then failed at start.

# ====== Standard Library Imports ======
import uuid
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest
from fastapi import HTTPException

# ====== Internal Project Imports ======
from backend.context import CONTEXT
from backend.routers.collections.job_timeout_guard import JobTimeoutGuard

_CEILING = 7200.0


@pytest.fixture(autouse=True)
def _ceiling(fastapi_app, monkeypatch):
    """Pin the ceiling for every test, independent of the ambient environment."""
    monkeypatch.setattr(CONTEXT.route_settings.collections, "job_timeout_max_seconds", _CEILING)


@pytest.fixture
def store(monkeypatch) -> AsyncMock:
    """A collections store that must never be reached: the guard runs before any read."""
    collections = AsyncMock()
    monkeypatch.setattr(CONTEXT.database, "collections", collections)
    return collections


def _create_body(job_timeout_seconds: float) -> dict:
    return {
        "name": "c1",
        "supported_formats": ["pdf"],
        "max_file_size_bytes": 1_000_000,
        "job_timeout_seconds": job_timeout_seconds,
    }


def test_create_above_the_ceiling_is_422_naming_it(client, store) -> None:
    response = client.post("/api/v1/collections", json=_create_body(14400))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert "7200" in detail and "WORKER_JOB_TIMEOUT_MAX_SECONDS" in detail
    store.create.assert_not_called()


@pytest.mark.parametrize("dry_run", [True, False])
def test_patch_above_the_ceiling_is_422_before_any_read(client, store, dry_run) -> None:
    response = client.patch(
        f"/api/v1/collections/{uuid.uuid4()}",
        json={"job_timeout_seconds": 14400, "dry_run": dry_run},
    )

    assert response.status_code == 422, response.text
    assert "7200" in response.json()["detail"]
    store.get.assert_not_called()


def test_patch_at_the_ceiling_passes_the_guard(client, store) -> None:
    """The ceiling itself is allowed: the request goes on to the store (here: an unknown id → 404)."""
    store.get.return_value = None

    response = client.patch(
        f"/api/v1/collections/{uuid.uuid4()}",
        json={"job_timeout_seconds": _CEILING, "dry_run": True},
    )

    assert response.status_code == 404, response.text
    store.get.assert_awaited_once()


def test_guard_accepts_none_and_values_up_to_the_ceiling() -> None:
    JobTimeoutGuard.assert_within(None, _CEILING)
    JobTimeoutGuard.assert_within(_CEILING, _CEILING)
    with pytest.raises(HTTPException) as raised:
        JobTimeoutGuard.assert_within(_CEILING + 1, _CEILING)
    assert raised.value.status_code == 422


def test_contract_schema_carries_the_ceiling_as_maximum(client) -> None:
    response = client.get("/api/v1/collections/contract-schema")

    assert response.status_code == 200, response.text
    prop = response.json()["config_schema"]["properties"]["job_timeout_seconds"]
    assert prop["maximum"] == _CEILING
    numeric = [branch for branch in prop.get("anyOf", []) if branch.get("type") == "number"]
    assert all(branch["maximum"] == _CEILING for branch in numeric)


def test_annotate_never_mutates_the_source_schema() -> None:
    source = {
        "properties": {"job_timeout_seconds": {"anyOf": [{"type": "number"}, {"type": "null"}]}}
    }

    annotated = JobTimeoutGuard.annotate(source, _CEILING)

    assert "maximum" not in source["properties"]["job_timeout_seconds"]
    assert annotated["properties"]["job_timeout_seconds"]["maximum"] == _CEILING


def test_the_guard_is_static_only() -> None:
    with pytest.raises(TypeError):
        JobTimeoutGuard()
