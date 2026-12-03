# ====== Code Summary ======
# ModelService: the contract of what a model server hosts (the loaded model, or an aggregate of
# several pipelines). The ModelServer only needs to know whether it is ready, which parts it is made of
# (for the detailed GET /health), to load it at startup and to unload it at shutdown; everything
# model-specific (predict, locks, batching) stays in the server's own subclass.

# ====== Standard Library Imports ======
from __future__ import annotations

from abc import ABC, abstractmethod

# ====== Local Project Imports ======
from .model_component import ModelComponent


class ModelService(ABC):
    """Contract between a `ModelServer` and the model it hosts."""

    @property
    @abstractmethod
    def ready(self) -> bool:
        """True once every pipeline the server needs is built and able to serve."""

    def components(self) -> list[ModelComponent]:
        """The parts of the hosted model, IN THE ORDER `load()` builds them.

        GET /health derives each part's state from this list and the build's phase: during the build,
        the first part not yet loaded is the one loading, the next ones are pending. The default is
        one part, "model", loaded when the service is ready; a service made of several parts, or
        built lazily, overrides it.

        Returns:
            list[ModelComponent]: A fresh snapshot of the parts.
        """
        return [ModelComponent(name="model", loaded=self.ready)]

    def load(self) -> None:
        """Build the model(s). Called once at startup, after config validation.

        It runs on a background thread while the port is already open, so it may block for minutes.
        The default is a no-op, for a service that loads lazily on its first request.
        """

    def unload(self) -> None:
        """Release the model(s). Called once at shutdown, even after a partial startup.

        Implementations MUST be a safe no-op when nothing (or only part of the model) was loaded.
        """
