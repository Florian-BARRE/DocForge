# ====== Code Summary ======
# The worker's composition root builds the arq jobs' settings (lifespan.build_jobs_settings): every
# setting a job reads comes from its own runtime-configuration variable. Each variable is set to a
# value distinct from its default, and the built settings must carry exactly those values, so a field
# wired to the wrong variable (or left at a default) fails here. Run in an isolated interpreter, like
# test_lifespan_shutdown_guard.py: the worker's ``backend`` / ``config`` collide with the app's.

# ====== Standard Library Imports ======
import json
import os
import subprocess
import sys

# ====== Third-Party Library Imports ======
from worker_process_env import DOCFORGE_ROOT, SUBPROCESS_TIMEOUT_S, WORKER_ENV, WORKER_ROOT

_SENTINEL = "JOBS_SETTINGS="

# Every variable the jobs read, set away from its default (the cross-checks of the worker config —
# reap horizon >= 60 s, job timeout <= its ceiling, transfer horizon >= the arq ceiling — still hold).
_SETTINGS_ENV = {
    "WORKER_REAP_ENABLED": "false",
    "WORKER_REAP_STALE_SECONDS": "1201",
    "WORKER_PRUNE_STALE_SECONDS": "181",
    "WORKER_JOB_TIMEOUT_SECONDS": "1801",
    "WORKER_OVER_JOB_TIMEOUT_GRACE_SECONDS": "301",
    "WORKER_JOB_TIMEOUT_MAX_SECONDS": "7201",
    "WORKER_TRANSFER_REAP_STALE_SECONDS": "10801",
    "WORKER_AUDIT_GC_ENABLED": "false",
    "AUDIT_RETENTION_DAYS": "31",
    "WORKER_JOB_HISTORY_GC_ENABLED": "false",
    "JOB_HISTORY_RETENTION_DAYS": "32",
    "WORKER_IDEMPOTENCY_GC_ENABLED": "false",
    "WORKER_TRANSFER_GC_ENABLED": "false",
    "WORKER_TRACE_RETENTION_DAYS": "15",
    "WORKER_TRACE_GC_BATCH_SIZE": "501",
    "WORKER_ARTIFACT_GC_ENABLED": "false",
    "CACHE_TTL_DAYS": "33",
    "CACHE_MAX_BYTES_PER_COLLECTION": "5000000001",
    "CACHE_BLOB_GRACE_MINUTES": "11",
    "WORKER_PREVIEW_MAX_CHUNKS": "21",
    "WORKER_PREVIEW_MAX_BYTES": "10485761",
    "WORKER_PREVIEW_RUN_TIMEOUT_SECONDS": "302",
    "WORKER_PREVIEW_CHUNK_TEXT_MAX_CHARS": "2001",
    "WORKER_REBUILD_INDEX_WAIT_SECONDS": "303",
    "WORKER_REBUILD_INDEX_BATCH_SIZE": "129",
    "DOCFORGE_TAG": "v-test",
    "EXPORT_COMPRESSION": "none",
    "EXPORT_BUNDLE_PREFIX": "test-exports",
    "EXPORT_TTL_SECONDS": "3601",
    "IMPORT_MAX_DECOMPRESSION_RATIO": "101",
    "IMPORT_MAX_MEMBERS": "500001",
    "WORKER_PREFLIGHT_ENABLED": "false",
    "WORKER_PREFLIGHT_CACHE_TTL_SECONDS": "304",
    "PROVIDER_EGRESS_ALLOWLIST": "bge_server, 10.0.0.0/8",
    "WORKER_CACHE_ENABLED": "false",
    "WORKER_QUOTA_MAX_STALLED_WAITS": "7",
    "WORKER_TRACE_MAX_VERBOSITY": "shape",
    "WORKER_TRACE_PAYLOAD_MAX_BYTES": "1048577",
}

_EXPECTED = {
    "reaper": {
        "enabled": False,
        "job_stale_seconds": 1201,
        "heartbeat_stale_seconds": 181,
        "job_timeout_seconds": 1801.0,
        "over_job_timeout_grace_seconds": 301.0,
        "job_timeout_max_seconds": 7201.0,
        "transfer_stale_seconds": 10801,
    },
    "retention": {
        "audit_gc_enabled": False,
        "audit_retention_days": 31,
        "job_history_gc_enabled": False,
        "job_history_retention_days": 32,
        "idempotency_gc_enabled": False,
        "transfer_gc_enabled": False,
        "trace_retention_days": 15,
        "trace_gc_batch_size": 501,
        "artifact_gc_enabled": False,
        "cache_ttl_days": 33,
        "cache_max_bytes_per_collection": 5000000001,
        "cache_blob_grace_minutes": 11,
    },
    "preview": {
        "max_chunks": 21,
        "max_bytes": 10485761,
        "run_timeout_seconds": 302.0,
        "chunk_text_max_chars": 2001,
    },
    "rebuild_index": {"wait_seconds": 303.0, "batch_size": 129},
    "transfer": {
        "docforge_version": "v-test",
        "export_compression": "none",
        "export_bundle_prefix": "test-exports",
        "export_ttl_seconds": 3601,
        "import_max_decompression_ratio": 101,
        "import_max_members": 500001,
    },
    "ingest": {
        "preflight_enabled": False,
        "preflight_cache_ttl_seconds": 304.0,
        "egress_policy": {"allow": ["bge_server", "10.0.0.0/8"]},
        "cache_enabled": False,
        "max_stalled_waits": 7,
        "job_timeout_max_seconds": 7201.0,
        "trace_max_verbosity": "shape",
        "trace_payload_max_bytes": 1048577,
    },
}

_SUBPROCESS_SCRIPT = f"""
import dataclasses
import json
import sys

sys.path.insert(0, {str(WORKER_ROOT)!r})

# Worker config MUST import first — it registers the `shared_libs` alias + backend/libs on sys.path.
from config import RUNTIME_CONFIG  # noqa: F401
from backend import lifespan

print({_SENTINEL!r} + json.dumps(dataclasses.asdict(lifespan.build_jobs_settings())))
"""


def test_every_job_setting_comes_from_its_own_variable() -> None:
    """The built JobsSettings carries each variable's value in the field the jobs read."""
    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_SCRIPT],
        cwd=str(DOCFORGE_ROOT),
        env={**os.environ, **WORKER_ENV, **_SETTINGS_ENV},
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_S,
    )

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    line = next(line for line in result.stdout.splitlines() if line.startswith(_SENTINEL))
    assert json.loads(line.removeprefix(_SENTINEL)) == _EXPECTED
