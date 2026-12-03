# ====== Code Summary ======
# ModelServerStartupConfig — the one config knob of the bounded wait for a starting model server
# (bge_server, paddle_server, mineru_server, dots_ocr_server): how long a node waits for the server to
# finish loading its model before failing. Mixed into the config of every node that calls a model
# server and waits for it (the sidecar parsers, ocr.paddle, the bge_server embed provider).

# ====== Third-Party Library Imports ======
from pydantic import Field

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import NodeConfig


class ModelServerStartupConfig(NodeConfig):
    """The bounded wait for a model server that is still starting (per collection, in the blob).

    The field has a default, so a stored blob that predates it still builds under ``extra="forbid"``.
    """

    cold_start_wait_seconds: float = Field(
        default=300.0,
        ge=0,
        le=3600,
        description="How long to wait for a STARTING model server (connection refused, or 503 "
        "'loading') to become ready before failing the call (s). The model servers build their "
        "model at startup, which takes minutes on a cold start. 0 disables the wait; at most 3600. "
        "In the worker the wait also stays within the job's timeout.",
    )


__all__ = ["ModelServerStartupConfig"]
