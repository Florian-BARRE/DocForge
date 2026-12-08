# ====== Code Summary ======
# RouteSettings — every value the routers and the error handler read per request, built once by the
# composition root from the runtime configuration and published on CONTEXT. The routers receive their
# limits from it instead of reading the process-global configuration.

# ====== Standard Library Imports ======
from dataclasses import dataclass

# ====== Local Project Imports ======
from .sections import (
    BulkSettings,
    CollectionLimitSettings,
    JobsReadSettings,
    PagingSettings,
    PreviewSettings,
    ServiceSettings,
    TransferSettings,
)


@dataclass(slots=True)
class RouteSettings:
    """
    The route settings, one section per surface.

    Mutable on purpose, like the API gate settings: the composition root builds ONE instance, and an
    in-process override (the test suite flips a section's field per test) applies on the next request.

    Attributes:
        paging (PagingSettings): The page-size ceilings of the list routes.
        bulk (BulkSettings): The bulk delete / reingest bounds and their queue admission.
        preview (PreviewSettings): The pipeline dry-run preview caps.
        jobs (JobsReadSettings): The job read surfaces (liveness, trace payloads, SSE).
        transfers (TransferSettings): The collection import staging settings.
        collections (CollectionLimitSettings): The bounds of a collection's own settings.
        service (ServiceSettings): The deployment identity and operator switches.
    """

    paging: PagingSettings
    bulk: BulkSettings
    preview: PreviewSettings
    jobs: JobsReadSettings
    transfers: TransferSettings
    collections: CollectionLimitSettings
    service: ServiceSettings


__all__ = ["RouteSettings"]
