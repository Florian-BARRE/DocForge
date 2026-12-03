# ====== Code Summary ======
# ShieldedTerminalWrite — the shared driver of a job's terminal write under a hard cancel. Proves the
# write completes even when the caller is cancelled AGAIN while it is in flight, and that a write
# error is logged (the reaper is the backstop), never raised over the cancellation being handled.

# ====== Standard Library Imports ======
import asyncio
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import pytest


@pytest.fixture
def shielded_write(worker_jobs_modules):
    """The jobs.shielded_write module (imported once the worker jobs package is importable)."""
    import jobs.shielded_write as module  # noqa: PLC0415

    return module.ShieldedTerminalWrite


def _logger(warnings: list[str]) -> SimpleNamespace:
    return SimpleNamespace(warning=warnings.append)


async def test_write_completes_through_a_second_cancel(shielded_write) -> None:
    started, release, written = asyncio.Event(), asyncio.Event(), []

    async def _write() -> None:
        started.set()
        await release.wait()
        written.append("job")

    driver = asyncio.ensure_future(shielded_write.drive(_write, _logger([]), "job x"))
    await started.wait()
    # A second cancellation lands while the write is in flight: it must not abandon the write.
    driver.cancel()
    await asyncio.sleep(0)
    release.set()
    await driver

    assert written == ["job"]


async def test_write_error_is_logged_not_raised(shielded_write) -> None:
    warnings: list[str] = []

    async def _write() -> None:
        raise RuntimeError("postgres down")

    await shielded_write.drive(_write, _logger(warnings), "rebuild job x")

    assert len(warnings) == 1 and "rebuild job x" in warnings[0] and "postgres down" in warnings[0]


def test_static_only(shielded_write) -> None:
    with pytest.raises(TypeError):
        shielded_write()
