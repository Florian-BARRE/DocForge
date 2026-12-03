# ====== Code Summary ======
# Characterization of what the collection health surfaces say when providers are unreachable (safety
# net for the health and stack-address work). Two collections are probed: the stock default (no
# stored pipeline: the preset blob with its hard-coded provider addresses) and the ``standard`` ingest
# preset with the ``hybrid_rerank`` search preset. Every provider answers the same way (reachable,
# credentials rejected, connection refused, timeout), with an empty and a populated index.
#   - DETAIL (``CollectionHealthService.check``, behind GET /collections/{id}/health): the golden
#     records the verdict, the reason and every provider result (status, endpoint, detail), plus the
#     URLs probed. It pins today's served text, including what the transport error carries.
#   - LIST (``summarize_structural``, behind the collection list): the golden records the verdict
#     and that NO provider is probed by the list itself. The structural ``verdict`` keeps its released
#     values (``empty`` / ``operational`` / ``cannot_ingest``); never probed, ``probe`` is null
#     (unchecked, never "ready"); after a detail probe, ``probe`` carries the outcome that probe
#     recorded on the row, so unreachable providers show as ``down``.
# Nothing is contacted: httpx and the database are doubles (support/health_doubles.py). A drifted
# golden is a behaviour decision to review (see the pipelines suite's support/golden_file.py), never a
# test to fix.

# ====== Standard Library Imports ======
import asyncio
import pathlib
import uuid
from types import SimpleNamespace
from typing import Any

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.build import PipelineBuilder
from shared_libs.pipelines.ingest import IngestPipeline
from shared_libs.pipelines.search import SearchPipeline
from shared_libs.pipelines.validation import GraphValidator

# ====== Local Project Imports ======
from ..pipelines.support.golden_file import GoldenFile
from .support.health_doubles import (
    PROBE_ANSWERS,
    FakeHealthDatabase,
    ProbeAnswer,
    ProbingProviders,
)

HEALTH_GOLDEN = GoldenFile(
    "collection_health.json", directory=pathlib.Path(__file__).resolve().parent / "goldens"
)

COLLECTION_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
VECTOR_COUNTS = [0, 42]


def _collections() -> dict[str, SimpleNamespace]:
    """The two collection rows probed: the stock default and an explicit preset pair."""
    standard = IngestPipeline.preset_blob("standard").model_dump(mode="json")
    rerank = SearchPipeline.preset_blob("hybrid_rerank").model_dump(mode="json")
    return {
        "stock_default": SimpleNamespace(
            id=COLLECTION_ID, pipeline=None, search=None, health_probe=None
        ),
        "standard_hybrid_rerank": SimpleNamespace(
            id=COLLECTION_ID, pipeline=standard, search=rerank, health_probe=None
        ),
    }


def _service(database: object) -> Any:
    """The real CollectionHealthService on the fake database (no egress allowlist, as by default)."""
    from backend.libs.health import CollectionHealthService  # noqa: PLC0415 — app/ on path in conftest

    return CollectionHealthService(database, PipelineBuilder(), GraphValidator())


def _provider_view(provider: dict[str, Any]) -> dict[str, Any]:
    """A probe result without its wall-clock latency (only whether one was measured)."""
    view = {key: value for key, value in provider.items() if key != "latency_ms"}
    view["latency_measured"] = provider["latency_ms"] is not None
    return view


@pytest.mark.parametrize("vector_count", VECTOR_COUNTS)
@pytest.mark.parametrize("answer", PROBE_ANSWERS, ids=lambda answer: answer.name)
@pytest.mark.parametrize("collection_name", list(_collections()))
def test_health_detail_matches_its_golden(
    monkeypatch: pytest.MonkeyPatch, collection_name: str, answer: ProbeAnswer, vector_count: int
) -> None:
    providers = ProbingProviders(answer)
    providers.install(monkeypatch)
    database = FakeHealthDatabase(_collections()[collection_name], vector_count=vector_count)

    response = asyncio.run(_service(database).check(COLLECTION_ID))

    served = response.model_dump(mode="json")
    HEALTH_GOLDEN.check(
        f"detail.{collection_name}.{answer.name}.vectors={vector_count}",
        {
            "verdict": served["verdict"],
            "reason": served["reason"],
            "ingest": {
                "buildable": served["ingest"]["buildable"],
                "providers": [_provider_view(p) for p in served["ingest"]["providers"]],
            },
            "search": {
                "buildable": served["search"]["buildable"],
                "search_operational": served["search"]["search_operational"],
                "providers": [_provider_view(p) for p in served["search"]["providers"]],
            },
            "probed_urls": sorted(set(providers.probed)),
        },
    )


@pytest.mark.parametrize("chunk_count", VECTOR_COUNTS)
@pytest.mark.parametrize("collection_name", list(_collections()))
def test_health_list_matches_its_golden(
    monkeypatch: pytest.MonkeyPatch, collection_name: str, chunk_count: int
) -> None:
    # Every provider is down: the list must still not probe anything (today it never does).
    providers = ProbingProviders(next(a for a in PROBE_ANSWERS if a.name == "refused"))
    providers.install(monkeypatch)
    collection = _collections()[collection_name]

    summaries = _service(
        FakeHealthDatabase(collection, vector_count=chunk_count)
    ).summarize_structural(
        [collection],
        doc_counts={COLLECTION_ID: 3 if chunk_count else 0},
        chunk_counts={COLLECTION_ID: chunk_count},
        last_ingests={},
    )

    HEALTH_GOLDEN.check(
        f"list.{collection_name}.chunks={chunk_count}",
        {
            "summary": summaries[COLLECTION_ID].model_dump(mode="json"),
            "probed_urls": providers.probed,
        },
    )


@pytest.mark.parametrize("chunk_count", VECTOR_COUNTS)
@pytest.mark.parametrize("answer", PROBE_ANSWERS, ids=lambda answer: answer.name)
@pytest.mark.parametrize("collection_name", list(_collections()))
def test_health_list_after_a_probe_matches_its_golden(
    monkeypatch: pytest.MonkeyPatch, collection_name: str, answer: ProbeAnswer, chunk_count: int
) -> None:
    # A detail probe records its outcome on the row; the list then serves it without probing.
    providers = ProbingProviders(answer)
    providers.install(monkeypatch)
    collection = _collections()[collection_name]
    service = _service(FakeHealthDatabase(collection, vector_count=chunk_count))
    asyncio.run(service.check(COLLECTION_ID))
    probed_by_detail = len(providers.probed)

    summary = service.summarize_structural(
        [collection],
        doc_counts={COLLECTION_ID: 3 if chunk_count else 0},
        chunk_counts={COLLECTION_ID: chunk_count},
        last_ingests={},
    )[COLLECTION_ID]

    served = summary.model_dump(mode="json")
    served["probe"]["checked_at"] = served["probe"]["checked_at"] is not None  # only its presence
    HEALTH_GOLDEN.check(
        f"list_after_probe.{collection_name}.{answer.name}.chunks={chunk_count}",
        {
            "summary": served,
            "stored_probe_outcome": collection.health_probe["outcome"],
            "probed_by_list": len(providers.probed) - probed_by_detail,
        },
    )
