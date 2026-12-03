# ====== Code Summary ======
# The recorded health probe behind the collection list: HealthProbeRecord (fingerprint, build, read
# back only while the blobs are unchanged, malformed rows tolerated), HealthVerdictResolver.reachability
# (the outcome a probe stores) and HealthVerdictResolver.listed (the list verdict, never "empty" or
# "operational" without a probe). Rows are lightweight stand-ins for the ORM Collection.

# ====== Standard Library Imports ======
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.libs.health import (
    CollectionListVerdict,
    HealthProbeRecord,
    HealthVerdictResolver,
    ProbeOutcome,
)
from shared_libs.pipelines.reachability import ProbeStatus

CHECKED_AT = datetime(2026, 12, 3, 9, 30, tzinfo=UTC)


def _row(pipeline: dict | None = None, search: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), pipeline=pipeline or {"nodes": [1]}, search=search or {}, health_probe=None
    )


def _probe(family: str, status: ProbeStatus) -> SimpleNamespace:
    return SimpleNamespace(family=family, status=status)


# ---------------------- HealthProbeRecord ---------------------- #


def test_a_recorded_probe_is_read_back_while_the_blobs_are_unchanged() -> None:
    row = _row()
    row.health_probe = HealthProbeRecord.build(row, ProbeOutcome.DOWN, CHECKED_AT)

    record = HealthProbeRecord.current(row)

    assert record is not None
    assert record.outcome is ProbeOutcome.DOWN
    assert record.checked_at == CHECKED_AT


def test_the_record_holds_only_a_category_a_date_and_a_fingerprint() -> None:
    row = _row(pipeline={"nodes": [{"config": {"base_url": "http://10.0.0.1:9000"}}]})

    stored = HealthProbeRecord.build(row, ProbeOutcome.DEGRADED, CHECKED_AT)

    assert set(stored) == {"outcome", "checked_at", "blob_hash"}
    assert "10.0.0.1" not in json.dumps(stored)


@pytest.mark.parametrize("blob", ["pipeline", "search"])
def test_a_probe_of_older_blobs_no_longer_applies(blob: str) -> None:
    row = _row()
    row.health_probe = HealthProbeRecord.build(row, ProbeOutcome.REACHABLE, CHECKED_AT)

    setattr(row, blob, {"nodes": ["changed"]})

    assert HealthProbeRecord.current(row) is None


@pytest.mark.parametrize(
    "stored",
    [None, {}, {"outcome": "on fire"}, {"outcome": "down", "checked_at": "not a date"}, ["x"]],
)
def test_a_missing_or_malformed_record_reads_as_never_probed(stored: object) -> None:
    row = _row()
    row.health_probe = stored

    assert HealthProbeRecord.current(row) is None


def test_the_fingerprint_ignores_key_order_and_treats_none_as_empty() -> None:
    a = _row(pipeline={"a": 1, "b": 2}, search={})
    b = SimpleNamespace(pipeline={"b": 2, "a": 1}, search=None)

    assert HealthProbeRecord.fingerprint(a) == HealthProbeRecord.fingerprint(b)


# ---------------------- reachability (what a probe stores) ---------------------- #


def test_reachability_is_down_when_search_cannot_be_served() -> None:
    down_embedder = [_probe("embed", ProbeStatus.UNREACHABLE)]
    assert (
        HealthVerdictResolver.reachability(
            search_buildable=True, ingest_providers=[], search_providers=down_embedder
        )
        is ProbeOutcome.DOWN
    )
    assert (
        HealthVerdictResolver.reachability(
            search_buildable=False,
            ingest_providers=[],
            search_providers=[_probe("embed", ProbeStatus.OK)],
        )
        is ProbeOutcome.DOWN
    )


@pytest.mark.parametrize(
    ("ingest", "search"),
    [
        ([_probe("converter", ProbeStatus.UNREACHABLE)], []),
        ([_probe("parser", ProbeStatus.AUTH_FAILED)], []),
        ([], [_probe("rerank", ProbeStatus.BLOCKED)]),
    ],
)
def test_reachability_is_degraded_when_another_provider_is_down(ingest, search) -> None:
    outcome = HealthVerdictResolver.reachability(
        search_buildable=True,
        ingest_providers=ingest,
        search_providers=[_probe("embed", ProbeStatus.OK), *search],
    )
    assert outcome is ProbeOutcome.DEGRADED


def test_reachability_is_reachable_when_every_provider_answers() -> None:
    outcome = HealthVerdictResolver.reachability(
        search_buildable=True,
        ingest_providers=[
            _probe("converter", ProbeStatus.OK),
            _probe("enrich", ProbeStatus.SKIPPED),
        ],
        search_providers=[_probe("embed", ProbeStatus.OK)],
    )
    assert outcome is ProbeOutcome.REACHABLE


# ---------------------- listed (the list verdict) ---------------------- #


def _stored(outcome: ProbeOutcome) -> object:
    row = _row()
    row.health_probe = HealthProbeRecord.build(row, outcome, CHECKED_AT)
    return HealthProbeRecord.current(row)


@pytest.mark.parametrize("chunk_count", [0, 7])
def test_the_list_never_says_ready_without_a_probe(chunk_count: int) -> None:
    verdict = HealthVerdictResolver.listed(
        ingest_buildable=True, probe=None, chunk_count=chunk_count
    )
    assert verdict is CollectionListVerdict.UNCHECKED


@pytest.mark.parametrize(
    ("outcome", "chunk_count", "expected"),
    [
        (ProbeOutcome.DOWN, 7, CollectionListVerdict.DOWN),
        (ProbeOutcome.DEGRADED, 0, CollectionListVerdict.DEGRADED),
        (ProbeOutcome.REACHABLE, 0, CollectionListVerdict.EMPTY),
        (ProbeOutcome.REACHABLE, 7, CollectionListVerdict.OPERATIONAL),
    ],
)
def test_the_list_reads_the_recorded_outcome(outcome, chunk_count, expected) -> None:
    verdict = HealthVerdictResolver.listed(
        ingest_buildable=True, probe=_stored(outcome), chunk_count=chunk_count
    )
    assert verdict is expected


def test_an_unbuildable_ingest_pipeline_wins_over_any_probe() -> None:
    for probe in (None, _stored(ProbeOutcome.REACHABLE), _stored(ProbeOutcome.DOWN)):
        verdict = HealthVerdictResolver.listed(ingest_buildable=False, probe=probe, chunk_count=7)
        assert verdict is CollectionListVerdict.CANNOT_INGEST
