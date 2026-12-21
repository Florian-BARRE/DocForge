# ====== Code Summary ======
# WorkerConfigChecks — the cross-variable rules of the worker's runtime config, checked when
# worker/config/runtime_config.py is imported (before any log sink is installed): a reaper threshold
# under a minute, a default job timeout above the hard ceiling, or a transfer-reap horizon below arq's
# job_timeout ceiling, or a negative parse memory margin refuses to start the worker with a named
# ValueError.

# ====== Standard Library Imports ======
from typing import Any

# The shortest stale-job threshold the reaper accepts: below a minute it would race legitimate short runs.
_MIN_REAP_STALE_SECONDS = 60


class WorkerConfigChecks:
    """Static-only: the startup invariants of the worker's RUNTIME_CONFIG."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("WorkerConfigChecks is a static-only class and cannot be instantiated.")

    @staticmethod
    def validate(config: Any) -> None:
        """
        Refuse an inconsistent worker configuration.

        Args:
            config (Any): The worker's RUNTIME_CONFIG class.

        Raises:
            ValueError: When the reaper threshold is under a minute, the default job timeout exceeds
                the hard ceiling, the transfer-reap horizon sits below arq's job_timeout ceiling, or
                the stalled-wait limit is under 1, or the parse memory margin is negative.
        """
        # 1. The reaper threshold: below a minute it would race legitimate short runs.
        if config.WORKER_REAP_STALE_SECONDS < _MIN_REAP_STALE_SECONDS:
            raise ValueError(
                "WORKER_REAP_STALE_SECONDS must be >= 60 seconds "
                f"(got {config.WORKER_REAP_STALE_SECONDS})."
            )

        # 2. The global default job timeout must fit under the hard ceiling (arq's cap is derived
        #    from MAX).
        if config.WORKER_JOB_TIMEOUT_SECONDS > config.WORKER_JOB_TIMEOUT_MAX_SECONDS:
            raise ValueError(
                "WORKER_JOB_TIMEOUT_SECONDS must be <= WORKER_JOB_TIMEOUT_MAX_SECONDS "
                f"(got {config.WORKER_JOB_TIMEOUT_SECONDS} > "
                f"{config.WORKER_JOB_TIMEOUT_MAX_SECONDS})."
            )

        # 3. The transfer-reap horizon must sit ABOVE arq's hard job_timeout ceiling, or a
        #    legitimately-long transfer (which arq kills first) could be falsely reaped mid-run — its
        #    updated_at freezes at the run's start, so the horizon must clear the longest run arq
        #    permits.
        arq_job_ceiling = (
            config.WORKER_JOB_TIMEOUT_MAX_SECONDS + config.WORKER_JOB_TIMEOUT_GRACE_SECONDS
        )
        if config.WORKER_TRANSFER_REAP_STALE_SECONDS < arq_job_ceiling:
            raise ValueError(
                "WORKER_TRANSFER_REAP_STALE_SECONDS must be >= the arq job_timeout ceiling "
                "(WORKER_JOB_TIMEOUT_MAX_SECONDS + WORKER_JOB_TIMEOUT_GRACE_SECONDS) so a legitimately "
                f"long transfer is never falsely reaped (got "
                f"{config.WORKER_TRANSFER_REAP_STALE_SECONDS} < {arq_job_ceiling})."
            )

        # 4. At least one stalled wait: 0 would fail every job at its first wait.
        if config.WORKER_QUOTA_MAX_STALLED_WAITS < 1:
            raise ValueError(
                "WORKER_QUOTA_MAX_STALLED_WAITS must be >= 1 "
                f"(got {config.WORKER_QUOTA_MAX_STALLED_WAITS})."
            )

        # 5. The parse memory margin is memory LEFT to the worker: a negative one would hand the
        #    parse subprocesses more than the whole container.
        if config.WORKER_PARSE_RSS_MARGIN_MB < 0:
            raise ValueError(
                "WORKER_PARSE_RSS_MARGIN_MB must be >= 0 "
                f"(got {config.WORKER_PARSE_RSS_MARGIN_MB})."
            )


__all__ = ["WorkerConfigChecks"]
