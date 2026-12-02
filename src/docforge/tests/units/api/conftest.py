# ====== Code Summary ======
# Boots the REAL FastAPI app (app/entrypoint.py) once per session, exactly like uvicorn would:
# ``entrypoint`` is imported (app/ is already on sys.path, registered by the root conftest at
# collection time) so its module-level ``app = _build_app()`` runs. Stores connect LAZILY
# (Database/QueueClient just hold their connection settings at construction), so the app boots
# and serves its design/stage surfaces with no compose stack running — routes that DO need a store
# (collections list, documents upload) are exercised only in tests/live.

# ====== Standard Library Imports ======
import importlib
from unittest.mock import AsyncMock

# ====== Third-Party Library Imports ======
import pytest
from fastapi.testclient import TestClient

# ====== Internal Project Imports ======
from backend.context import CONTEXT
from backend.libs.auth.dependency import _KEY_CACHE
from backend.libs.describe import DESCRIBE_CACHE
from backend.libs.index_rebuild import IndexRebuildGuards
from config import RUNTIME_CONFIG


@pytest.fixture(scope="session")
def fastapi_app():
    """Import and return the real FastAPI app instance, booted from app/entrypoint.py."""
    from entrypoint import app  # noqa: PLC0415 — the app is built on first use, never at collection

    return app


@pytest.fixture
def client(fastapi_app) -> TestClient:
    """A TestClient bound to the real app, one per test (cheap: no network I/O at construction)."""
    return TestClient(fastapi_app)


@pytest.fixture(autouse=True)
def _auth_off_by_default(fastapi_app, monkeypatch):
    """Force auth OFF for the whole unit suite, independent of the ambient services/.env.

    The app is auth-off by design in dev + tests; the authN middleware reads
    ``RUNTIME_CONFIG.AUTH_ENABLED`` per request, so a local ``.env`` that enables auth (for a live
    stack) would otherwise 401 every route test. Tests that DO exercise auth-on monkeypatch the flag
    back to True themselves (this runs first; their override wins and reverts cleanly).
    """

    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ENABLED", False)
    # Keep the "all-mocked" unit run HERMETIC: AuditMiddleware records one audit_log row per mutating
    # /api/v1 request via the UNMOCKED CONTEXT.database.audit.record, so with AUDIT_ENABLED at its
    # default (True) every mutating route test wrote a real row into (and leaked a connection to) the
    # dev Postgres whenever the stack happened to be up — invisibly (the write is swallowed when it is
    # down). Off here regardless of the ambient .env; test_audit.py flips it back on with mocks to
    # cover the audit path itself (its override runs after this and wins, reverting cleanly).
    monkeypatch.setattr(RUNTIME_CONFIG, "AUDIT_ENABLED", False)


@pytest.fixture(autouse=True)
def _clear_auth_key_cache(fastapi_app):
    """Reset the process-level authN key cache around every test.

    ``_KEY_CACHE`` in ``backend.libs.auth.dependency`` is a module singleton shared across the whole
    session. Every auth-on test presents the same bearer (``df_whatever``) → the same hash, so a
    resolution cached by one test would otherwise be served to the next (e.g. a root principal leaking
    into a test that expects a scoped-key 403). Clear before AND after to keep tests independent.
    """

    _KEY_CACHE.clear()
    yield
    _KEY_CACHE.clear()


@pytest.fixture(autouse=True)
def _clear_describe_cache(fastapi_app):
    """Reset the process-level describe-guide cache around every test (a module singleton keyed by
    collection id — tests reuse the same ids with different mocked schemas)."""

    DESCRIBE_CACHE.clear()
    yield
    DESCRIBE_CACHE.clear()


_REBUILD_GUARD_NAMES = (
    "assert_no_active_rebuild",
    "assert_index_aligned",
    "assert_chunk_vectors_declared",
)


@pytest.fixture(autouse=True)
def _rebuild_guards_idle(fastapi_app, monkeypatch, request):
    """Keep the rebuild_index pre-checks hermetic (they read Postgres/Qdrant through the real façade).

    A test exercising them requests ``real_rebuild_guards`` (the originals are left in place).
    """
    if "real_rebuild_guards" in request.fixturenames:
        return

    async def _idle(*args, **kwargs) -> None:
        return None

    for name in _REBUILD_GUARD_NAMES:
        monkeypatch.setattr(IndexRebuildGuards, name, staticmethod(_idle))


@pytest.fixture
def real_rebuild_guards() -> None:
    """Opt-out marker fixture: the rebuild_index pre-checks run for real (with mocked façades)."""
    return None


@pytest.fixture(autouse=True)
def _bulk_admission_idle(fastapi_app, monkeypatch):
    """Keep the bulk-reingest backpressure hermetic: an empty queue and no running job by default.

    The admission reads the live arq ZSET depth and the running jobs through the real clients; a test
    exercising a saturated queue overrides ``queue_depth`` / ``list_active`` itself.
    """

    monkeypatch.setattr(CONTEXT.queue, "queue_depth", AsyncMock(return_value=0))
    monkeypatch.setattr(CONTEXT.database.jobs, "list_active", AsyncMock(return_value=[]))


@pytest.fixture(autouse=True)
def _declared_vectors_hermetic(fastapi_app, monkeypatch, request):
    """Keep search's store reads hermetic: the declared-vectors read answers "unknown" (None).

    A target-less search consults the live Qdrant declaration (DefaultTargetCorrection, behind a
    process-wide TTL cache) — with the dev stack up that silently read the real store. A test that
    exercises declared vectors patches ``index_state.declared`` itself (its override runs after this).
    """

    # The package re-exports the APIRouter as `router`, shadowing the module: import it by path.
    search_router = importlib.import_module("backend.routers.search.router")
    index_state = getattr(CONTEXT.database, "index_state", None)
    if index_state is not None:
        monkeypatch.setattr(index_state, "declared", AsyncMock(return_value=None))
    search_router._DEFAULT_TARGETS._cache._entries.clear()
