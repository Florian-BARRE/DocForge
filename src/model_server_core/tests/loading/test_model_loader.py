# ====== Code Summary ======
# Behaviour of ModelLoader on its own: the phases (not started, loading, loaded, failed), the build run
# off the event loop then the async completion on it, a failure logged with its cause and never
# raised then handed to `on_failed` (a process exit by default), the duration, a second start
# refused, and a shutdown that abandons a build still running.

# ====== Standard Library Imports ======
import asyncio
import threading
from collections.abc import Callable

# ====== Third-Party Library Imports ======
import pytest
from loggerplusplus.testing import capture

# ====== Internal Project Imports ======
from model_server_core import LoadState, ModelLoader, ProcessExit


def _loader(failures: list[str] | None = None) -> ModelLoader:
    """A loader whose failure is recorded in `failures`, never a real process exit."""
    record = failures if failures is not None else []
    return ModelLoader("demo", on_failed=lambda: record.append("failed"))


async def _nothing() -> None:
    """An async completion that does nothing."""


def test_the_default_failure_handler_is_a_process_exit() -> None:
    assert isinstance(ModelLoader("demo").on_failed, ProcessExit)


def _blocked_on(gate: threading.Event) -> Callable[[], None]:
    """A build that blocks until `gate` is set (5 s at most)."""

    def build() -> None:
        gate.wait(5)

    return build


def test_a_new_loader_has_not_started() -> None:
    loader = _loader()

    assert loader.state is LoadState.NOT_STARTED
    assert loader.elapsed_seconds is None
    assert loader.wait(0) is False


def test_the_build_runs_off_the_loop_then_the_completion_on_it() -> None:
    events: list[str] = []
    loader = _loader()

    def build() -> None:
        events.append(f"build on {threading.current_thread().name}")

    async def on_built() -> None:
        events.append("completion")

    async def scenario() -> None:
        loader.start(build, on_built)
        assert loader.state is LoadState.LOADING
        assert await asyncio.to_thread(loader.wait, 5)

    asyncio.run(scenario())

    assert events == ["build on model-build:demo", "completion"]
    assert loader.state is LoadState.LOADED
    assert loader.elapsed_seconds is not None and loader.elapsed_seconds >= 0


def test_the_loop_keeps_serving_while_the_build_blocks() -> None:
    gate = threading.Event()
    loader = _loader()

    async def scenario() -> LoadState:
        loader.start(_blocked_on(gate), _nothing)
        await asyncio.sleep(0.05)  # the loop is free: this returns while the build still blocks
        during = loader.state
        gate.set()
        await asyncio.to_thread(loader.wait, 5)
        return during

    assert asyncio.run(scenario()) is LoadState.LOADING
    assert loader.state is LoadState.LOADED


@pytest.mark.parametrize("failing_step", ["build", "completion"])
def test_a_failure_is_logged_with_its_cause_then_handed_to_on_failed(failing_step: str) -> None:
    failures: list[str] = []
    loader = _loader(failures)

    def build() -> None:
        if failing_step == "build":
            raise RuntimeError("download failed from http://internal-mirror/weights")

    async def on_built() -> None:
        if failing_step == "completion":
            raise RuntimeError("download failed from http://internal-mirror/weights")

    async def scenario() -> None:
        loader.start(build, on_built)
        await asyncio.to_thread(loader.wait, 5)

    with capture(level="ERROR") as logs:
        asyncio.run(scenario())

    assert loader.state is LoadState.FAILED
    assert failures == ["failed"]
    assert "END model build of demo: FAILED" in logs
    assert "internal-mirror" in logs


def test_a_successful_build_never_calls_on_failed() -> None:
    failures: list[str] = []
    loader = _loader(failures)

    async def scenario() -> None:
        loader.start(lambda: None, _nothing)
        await asyncio.to_thread(loader.wait, 5)

    asyncio.run(scenario())

    assert (loader.state, failures) == (LoadState.LOADED, [])


def test_a_second_start_is_refused() -> None:
    loader = _loader()

    async def scenario() -> None:
        loader.start(lambda: None, _nothing)
        with pytest.raises(RuntimeError, match="already started"):
            loader.start(lambda: None, _nothing)
        await asyncio.to_thread(loader.wait, 5)

    asyncio.run(scenario())


def test_stop_abandons_a_build_still_running_without_waiting_for_it() -> None:
    gate = threading.Event()
    loader = _loader()

    async def scenario() -> None:
        loader.start(_blocked_on(gate), _nothing)
        await asyncio.wait_for(loader.stop(), timeout=1)

    try:
        asyncio.run(scenario())
        assert loader.state is LoadState.LOADING
        assert loader.wait(0) is False
    finally:
        gate.set()  # let the daemon thread end; its late outcome finds no loop and is dropped


def test_stop_is_a_no_op_before_the_start_and_after_the_build() -> None:
    loader = _loader()

    async def scenario() -> None:
        await loader.stop()
        loader.start(lambda: None, _nothing)
        await asyncio.to_thread(loader.wait, 5)
        await loader.stop()

    asyncio.run(scenario())

    assert loader.state is LoadState.LOADED
