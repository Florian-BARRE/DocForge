# ====== Code Summary ======
# Process bootstrap of the worker's runtime config: `RuntimeBootstrap.prepare_process` readies the
# process BEFORE the RUNTIME_CONFIG class reads the environment (UTF-8 console, logger reset, the local
# services/docforge/.env), and `RuntimeBootstrap.install_log_sinks` installs the console/file sinks
# from the loaded LOGGING_* values. Both are called once, in that order, by
# worker/config/runtime_config.py. The app's config has the same bootstrap (app/config/bootstrap.py):
# each process imports its own top-level ``config`` package, and shared/libs is not importable yet.

# ====== Standard Library Imports ======
import pathlib
import sys
from typing import Any

# ====== Third-Party Library Imports ======
from configplusplus import safe_load_envs
from loggerplusplus import formats as lpp_formats
from loggerplusplus import loggerplusplus

# The local .env folder: src/docforge/worker/config/ → repository root → services/docforge/.
_ENV_DIR = (
    pathlib.Path(__file__).resolve().parent.parent.parent.parent.parent / "services" / "docforge"
)


class RuntimeBootstrap:
    """Static-only: the process side effects around the RUNTIME_CONFIG class definition."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("RuntimeBootstrap is a static-only class and cannot be instantiated.")

    @staticmethod
    def prepare_process() -> None:
        """Ready the process for the config class: UTF-8 console, no logger sink, the local .env."""
        # 1. Console must speak UTF-8 (Windows defaults to cp1252 and chokes on the config dump).
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")

        # 2. Reset the logger before anything else logs.
        loggerplusplus.remove()

        # 3. Local development: load services/docforge/.env. In containers the variables are injected
        #    by compose and this loads nothing.
        safe_load_envs(path=_ENV_DIR, verbose=False)

    @staticmethod
    def install_log_sinks(config: Any) -> None:
        """
        Install the console and file log sinks from the loaded LOGGING_* values.

        Args:
            config (Any): The worker's RUNTIME_CONFIG class (read for its LOGGING_* values only).
        """
        # 1. The configured line format, DebugFormat when the name is unknown.
        lpp_format = getattr(
            lpp_formats,
            config.LOGGING_LPP_FORMAT,
            lpp_formats.DebugFormat,
        )()

        # 2. Surface the request/job correlation id at the tail of every line so a job's logs share
        #    the id of the request that enqueued it. The field name here is a raw loguru template
        #    token (like {message}) and MUST match CorrelationContext.FIELD — shared_libs cannot be
        #    imported this early. The neutral "-" default is seeded below so this token always
        #    resolves; the real per-record value is written by CorrelationContext's patcher
        #    (installed in the worker startup hook).
        lpp_format = (
            f"{lpp_format} <light-black>| cid=</light-black><cyan>{{extra[correlation_id]}}</cyan>"
        )
        loggerplusplus.configure(extra={"correlation_id": "-"})

        # 3. The console sink.
        if config.LOGGING_ENABLE_CONSOLE:
            loggerplusplus.add(
                sink=sys.stdout,
                level=config.LOGGING_CONSOLE_LEVEL,
                format=lpp_format,
            )

        # 4. The rotating file sink.
        if config.LOGGING_ENABLE_FILE:
            loggerplusplus.add(
                pathlib.Path("logs"),
                level=config.LOGGING_FILE_LEVEL,
                format=lpp_format,
                rotation="1 week",
                retention="30 days",
                compression="zip",
                encoding="utf-8",
                enqueue=True,
                backtrace=True,
                diagnose=False,
            )


__all__ = ["RuntimeBootstrap"]
