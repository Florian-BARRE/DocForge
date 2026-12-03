# ====== Code Summary ======
# The fusion comparison's LOGIC against a scripted fake API (httpx.MockTransport) — no stack, and no
# measurement: the fake's rankings are invented to exercise the scoring, never quoted as results. It
# checks what the benchmark sends (formats, preset, the branch knob in the search blob, the fusion and
# rerank knobs per strategy) and how it scores what comes back (a hit counts only from the gold file,
# a PDF first on a slide question is counted, a failed search is a miss, a degraded rerank is named,
# the branch share comes from /metrics), plus the table the runner prints. The fake: support/. Run with:
# `uv run python -m pytest tests/rag_eval/test_fusion_benchmark.py`.

import httpx
import pytest

from tests.rag_eval.fusion_benchmark import FusionBenchmark, FusionStrategy
from tests.rag_eval.fusion_corpus import FusionCorpus, GoldKind
from tests.rag_eval.fusion_runner import FusionReportFormatter
from tests.rag_eval.harness import DocForgeClient
from tests.rag_eval.support.fake_api import FakeApi


def _benchmark(api: FakeApi, keep_collection: bool = False) -> FusionBenchmark:
    http = httpx.Client(transport=httpx.MockTransport(api.handle), base_url="http://api/api/v1")
    return FusionBenchmark(DocForgeClient("", "", http=http), keep_collection=keep_collection)


def test_the_collection_takes_both_formats_the_rerank_preset_and_the_branch_knob() -> None:
    api = FakeApi()
    report = _benchmark(api).run((FusionStrategy.RRF,))

    assert api.created["supported_formats"] == ["pptx", "pdf"]
    assert api.created["search_preset"] == "hybrid_rerank"
    retrieve = api.patched["search"]["nodes"][0]
    assert retrieve["config"] == {"measure_branch_contribution": True}
    assert len(api.uploads) == len(FusionCorpus.filenames())
    assert report.complete


def test_each_strategy_sends_its_own_fusion_and_rerank_knobs() -> None:
    api = FakeApi()
    _benchmark(api).run(tuple(FusionStrategy))

    sent = {(body["fusion"], body["rerank"]) for body in api.searches}
    assert sent == {("rrf", False), ("dbsf", False), ("rrf", True), ("dbsf", True)}
    assert {tuple(body["return_fields"]) for body in api.searches} == {("text", "filename")}


def test_only_a_hit_from_the_gold_file_counts_and_a_failed_search_is_a_miss() -> None:
    report = _benchmark(FakeApi()).run((FusionStrategy.RRF, FusionStrategy.RRF_RERANK))
    fusion, rerank = report.strategies
    queries = len(FusionCorpus.queries)
    slides = sum(query.kind is GoldKind.SLIDE for query in FusionCorpus.queries)

    # The decoy at rank 1 covers the evidence but comes from another file: the gold is at rank 2.
    assert fusion.overall.hit_at[1] == 0.0
    assert fusion.overall.mrr == pytest.approx((queries - 1) * 0.5 / queries)
    assert rerank.overall.hit_at[1] == pytest.approx((queries - 1) / queries)
    assert fusion.failed == rerank.failed == 1
    # The failing query is a slide one: it has no first hit, so it is not counted as PDF-first.
    assert fusion.pdf_first_on_slide == slides - 1
    assert rerank.pdf_first_on_slide == 0


def test_a_rerank_that_did_not_run_is_named_not_folded_into_the_numbers() -> None:
    report = _benchmark(FakeApi(rerank_works=False)).run((FusionStrategy.DBSF_RERANK,))
    (item,) = report.strategies

    assert item.rerank_degraded
    assert "rerank degraded" in FusionReportFormatter().render(report)


def test_the_branch_share_is_the_metrics_delta_of_the_strategy_run() -> None:
    report = _benchmark(FakeApi()).run((FusionStrategy.RRF, FusionStrategy.DBSF))

    for item in report.strategies:
        assert item.branches is not None
        assert item.branches.searches == len(FusionCorpus.queries)
        assert item.branches.both == pytest.approx(0.5)


def test_a_search_blob_without_a_retrieve_node_is_refused() -> None:
    with pytest.raises(ValueError, match="no retrieve node"):
        FusionBenchmark.with_branch_measure({"nodes": [{"id": "deliver", "family": "deliver"}]})


def test_the_table_has_one_row_per_strategy_and_flags_an_incomplete_ingestion() -> None:
    api = FakeApi()
    benchmark = _benchmark(api)
    report = benchmark.run(tuple(FusionStrategy))
    text = FusionReportFormatter().render(report)

    for strategy in FusionStrategy:
        assert f"| {strategy} |" in text
    assert "INCOMPLETE" not in text

    incomplete = type(report)(report.collection_id, report.documents, 1, report.strategies)
    assert "INCOMPLETE INGESTION" in FusionReportFormatter().render(incomplete)


def test_the_run_deletes_only_its_own_collection() -> None:
    api = FakeApi()
    _benchmark(api).run((FusionStrategy.RRF,))

    assert api.deleted == ["c1"]
    assert not api.listed  # no listing, so no purge of other bench collections


def test_keep_leaves_the_collection_for_inspection() -> None:
    api = FakeApi()
    _benchmark(api, keep_collection=True).run((FusionStrategy.RRF,))

    assert api.deleted == []


def test_a_failed_run_still_deletes_its_collection() -> None:
    api = FakeApi(upload_fails=True)

    with pytest.raises(httpx.HTTPStatusError):
        _benchmark(api).run((FusionStrategy.RRF,))
    assert api.deleted == ["c1"]
