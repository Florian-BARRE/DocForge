# ====== Code Summary ======
# The job settings of the worker job tests: the worker's defaults for a job family, with the overrides
# a test needs. Built from the real settings dataclasses, so a renamed field fails here.

# ====== Standard Library Imports ======
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.pipelines.reachability import ProviderEgressPolicy

# The jobs package is imported inside each builder, not at module level: it must first be imported
# under the fake ``backend.context`` of the worker conftest (``worker_jobs_modules`` / ``jobs_core``).


def ingest_settings(**overrides: Any) -> Any:
    """
    Build an IngestSettings with the test defaults (the egress allowlist off), overridden by name.

    Args:
        **overrides (Any): IngestSettings fields replacing the defaults.

    Returns:
        IngestSettings: The settings of one ingest run.
    """
    from jobs import IngestSettings  # noqa: PLC0415 — after the fake-backend import

    defaults: dict[str, Any] = {
        "preflight_enabled": True,
        "preflight_cache_ttl_seconds": 0.0,
        "egress_policy": ProviderEgressPolicy.from_spec(""),
        "cache_enabled": True,
        "max_stalled_waits": 5,
        "job_timeout_max_seconds": 7200.0,
        "trace_max_verbosity": "shape",
        "trace_payload_max_bytes": 1048576,
    }
    return IngestSettings(**{**defaults, **overrides})


def reaper_settings(**overrides: Any) -> Any:
    """
    Build a ReaperSettings with the worker defaults, overridden by name.

    Args:
        **overrides (Any): ReaperSettings fields replacing the defaults.

    Returns:
        ReaperSettings: The settings of the stuck-job and stuck-transfer reapers.
    """
    from jobs import ReaperSettings  # noqa: PLC0415 — after the fake-backend import

    defaults: dict[str, Any] = {
        "enabled": True,
        "job_stale_seconds": 1200,
        "heartbeat_stale_seconds": 180,
        "job_timeout_seconds": 1800.0,
        "over_job_timeout_grace_seconds": 300.0,
        "job_timeout_max_seconds": 7200.0,
        "transfer_stale_seconds": 10800,
    }
    return ReaperSettings(**{**defaults, **overrides})
