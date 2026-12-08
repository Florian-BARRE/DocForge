# ====== Code Summary ======
# AppConfigChecks — the cross-variable rules of the app's runtime config, checked at startup by
# RUNTIME_CONFIG.validate() (called from the entrypoint before the app is built): auth ON without a
# root token refuses to boot, as does a non-positive job-timeout ceiling; auth ON behind a wildcard CORS policy logs a loud warning.

# ====== Standard Library Imports ======
from typing import Any

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus


class AppConfigChecks:
    """Static-only: the startup invariants of the app's RUNTIME_CONFIG."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("AppConfigChecks is a static-only class and cannot be instantiated.")

    @staticmethod
    def validate(config: Any) -> None:
        """
        Fail a misconfigured boot LOUDLY instead of bricking the app silently.

        Args:
            config (Any): The app's RUNTIME_CONFIG class.

        Raises:
            RuntimeError: When ``AUTH_ENABLED`` is on but no ``AUTH_ROOT_TOKEN`` is set — an
                unrecoverable lockout, since no root key can ever be bootstrapped and every
                ``/api/v1`` route would 401 with no way back in — or when the job-timeout ceiling
                ``WORKER_JOB_TIMEOUT_MAX_SECONDS`` is not positive.
        """
        # 1. Auth ON with no root token is an unrecoverable lockout — refuse to boot.
        if config.AUTH_ENABLED and not config.AUTH_ROOT_TOKEN:
            raise RuntimeError(
                "AUTH_ENABLED is true but AUTH_ROOT_TOKEN is empty — no root key can be "
                "provisioned and every /api/v1 route would 401 with no recovery. Set "
                "AUTH_ROOT_TOKEN or disable AUTH_ENABLED."
            )

        # 1b. The job-timeout ceiling bounds every collection's job_timeout_seconds: it must be > 0.
        if config.WORKER_JOB_TIMEOUT_MAX_SECONDS <= 0:
            raise RuntimeError(
                "WORKER_JOB_TIMEOUT_MAX_SECONDS must be > 0 "
                f"(got {config.WORKER_JOB_TIMEOUT_MAX_SECONDS})."
            )

        # 2. Auth ON behind a wildcard CORS policy is a dangerous combination — warn loudly (the
        #    app sets allow_credentials=false, so it is not an outright lockout, only a smell).
        origins = {o.strip() for o in config.FASTAPI_CORS_ALLOWED_ORIGINS.split(",") if o.strip()}
        if config.AUTH_ENABLED and "*" in origins:
            loggerplusplus.bind(identifier="RUNTIME_CONFIG").warning(
                f"AUTH_ENABLED is true while CORS allows all origins ('*') — bearer-protected "
                f"routes are reachable cross-origin; pin FASTAPI_CORS_ALLOWED_ORIGINS in production"
            )


__all__ = ["AppConfigChecks"]
