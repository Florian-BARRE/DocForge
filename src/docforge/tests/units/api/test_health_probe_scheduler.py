# ====== Code Summary ======
# HealthProbeScheduler — the background probe after a blob write: it runs without blocking the caller,
# never surfaces a failure (error or timeout), runs one probe at a time per collection with a single
# rerun for a write landing meanwhile, drops requests beyond its cap, and cancels what still runs on
# close. The prober is a stand-in recording its calls; no provider, no database.

# ====== Standard Library Imports ======
import asyncio
import uuid

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.libs.health import HealthProbeScheduler

ID_A = uuid.UUID("00000000-0000-4000-8000-00000000000a")
ID_B = uuid.UUID("00000000-0000-4000-8000-00000000000b")


class _Prober:
    """Records each check; ``gate`` holds checks open until released, ``error`` makes them raise."""

    def __init__(self, *, error: Exception | None = None, hang: bool = False) -> None:
        self.calls: list[uuid.UUID] = []
        self.gate = asyncio.Event()
        self._error = error
        self._hang = hang

    async def check(self, collection_id: uuid.UUID) -> None:
        self.calls.append(collection_id)
        if self._hang:
            await asyncio.Event().wait()
        await self.gate.wait()
        if self._error is not None:
            raise self._error


async def _drain() -> None:
    """Let the scheduled tasks (and their done callbacks) run."""
    for _ in range(10):
        await asyncio.sleep(0)


async def test_schedule_returns_at_once_and_the_probe_runs_in_the_background() -> None:
    prober = _Prober()
    scheduler = HealthProbeScheduler(prober)

    scheduler.schedule(ID_A)
    assert prober.calls == []  # not awaited by the caller

    prober.gate.set()
    await _drain()
    assert prober.calls == [ID_A]


async def test_a_write_during_a_probe_asks_for_exactly_one_rerun() -> None:
    prober = _Prober()
    scheduler = HealthProbeScheduler(prober)

    scheduler.schedule(ID_A)
    await _drain()
    for _ in range(3):
        scheduler.schedule(ID_A)  # three writes while the first probe runs
    assert prober.calls == [ID_A]

    prober.gate.set()
    await _drain()
    assert prober.calls == [ID_A, ID_A]


async def test_a_failing_probe_is_swallowed() -> None:
    prober = _Prober(error=RuntimeError("http://10.0.0.1 refused"))
    prober.gate.set()
    scheduler = HealthProbeScheduler(prober)

    scheduler.schedule(ID_A)
    await _drain()

    assert prober.calls == [ID_A]
    scheduler.schedule(ID_A)  # the failed probe left no stuck state behind
    await _drain()
    assert prober.calls == [ID_A, ID_A]


async def test_a_hanging_probe_is_cut_by_the_timeout() -> None:
    prober = _Prober(hang=True)
    scheduler = HealthProbeScheduler(prober, timeout_seconds=0.01)

    scheduler.schedule(ID_A)
    await asyncio.sleep(0.05)
    await _drain()

    scheduler.schedule(ID_A)  # free again: the timed-out probe is gone
    await _drain()
    assert prober.calls == [ID_A, ID_A]
    await scheduler.aclose()


async def test_requests_beyond_the_cap_are_dropped() -> None:
    prober = _Prober()
    scheduler = HealthProbeScheduler(prober, max_pending=1)

    scheduler.schedule(ID_A)
    scheduler.schedule(ID_B)
    await _drain()

    assert prober.calls == [ID_A]
    await scheduler.aclose()


async def test_close_cancels_running_probes_and_refuses_new_ones() -> None:
    prober = _Prober(hang=True)
    scheduler = HealthProbeScheduler(prober)
    scheduler.schedule(ID_A)
    scheduler.schedule(ID_A)  # a pending rerun must not start after close
    await _drain()

    await scheduler.aclose()
    scheduler.schedule(ID_B)
    await _drain()

    assert prober.calls == [ID_A]


def test_schedule_needs_a_running_loop() -> None:
    scheduler = HealthProbeScheduler(_Prober())
    with pytest.raises(RuntimeError):
        scheduler.schedule(ID_A)
