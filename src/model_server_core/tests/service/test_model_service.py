# ====== Code Summary ======
# Contract of ModelService: by default the hosted model is one part, "model", loaded when the service
# is ready; load() and unload() are no-ops a lazy service can keep.

# ====== Internal Project Imports ======
from model_server_core import ModelComponent, ModelService


class _Switch(ModelService):
    """The smallest service: its readiness is a switch."""

    def __init__(self, ready: bool) -> None:
        self._ready = ready

    @property
    def ready(self) -> bool:
        return self._ready


def test_the_default_parts_are_one_model_loaded_when_ready() -> None:
    assert _Switch(True).components() == [ModelComponent(name="model", loaded=True)]
    assert _Switch(False).components() == [ModelComponent(name="model", loaded=False)]


def test_load_and_unload_default_to_no_ops() -> None:
    service = _Switch(False)

    service.load()
    service.unload()

    assert service.ready is False
