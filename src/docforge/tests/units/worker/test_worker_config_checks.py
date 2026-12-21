# ====== Code Summary ======
# The worker's runtime config refuses an inconsistent configuration when it is imported
# (WorkerConfigChecks, called by worker/config/runtime_config.py right after the class reads the
# environment): a reaper threshold under a minute, a default job timeout above its ceiling, or a
# transfer-reap horizon below arq's job_timeout ceiling stops the import with a named ValueError. The
# rules are checked on the class directly, and the import-time refusal in an isolated interpreter
# (the worker's ``config`` collides with the app's in this session).

# ====== Standard Library Imports ======
import importlib.util
import os
import subprocess
import sys
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import pytest
from worker_process_env import DOCFORGE_ROOT, SUBPROCESS_TIMEOUT_S, WORKER_ENV, WORKER_ROOT

_CHECKS_PATH = WORKER_ROOT / "config" / "checks.py"
_SENTINEL = "WORKER_CONFIG="

# The defaults of the variables the rules read.
_DEFAULTS = {
    "WORKER_REAP_STALE_SECONDS": 1200,
    "WORKER_JOB_TIMEOUT_SECONDS": 1800.0,
    "WORKER_JOB_TIMEOUT_MAX_SECONDS": 7200.0,
    "WORKER_JOB_TIMEOUT_GRACE_SECONDS": 60.0,
    "WORKER_TRANSFER_REAP_STALE_SECONDS": 10800,
    "WORKER_QUOTA_MAX_STALLED_WAITS": 5,
    "WORKER_PARSE_RSS_MARGIN_MB": 2048,
}

_SUBPROCESS_SCRIPT = f"""
import sys

sys.path.insert(0, {str(WORKER_ROOT)!r})

from config import RUNTIME_CONFIG

print({_SENTINEL!r} + str(RUNTIME_CONFIG.WORKER_REAP_STALE_SECONDS))
"""


def _checks():
    """Load worker/config/checks.py by path (it imports nothing from the worker)."""
    spec = importlib.util.spec_from_file_location("worker_config_checks", _CHECKS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.WorkerConfigChecks


def _config(**overrides):
    return SimpleNamespace(**{**_DEFAULTS, **overrides})


def _import_worker_config(**overrides: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_SCRIPT],
        cwd=str(DOCFORGE_ROOT),
        env={**os.environ, **WORKER_ENV, **overrides},
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_S,
    )


def test_defaults_and_boundaries_are_accepted() -> None:
    checks = _checks()
    checks.validate(_config())
    checks.validate(_config(WORKER_REAP_STALE_SECONDS=60))
    checks.validate(_config(WORKER_JOB_TIMEOUT_SECONDS=7200.0))
    checks.validate(_config(WORKER_TRANSFER_REAP_STALE_SECONDS=7260))
    checks.validate(_config(WORKER_PARSE_RSS_MARGIN_MB=0))


@pytest.mark.parametrize(
    ("overrides", "named"),
    [
        ({"WORKER_REAP_STALE_SECONDS": 59}, "WORKER_REAP_STALE_SECONDS must be >= 60 seconds"),
        (
            {"WORKER_JOB_TIMEOUT_SECONDS": 7200.5},
            "WORKER_JOB_TIMEOUT_SECONDS must be <= WORKER_JOB_TIMEOUT_MAX_SECONDS",
        ),
        (
            {"WORKER_TRANSFER_REAP_STALE_SECONDS": 7259},
            "WORKER_TRANSFER_REAP_STALE_SECONDS must be >= the arq job_timeout ceiling",
        ),
        ({"WORKER_QUOTA_MAX_STALLED_WAITS": 0}, "WORKER_QUOTA_MAX_STALLED_WAITS must be >= 1"),
        ({"WORKER_PARSE_RSS_MARGIN_MB": -1}, "WORKER_PARSE_RSS_MARGIN_MB must be >= 0"),
    ],
)
def test_an_inconsistent_configuration_is_refused(overrides: dict, named: str) -> None:
    with pytest.raises(ValueError, match=named):
        _checks().validate(_config(**overrides))


def test_the_checks_class_is_static_only() -> None:
    with pytest.raises(TypeError):
        _checks()()


def test_importing_the_worker_config_reads_the_environment() -> None:
    result = _import_worker_config(WORKER_REAP_STALE_SECONDS="61")

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert f"{_SENTINEL}61" in result.stdout.splitlines()


def test_importing_an_inconsistent_worker_config_fails() -> None:
    result = _import_worker_config(WORKER_REAP_STALE_SECONDS="59")

    assert result.returncode != 0
    assert "ValueError: WORKER_REAP_STALE_SECONDS must be >= 60 seconds (got 59)." in result.stderr
