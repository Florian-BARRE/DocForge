# ====== Code Summary ======
# IngestServices — the worker services one ingest run needs (database façade, pipeline
# runner, ingest settings, logger, worker id, default job timeout), gathered once from the worker's
# CONTEXT by the thin ``ingest_document`` entry and handed to IngestJob. The collaborators of the
# ``ingest`` package receive these values through their constructors and never import the worker
# CONTEXT themselves.

# ====== Standard Library Imports ======
from dataclasses import dataclass
from typing import Any

# ====== Local Project Imports ======
from .ingest_settings import IngestSettings


@dataclass(frozen=True, slots=True)
class IngestServices:
    """The injected services of one ingest (or replay) run.

    Attributes:
        database (Any): The worker's Database façade.
        runner (Any): The PipelineRunner executing the graph.
        settings (IngestSettings): The run's settings, built by the worker's composition root.
        logger (Any): The worker logger.
        worker_id (str): This worker's id (stamped on the claimed job).
        job_timeout_seconds (float): The worker's global default job timeout.
    """

    database: Any
    runner: Any
    settings: IngestSettings
    logger: Any
    worker_id: str
    job_timeout_seconds: float

    @classmethod
    def from_context(cls, context: Any) -> "IngestServices":
        """Read the services off the worker CONTEXT (the one place that touches it)."""
        return cls(
            database=context.database,
            runner=context.runner,
            settings=context.jobs_settings.ingest,
            logger=context.logger,
            worker_id=context.worker_id,
            job_timeout_seconds=context.job_timeout_seconds,
        )


__all__ = ["IngestServices"]
