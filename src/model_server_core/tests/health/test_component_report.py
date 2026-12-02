# ====== Code Summary ======
# Behaviour of ComponentReport: the GET /health state of each part of the hosted model, from what the
# service says is built and the phase of the background build (parts listed in build order).

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from model_server_core import ComponentReport, LoadState, ModelComponent

PARTS = [
    ModelComponent(name="layout", loaded=True),
    ModelComponent(name="ocr", loaded=False),
    ModelComponent(name="vl", loaded=False, lazy=True),
    ModelComponent(name="table", loaded=False),
]


def _states(load_state: LoadState) -> dict[str, str]:
    return {c.name: c.state for c in ComponentReport().states(PARTS, load_state)}


def test_during_the_build_the_first_unbuilt_part_is_loading_and_the_next_ones_wait() -> None:
    assert _states(LoadState.LOADING) == {
        "layout": "ready",
        "ocr": "loading",
        "vl": "lazy",
        "table": "pending",
    }


def test_a_failed_build_stopped_on_the_first_unbuilt_part() -> None:
    assert _states(LoadState.FAILED) == {
        "layout": "ready",
        "ocr": "failed",
        "vl": "lazy",
        "table": "pending",
    }


@pytest.mark.parametrize("load_state", [LoadState.NOT_STARTED, LoadState.LOADED])
def test_outside_a_build_an_unbuilt_part_is_pending(load_state: LoadState) -> None:
    assert _states(load_state)["ocr"] == "pending"
    assert _states(load_state)["table"] == "pending"


def test_a_lazy_part_once_built_is_ready() -> None:
    built_lazily = [ModelComponent(name="vl", loaded=True, lazy=True)]

    assert ComponentReport().states(built_lazily, LoadState.LOADED)[0].state == "ready"


def test_the_order_of_the_parts_is_kept() -> None:
    assert [c.name for c in ComponentReport().states(PARTS, LoadState.LOADED)] == [
        "layout",
        "ocr",
        "vl",
        "table",
    ]
