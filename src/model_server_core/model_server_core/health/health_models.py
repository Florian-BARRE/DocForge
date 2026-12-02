# ====== Code Summary ======
# HealthStatus and HealthResponse: the shared body of GET /health. The shape (status, ready, detail,
# device) is the one every model host already returns, and the one the DocForge worker's
# EndpointReachability preflight and the app's GET /capabilities probe read. `load` and `components`
# detail the background model build: its phase and duration, and the state of each part (pending,
# loading, ready, failed, or lazy). A server that reports more (bge adds the model ids) subclasses
# HealthResponse and overrides `ModelServer.build_health`.

# ====== Standard Library Imports ======
from __future__ import annotations

from enum import Enum

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field


class HealthStatus(str, Enum):
    """Closed set of `status` values of GET /health."""

    OK = "ok"
    LOADING = "loading"
    UNHEALTHY = "unhealthy"


class ComponentState(str, Enum):
    """Closed set of states of one part of the hosted model in GET /health."""

    PENDING = "pending"
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"
    LAZY = "lazy"


class ComponentHealth(BaseModel):
    """One part of the hosted model in GET /health.

    Attributes:
        name (str): The part's name ("PP-StructureV3", "BGE-M3 embed model").
        state (str): One of the `ComponentState` values.
    """

    name: str = Field(..., description="Name of the model part.")
    state: str = Field(
        ...,
        description="'pending', 'loading', 'ready', 'failed', or 'lazy' (built on first request).",
    )


class LoadHealth(BaseModel):
    """The background model build in GET /health.

    Attributes:
        state (str): One of the `LoadState` values: "not_started", "loading", "loaded", "failed".
        elapsed_seconds (float | None): Seconds spent building so far, or the build's total once it
            settled; None before it started.
    """

    state: str = Field(..., description="'not_started', 'loading', 'loaded' or 'failed'.")
    elapsed_seconds: float | None = Field(
        default=None, description="Seconds spent building so far, or in total once settled."
    )


class HealthResponse(BaseModel):
    """Response model of the GET /health liveness + readiness probe.

    `status` and `device` stay plain strings on the wire (the enumerations above give their values),
    so the OpenAPI document of a server does not change shape.

    Attributes:
        status (str): "ok" when ready, "loading" during startup, "unhealthy" when unserviceable.
        ready (bool): True only when the host can serve inference.
        detail (str | None): Reason the service is not ready (diagnostics only); None on "ok".
        device (str): Runtime compute device: "cuda" when a GPU is present, else "cpu".
        load (LoadHealth | None): The background model build; None from a server that does not
            report it.
        components (list[ComponentHealth]): The state of each part of the hosted model, in build
            order.
    """

    status: str = Field(
        ...,
        description="'ok' when ready, 'loading' during startup, 'unhealthy' when unserviceable.",
    )
    ready: bool = Field(..., description="True when the host can serve inference.")
    detail: str | None = Field(
        default=None, description="Reason the service is not ready; None when status is 'ok'."
    )
    device: str = Field(
        ..., description="Runtime compute device: 'cuda' when a GPU is present, else 'cpu'."
    )
    load: LoadHealth | None = Field(default=None, description="The background model build.")
    components: list[ComponentHealth] = Field(
        default_factory=list, description="State of each part of the hosted model, in build order."
    )
