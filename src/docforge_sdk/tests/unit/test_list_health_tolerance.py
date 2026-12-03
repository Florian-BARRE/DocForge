# ====== Code Summary ======
# The collection list's health vocabulary is tolerant: a value a newer server adds parses as
# ``UNKNOWN`` instead of failing the whole list, and the summary carries the recorded probe beside the
# structural verdict (``probe`` None = never probed, never "ready").

# ====== Third-Party Library Imports ======
import pytest

# ====== Local Project Imports ======
from docforge_sdk.models.health import (
    CollectionHealthSummary,
    CollectionListVerdict,
    ProbeOutcome,
    RecordedProbe,
)


def _summary(**overrides: object) -> dict[str, object]:
    return {"verdict": "empty", "doc_count": 0, "chunk_count": 0, **overrides}


def test_an_unknown_verdict_parses_as_unknown() -> None:
    summary = CollectionHealthSummary.model_validate(_summary(verdict="a_future_state"))
    assert summary.verdict is CollectionListVerdict.UNKNOWN


def test_an_unknown_probe_outcome_parses_as_unknown() -> None:
    probe = RecordedProbe.model_validate(
        {"outcome": "a_future_outcome", "checked_at": "2026-12-03T09:00:00Z"}
    )
    assert probe.outcome is ProbeOutcome.UNKNOWN


@pytest.mark.parametrize("value", ["reachable", "degraded", "down"])
def test_known_outcomes_parse_to_their_member(value: str) -> None:
    assert ProbeOutcome(value).value == value


def test_a_summary_without_probe_reads_as_never_probed() -> None:
    summary = CollectionHealthSummary.model_validate(_summary())
    assert summary.probe is None


def test_a_summary_with_a_probe_keeps_its_outcome_and_date() -> None:
    summary = CollectionHealthSummary.model_validate(
        _summary(probe={"outcome": "down", "checked_at": "2026-12-03T09:00:00Z"})
    )
    assert summary.probe is not None
    assert summary.probe.outcome is ProbeOutcome.DOWN
    assert summary.probe.checked_at.isoformat() == "2026-12-03T09:00:00+00:00"
