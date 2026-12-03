# ====== Code Summary ======
# The recorded health probe behind the collection list: HealthProbeRecord (fingerprint, build, read
# back only while the blobs are unchanged, malformed rows tolerated), HealthVerdictResolver.reachability
# (the outcome a probe stores) and the list summary (the structural verdict keeps its released values;
# the recorded probe of the current blobs is served beside it, null when unchecked). Rows are
# lightweight stand-ins for the ORM Collection.

# ====== Standard Library Imports ======
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.libs.health import (
    CollectionHealthService,
    CollectionListVerdict,
    HealthProbeRecord,
    HealthVerdictResolver,
    ProbeOutcome,
)
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.reachability import ProbeStatus
from shared_libs.pipelines.validation import GraphValidator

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


# ---------------------- the list summary (structural verdict + recorded probe) ---------------------- #


def _summary(row: SimpleNamespace, chunk_count: int):
    service = CollectionHealthService(SimpleNamespace(), PipelineBuilder(), GraphValidator())
    return service.summarize_structural(
        [row], doc_counts={}, chunk_counts={row.id: chunk_count}, last_ingests={}
    )[row.id]


def _stock_row() -> SimpleNamespace:
    """A collection on the stock default pipeline (stored as {} like a real row)."""
    return SimpleNamespace(id=uuid.uuid4(), pipeline={}, search={}, health_probe=None)


@pytest.mark.parametrize("chunk_count", [0, 7])
def test_an_unprobed_collection_has_no_probe_and_a_released_verdict(chunk_count: int) -> None:
    summary = _summary(_stock_row(), chunk_count)

    assert summary.probe is None  # unchecked: never "ready"
    assert summary.verdict in {CollectionListVerdict.EMPTY, CollectionListVerdict.OPERATIONAL}


@pytest.mark.parametrize("outcome", list(ProbeOutcome))
def test_the_list_serves_the_recorded_probe_of_the_current_blobs(outcome: ProbeOutcome) -> None:
    row = _stock_row()
    row.health_probe = HealthProbeRecord.build(row, outcome, CHECKED_AT)

    summary = _summary(row, 0)

    assert summary.probe is not None
    assert (summary.probe.outcome, summary.probe.checked_at) == (outcome, CHECKED_AT)
    assert summary.verdict is CollectionListVerdict.EMPTY  # structural, unchanged by the probe
    assert "blob_hash" not in summary.model_dump()["probe"]


def test_the_list_drops_a_probe_of_older_blobs() -> None:
    row = _stock_row()
    row.health_probe = HealthProbeRecord.build(row, ProbeOutcome.REACHABLE, CHECKED_AT)
    row.search = {"nodes": ["changed"]}

    assert _summary(row, 0).probe is None


def test_the_verdict_keeps_only_the_released_values() -> None:
    # Released SDKs parse ``verdict`` as a closed enum: reachability must never add a value to it.
    assert {v.value for v in CollectionListVerdict} == {"empty", "operational", "cannot_ingest"}
