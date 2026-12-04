# ====== Code Summary ======
# The OpenAPI schemas of the pipeline dry-run preview and the SDK models that mirror them. Split out of
# parity_map.py (which merges them into its MODELS table) to keep that module within the file-size
# limit. A helper module, not a test module — pytest does not collect it.

# ====== Third-Party Library Imports ======
from pydantic import BaseModel

# ====== Local Project Imports ======
from docforge_sdk.models.preview import (
    PreviewChunk,
    PreviewCost,
    PreviewIrSummary,
    PreviewJobAccepted,
    PreviewJobResult,
    PreviewResponse,
    PreviewTraceNode,
    PreviewWait,
)

# OpenAPI component-schema name -> the SDK model mirroring it (the preview family).
PREVIEW_MODELS: dict[str, type[BaseModel]] = {
    "PreviewIrSummary": PreviewIrSummary,
    "PreviewChunk": PreviewChunk,
    "PreviewCost": PreviewCost,
    "PreviewTraceNode": PreviewTraceNode,
    "PreviewWait": PreviewWait,
    "PreviewResponse": PreviewResponse,
    "PreviewJobAccepted": PreviewJobAccepted,
    "PreviewJobResult": PreviewJobResult,
}
