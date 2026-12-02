# ====== Code Summary ======
# The QuotaGate seam: the no-op default admits every call and records nothing (today's behaviour), the
# registry installs and resets the process-wide gate, a custom gate plugs in through the contract, and
# QuotaAdmission refuses incoherent states (a deferral without a timezone-aware resume instant).

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    NoOpQuotaGate,
    QuotaAdmission,
    QuotaDimension,
    QuotaGate,
    QuotaGateRegistry,
    QuotaKey,
    QuotaUsage,
    QuotaWindow,
    RateLimitHeaders,
)

KEY = QuotaKey.for_account("https://api.example.test/v1", "sk-fake", "model-a")
RESUME = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reset_registry():
    yield
    QuotaGateRegistry.reset()


class _RecordingGate(QuotaGate):
    """A gate that defers every call and records what it is told."""

    def __init__(self) -> None:
        self.events: list[str] = []

    async def admit(self, key: QuotaKey, estimate_tokens: int) -> QuotaAdmission:
        self.events.append(f"admit:{estimate_tokens}")
        return QuotaAdmission.deferred(
            key, estimate_tokens, RESUME, dimension=QuotaDimension.TOKENS, window=QuotaWindow.DAY
        )

    async def observe(self, admission, headers, usage) -> None:
        self.events.append(f"observe:{usage.counted_tokens if usage else None}")

    async def release(self, admission) -> None:
        self.events.append("release")


async def test_the_default_is_the_no_op_gate_and_admits_everything() -> None:
    gate = QuotaGateRegistry.current()
    assert isinstance(gate, NoOpQuotaGate)
    admission = await gate.admit(KEY, 10_000_000)
    assert admission == QuotaAdmission.granted(KEY, 10_000_000)
    assert admission.admitted and admission.resume_at is None
    await gate.observe(admission, RateLimitHeaders(), QuotaUsage(10, 5))
    await gate.observe(admission, RateLimitHeaders(), None)
    await gate.release(admission)


async def test_an_installed_gate_is_current_until_reset() -> None:
    recording = _RecordingGate()
    QuotaGateRegistry.install(recording)
    gate = QuotaGateRegistry.current()
    assert gate is recording
    admission = await gate.admit(KEY, 42)
    assert not admission.admitted
    assert admission.resume_at == RESUME
    assert admission.dimension is QuotaDimension.TOKENS
    await gate.observe(admission, RateLimitHeaders(), QuotaUsage(1000, 200, 800))
    await gate.release(admission)
    assert recording.events == ["admit:42", "observe:560", "release"]
    QuotaGateRegistry.reset()
    assert isinstance(QuotaGateRegistry.current(), NoOpQuotaGate)


def test_the_contract_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        QuotaGate()


def test_a_granted_admission_keeps_its_reservation() -> None:
    assert QuotaAdmission.granted(KEY, 5, "r-1").reservation_id == "r-1"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"admitted": False},
        {"admitted": False, "resume_at": datetime(2026, 12, 3)},
        {"admitted": True, "resume_at": RESUME},
        {"admitted": True, "estimate_tokens": -1},
    ],
)
def test_incoherent_admissions_are_refused(kwargs: dict[str, object]) -> None:
    fields = {"key": KEY, "estimate_tokens": 1, **kwargs}
    with pytest.raises(ValueError):
        QuotaAdmission(**fields)
