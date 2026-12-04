# ====== Code Summary ======
# The QuotaGate seam: the no-op default admits every call and records nothing (today's behaviour), the
# registry installs and resets the process-wide gate, a custom gate plugs in through the contract, and
# QuotaAdmission has three closed outcomes (granted, deferred, too large: never admissible) and
# refuses the field combinations that do not fit its outcome; a deferred call, and only it, says why it
# waits (QuotaWaitReason, the provider's quota by default).

# ====== Standard Library Imports ======
from datetime import UTC, datetime

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    AdmissionOutcome,
    NoOpQuotaGate,
    QuotaAdmission,
    QuotaDimension,
    QuotaGate,
    QuotaGateRegistry,
    QuotaKey,
    QuotaUsage,
    QuotaWaitReason,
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


def test_a_too_large_call_is_never_admitted_and_names_its_limit() -> None:
    admission = QuotaAdmission.too_large(KEY, 130_000, 128_000)
    assert admission.outcome is AdmissionOutcome.TOO_LARGE
    assert not admission.admitted
    assert admission.resume_at is None
    assert admission.reservation_id is None
    assert admission.limit == 128_000
    assert admission.dimension is QuotaDimension.TOKENS
    assert admission.window is QuotaWindow.MINUTE


async def test_a_gate_can_answer_too_large() -> None:
    class _SizeAwareGate(_RecordingGate):
        async def admit(self, key: QuotaKey, estimate_tokens: int) -> QuotaAdmission:
            return QuotaAdmission.too_large(key, estimate_tokens, 128_000)

    QuotaGateRegistry.install(_SizeAwareGate())
    admission = await QuotaGateRegistry.current().admit(KEY, 200_000)
    assert admission.outcome is AdmissionOutcome.TOO_LARGE


def test_granted_and_deferred_have_their_outcome() -> None:
    assert QuotaAdmission.granted(KEY, 1).outcome is AdmissionOutcome.GRANTED
    deferred = QuotaAdmission.deferred(KEY, 1, RESUME)
    assert deferred.outcome is AdmissionOutcome.DEFERRED
    assert not deferred.admitted
    assert deferred.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert QuotaAdmission.granted(KEY, 1).reason is None
    assert QuotaAdmission.too_large(KEY, 2, 1).reason is None


def test_a_deferred_call_carries_the_reason_it_was_given() -> None:
    window = QuotaAdmission.deferred(KEY, 1, RESUME, reason=QuotaWaitReason.SCHEDULE_WINDOW)
    assert window.reason is QuotaWaitReason.SCHEDULE_WINDOW
    assert QuotaWaitReason.SCHEDULE_WINDOW == "schedule_window"


_GRANTED = AdmissionOutcome.GRANTED
_DEFERRED = AdmissionOutcome.DEFERRED
_TOO_LARGE = AdmissionOutcome.TOO_LARGE


@pytest.mark.parametrize(
    "kwargs",
    [
        {"outcome": _DEFERRED},
        {"outcome": _DEFERRED, "resume_at": datetime(2026, 12, 3)},
        {"outcome": _DEFERRED, "resume_at": RESUME, "reservation_id": "r-1"},
        {"outcome": _DEFERRED, "resume_at": RESUME},  # no reason
        {"outcome": _GRANTED, "reason": QuotaWaitReason.PROVIDER_QUOTA},
        {"outcome": _TOO_LARGE, "limit": 0, "reason": QuotaWaitReason.PROVIDER_QUOTA},
        {"outcome": _GRANTED, "resume_at": RESUME},
        {"outcome": _GRANTED, "estimate_tokens": -1},
        {"outcome": _GRANTED, "limit": 10},
        {"outcome": _TOO_LARGE},
        {"outcome": _TOO_LARGE, "limit": 1},  # an estimate of 1 does not exceed a limit of 1
        {"outcome": _TOO_LARGE, "limit": 0, "resume_at": RESUME},
        {"outcome": _TOO_LARGE, "limit": 0, "reservation_id": "r-1"},
    ],
)
def test_incoherent_admissions_are_refused(kwargs: dict[str, object]) -> None:
    fields = {"key": KEY, "estimate_tokens": 1, **kwargs}
    with pytest.raises(ValueError):
        QuotaAdmission(**fields)
