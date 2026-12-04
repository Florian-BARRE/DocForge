# ====== Code Summary ======
# IngestSettings — the worker settings one ingest (or replay) run reads: the preflight sweep, the
# provider egress allowlist, the stage-artifact cache switch, the hard job-timeout ceiling and the
# trace limits. Built once by the worker's composition root from the runtime configuration and handed
# to the run through IngestServices.

# ====== Standard Library Imports ======
from dataclasses import dataclass

# ====== Internal Project Imports ======
from shared_libs.pipelines.reachability import ProviderEgressPolicy


@dataclass(frozen=True, slots=True)
class IngestSettings:
    """
    The settings of an ingest or replay run.

    Attributes:
        preflight_enabled (bool): Whether the runner sweeps the graph's providers before the run.
        preflight_cache_ttl_seconds (float): How long a passed preflight sweep is reused.
        egress_policy (ProviderEgressPolicy): The provider egress allowlist (empty = allow all).
        cache_enabled (bool): Whether the stage-artifact cache serves and stores cacheable stages
            (and keeps a suspended job's paid outputs for its resume).
        max_stalled_waits (int): The quota waits in a row without a new kept paid output after
            which the job fails (``provider_quota_no_progress``).
        job_timeout_max_seconds (float): arq's hard per-job ceiling; a collection timeout above it
            is a configuration error.
        trace_max_verbosity (str): The operator ceiling on a collection's trace verbosity.
        trace_payload_max_bytes (int): Size cap of one node's raw payload stored by a full trace.
    """

    preflight_enabled: bool
    preflight_cache_ttl_seconds: float
    egress_policy: ProviderEgressPolicy
    cache_enabled: bool
    max_stalled_waits: int
    job_timeout_max_seconds: float
    trace_max_verbosity: str
    trace_payload_max_bytes: int


__all__ = ["IngestSettings"]
