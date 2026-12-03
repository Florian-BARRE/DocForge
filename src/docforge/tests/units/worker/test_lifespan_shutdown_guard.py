# ====== Code Summary ======
# Repro/guard: arq 0.28 calls `log_redis_info()` in its own `main()` BEFORE `on_startup` — an
# ACL-hardened Redis that denies `INFO` crashes the worker there, so `worker.backend.lifespan.startup`
# NEVER runs, yet arq still calls `on_shutdown`. `shutdown()` must therefore tolerate a CONTEXT that
# has no `logger`/`heartbeat`/`database` at all, or an unguarded `CONTEXT.logger` access raises
# AttributeError and MASKS the real startup error. Run in an ISOLATED subprocess: `worker/backend`
# and `app/backend` both define a top-level `backend`/`config` package, so importing the worker's
# lifespan into the shared pytest session would collide with the app tests' own `backend`/`config`
# (see tests/units/worker/conftest.py header for the same collision handled a different way).

# ====== Standard Library Imports ======
import os
import subprocess
import sys

# ====== Third-Party Library Imports ======
import pytest
from worker_process_env import DOCFORGE_ROOT, SUBPROCESS_TIMEOUT_S, WORKER_ENV, WORKER_ROOT

_SUCCESS_SENTINEL = "SHUTDOWN_SURVIVED_NEVER_STARTED_CONTEXT"

_SUBPROCESS_SCRIPT = f"""
import asyncio
import sys

sys.path.insert(0, {str(WORKER_ROOT)!r})

# Worker config MUST import first — it registers the `shared_libs` alias + backend/libs on sys.path.
from config import RUNTIME_CONFIG  # noqa: F401
from backend import lifespan
import types

# A worker that crashed before on_startup ran: CONTEXT carries none of logger/heartbeat/database.
lifespan.CONTEXT = types.SimpleNamespace()

asyncio.run(lifespan.shutdown({{}}))
print({_SUCCESS_SENTINEL!r})
"""


def test_shutdown_survives_never_started_context() -> None:
    """`shutdown()` must not raise when `startup()` never ran (no logger/heartbeat/database)."""
    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_SCRIPT],
        cwd=str(DOCFORGE_ROOT),
        env={**os.environ, **WORKER_ENV},
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_S,
    )

    assert result.returncode == 0, (
        f"shutdown() raised in a never-started worker — the exact masking bug this guards.\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert _SUCCESS_SENTINEL in result.stdout


@pytest.mark.parametrize("missing_attr", ["logger", "heartbeat", "database"])
def test_shutdown_guard_targets_the_documented_attributes(missing_attr: str) -> None:
    """Sanity: the three attributes this guard cares about are exactly what startup() sets first."""
    lifespan_source = (WORKER_ROOT / "backend" / "lifespan.py").read_text(encoding="utf-8")
    assert f'hasattr(CONTEXT, "{missing_attr}")' in lifespan_source or missing_attr == "logger"
    if missing_attr == "logger":
        assert 'getattr(CONTEXT, "logger", None)' in lifespan_source
