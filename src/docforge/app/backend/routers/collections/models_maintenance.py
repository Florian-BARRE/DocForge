# ====== Code Summary ======
# Pydantic model for the outcome of an explicit trace-payload purge, shared by the collection
# and the document maintenance routes.

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field


class TracePurgeResult(BaseModel):
    """
    The outcome of an explicit trace-payload purge (a collection's or a single document's).

    Idempotent by contract: a purge over a scope that stored no full-trace payloads is a clean no-op
    reporting zeros, never an error. Both counters are best-effort tallies — a storage error during
    the purge is swallowed (logged) rather than surfaced, so the numbers may under-count on a partial
    failure but the call always succeeds.

    Attributes:
        purged_jobs (int): The number of jobs whose stored-trace references were considered/cleared
            (every job in the scope — zero when the scope has no jobs).
        deleted_objects (int): The number of object-store objects actually removed across those jobs.
    """

    purged_jobs: int = Field(
        description="Jobs in scope whose trace references were cleared (0 when the scope has no jobs)."
    )
    deleted_objects: int = Field(
        description="Object-store objects removed across those jobs (0 when nothing was stored)."
    )


__all__ = [
    "TracePurgeResult",
]
