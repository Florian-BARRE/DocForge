# ====== Code Summary ======
# ScheduleWindowGate: outside the allowed hours a call is deferred to the next opening with the reason
# schedule_window and the wrapped gate is never asked; inside them the wrapped gate decides (and its
# own deferral keeps its reason); settling always reaches the wrapped gate; a node without allowed
# hours gets the wrapped gate itself.

# ====== Standard Library Imports ======
from datetime import UTC, datetime, time

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import (
    AdmissionOutcome,
    AllowedHours,
    NoOpQuotaGate,
    QuotaAdmission,
    QuotaGate,
    QuotaKey,
    QuotaWaitReason,
    RateLimitHeaders,
    ScheduleWindowGate,
)

KEY = QuotaKey.for_account("https://api.example.test/v1", "sk-fake", "model-a")
NIGHT = AllowedHours(start=time(22, 0), end=time(4, 0))
NOON = datetime(2026, 12, 4, 11, 0, tzinfo=UTC)  # 12:00 in Paris: closed
MIDNIGHT = datetime(2026, 12, 4, 23, 0, tzinfo=UTC)  # 00:00 in Paris: open
LATER = datetime(2026, 12, 5, 0, 5, tzinfo=UTC)


class _RecordingGate(QuotaGate):
    """A wrapped gate that records every call and defers when told to."""

    def __init__(self, defer: bool = False) -> None:
        self.events: list[str] = []
        self._defer = defer

    async def admit(
        self, key: QuotaKey, estimate_tokens: int, *, hold_seconds: float | None = None
    ) -> QuotaAdmission:
        self.events.append("admit" if hold_seconds is None else f"admit:{hold_seconds:g}")
        if self._defer:
            return QuotaAdmission.deferred(key, estimate_tokens, LATER)
        return QuotaAdmission.granted(key, estimate_tokens, "r-1")

    async def observe(self, admission, headers, usage) -> None:
        self.events.append(f"observe:{admission.reservation_id}")

    async def release(self, admission) -> None:
        self.events.append(f"release:{admission.reservation_id}")


async def test_outside_the_window_the_call_waits_for_the_opening() -> None:
    inner = _RecordingGate()
    gate = ScheduleWindowGate(inner, NIGHT, clock=lambda: NOON)
    admission = await gate.admit(KEY, 500)
    assert admission.outcome is AdmissionOutcome.DEFERRED
    assert admission.reason is QuotaWaitReason.SCHEDULE_WINDOW
    assert admission.resume_at == datetime(2026, 12, 4, 21, 0, tzinfo=UTC)  # 22:00 Paris
    assert admission.reservation_id is None
    assert inner.events == []  # the shared budget is not consulted (nothing reserved)


async def test_inside_the_window_the_wrapped_gate_decides() -> None:
    inner = _RecordingGate()
    gate = ScheduleWindowGate(inner, NIGHT, clock=lambda: MIDNIGHT)
    admission = await gate.admit(KEY, 500)
    assert admission.admitted and admission.reservation_id == "r-1"
    await gate.observe(admission, RateLimitHeaders(), None)
    await gate.release(admission)
    assert inner.events == ["admit", "observe:r-1", "release:r-1"]


async def test_a_quota_deferral_inside_the_window_keeps_its_own_reason() -> None:
    gate = ScheduleWindowGate(_RecordingGate(defer=True), NIGHT, clock=lambda: MIDNIGHT)
    admission = await gate.admit(KEY, 500)
    assert admission.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert admission.resume_at == LATER


def test_a_node_without_allowed_hours_gets_the_wrapped_gate() -> None:
    inner = NoOpQuotaGate()
    assert ScheduleWindowGate.wrap(inner, None) is inner
    wrapped = ScheduleWindowGate.wrap(inner, NIGHT)
    assert isinstance(wrapped, ScheduleWindowGate)


async def test_the_default_clock_is_the_current_time() -> None:
    gate = ScheduleWindowGate(_RecordingGate(), NIGHT)
    admission = await gate.admit(KEY, 1)
    assert admission.outcome in {AdmissionOutcome.GRANTED, AdmissionOutcome.DEFERRED}
    if admission.resume_at is not None:
        assert admission.resume_at > datetime.now(UTC)


async def test_inside_the_window_the_hold_reaches_the_wrapped_gate() -> None:
    inner = _RecordingGate()
    gate = ScheduleWindowGate(inner, NIGHT, clock=lambda: MIDNIGHT)
    await gate.admit(KEY, 500, hold_seconds=240)
    assert inner.events == ["admit:240"]
