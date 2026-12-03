# ====== Code Summary ======
# Pydantic models for a collection's asynchronous dry-run preview — the acknowledgement of a
# submission and the poll of its status and bounded report.

# ====== Standard Library Imports ======
from typing import Literal

# ====== Third-Party Library Imports ======
from pydantic import BaseModel, Field

# ====== Internal Project Imports ======
from shared_libs.pipelines.preview import PreviewResponse


class PreviewJobAccepted(BaseModel):
    """Acknowledgement of an asynchronous (worker-side) dry-run preview submission."""

    preview_id: str = Field(
        description="The pollable preview id — GET the result endpoint with it until status is terminal."
    )
    status: str = Field(description="The initial job status (always 'pending' right after submit).")


class PreviewJobResult(BaseModel):
    """A poll of an asynchronous dry-run preview — its coarse status plus the report once complete."""

    preview_id: str = Field(description="The preview id being polled.")
    status: Literal["pending", "running", "done", "failed"] = Field(
        description="Coarse job state: pending (queued) / running / done (result present) / failed "
        "(the worker job itself crashed — distinct from a DATA failure, which is a done result with "
        "ok=false)."
    )
    result: PreviewResponse | None = Field(
        default=None,
        description="The bounded dry-run report, present only when status is 'done' (else null). A "
        "failed NODE is DATA here: status 'done' with result.ok = false.",
    )
    error: str | None = Field(
        default=None,
        description="The reason the worker job itself failed (status 'failed'), else null.",
    )


__all__ = [
    "PreviewJobAccepted",
    "PreviewJobResult",
]
