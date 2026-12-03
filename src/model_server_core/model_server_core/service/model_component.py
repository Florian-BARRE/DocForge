# ====== Code Summary ======
# ModelComponent: one part of what a server hosts (a model, a pipeline, an engine), as its service
# reports it for the detailed GET /health. A snapshot: the service builds a fresh list on each call.

# ====== Standard Library Imports ======
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelComponent:
    """A part of the hosted model and whether it is built.

    Attributes:
        name (str): Human name shown in GET /health ("PP-StructureV3", "BGE-M3 embed model").
        loaded (bool): True once the part is built and can serve.
        lazy (bool): True for a part built on its first request, never at startup.
    """

    name: str
    loaded: bool
    lazy: bool = False
