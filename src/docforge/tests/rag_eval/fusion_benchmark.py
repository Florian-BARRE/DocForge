# ====== Code Summary ======
# The fusion comparison: how the dense+sparse fusion strategy and the cross-encoder rerank rank slides
# against long PDFs. ONE collection is built on the product-default ingestion (with the harness's
# CPU-safe embed) and the stock "hybrid_rerank" search preset, the fictitious decks and reports are
# ingested once, then every judged query runs under each strategy through the per-request knobs the
# search API already has (`fusion` = rrf | dbsf, `rerank` = false | true). Nothing in the product
# changes: the knobs only tune one request. With `measure_branch_contribution` switched on in that
# collection's own search blob, each strategy also reports the dense/sparse share of the fused pool,
# read from the API's /metrics. A hit is relevant only when it comes from the gold file AND covers the
# gold evidence; a rerank that degraded to the fusion order is reported, never folded silently.

# ====== Standard Library Imports ======
import copy
from dataclasses import dataclass
from enum import StrEnum

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Local Project Imports ======
from tests.rag_eval.branch_contribution import BranchContribution, BranchContributionReader
from tests.rag_eval.fusion_corpus import FusionCorpus, GoldKind, JudgedQuery
from tests.rag_eval.harness import BENCH_PREFIX, DocForgeClient
from tests.rag_eval.metrics import Aggregate, QueryResult, aggregate, evaluate_query
from tests.rag_eval.pdf_writer import PdfWriter
from tests.rag_eval.pptx_writer import PptxWriter

_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_RERANK_KIND = "cross_encoder_rerank"
KS = (1, 3, 5, 10)


class FusionStrategy(StrEnum):
    """The four rankings compared: each fusion, without and with the cross-encoder rerank."""

    RRF = "rrf"
    DBSF = "dbsf"
    RRF_RERANK = "rrf+rerank"
    DBSF_RERANK = "dbsf+rerank"

    @property
    def fusion(self) -> str:
        """The ``fusion`` request knob of this strategy."""
        return self.value.split("+")[0]

    @property
    def rerank(self) -> bool:
        """The ``rerank`` request knob of this strategy."""
        return self.value.endswith("+rerank")


@dataclass(frozen=True)
class StrategyReport:
    """
    The outcome of every judged query under one strategy.

    Attributes:
        strategy (FusionStrategy): The strategy measured.
        overall (Aggregate): hit@k and MRR over every query.
        by_kind (dict[GoldKind, Aggregate]): The same, split by where the answer lives.
        pdf_first_on_slide (int): Slide-answered queries whose FIRST hit came from a PDF.
        failed (int): Queries whose search kept failing (scored as misses).
        score_kinds (tuple[str, ...]): The distinct ``score_kind`` values the API answered.
        branches (BranchContribution | None): The dense/sparse share of the fused pool, or None
            when it was not measured.
    """

    strategy: FusionStrategy
    overall: Aggregate
    by_kind: dict[GoldKind, Aggregate]
    pdf_first_on_slide: int
    failed: int
    score_kinds: tuple[str, ...]
    branches: BranchContribution | None

    @property
    def rerank_degraded(self) -> bool:
        """True when a rerank strategy got answers not scored by the cross-encoder."""
        return self.strategy.rerank and any(kind != _RERANK_KIND for kind in self.score_kinds)


@dataclass(frozen=True)
class FusionReport:
    """One comparison run: the ingestion counts and one report per strategy."""

    collection_id: str
    documents: int
    ingested: int
    strategies: tuple[StrategyReport, ...]

    @property
    def complete(self) -> bool:
        """Every document was ingested — otherwise the numbers are not a measure of ranking."""
        return self.ingested == self.documents


class FusionBenchmark(LoggerClass):
    """Ingests the slides + PDF corpus once and scores every judged query under each strategy."""

    def __init__(
        self,
        client: DocForgeClient,
        limit: int = 10,
        measure_branches: bool = True,
        keep_collection: bool = False,
    ):
        """
        Args:
            client (DocForgeClient): The API client.
            limit (int): Hits retrieved per query.
            measure_branches (bool): Switch the collection's ``measure_branch_contribution`` on and
                read the branch shares from /metrics.
            keep_collection (bool): Leave the run's collection for inspection instead of deleting
                it at the end.
        """
        LoggerClass.__init__(self)
        self._client = client
        self._limit = limit
        self._measure_branches = measure_branches
        self._keep_collection = keep_collection

    def run(self, strategies: tuple[FusionStrategy, ...] = tuple(FusionStrategy)) -> FusionReport:
        """
        Build the collection, ingest the corpus and score each strategy.

        The run deletes only the collection it created, at the end and also on failure (unless
        ``keep_collection``); it never touches any other collection of the target.

        Args:
            strategies (tuple[FusionStrategy, ...]): The strategies to compare, in order.

        Returns:
            FusionReport: The counts and one report per strategy.
        """
        # 1. One collection, the corpus ingested once (every strategy ranks the same chunks).
        self.logger.info(f"START fusion comparison (strategies={len(strategies)})")
        collection_id = self.__create_collection()
        try:
            if self._measure_branches:
                self.__enable_branch_measure(collection_id)
            ingested = self.__ingest(collection_id)
            documents = len(FusionCorpus.filenames())
            self.logger.info(f"Ingested {ingested}/{documents} documents into {collection_id}")
            # 2. The same queries under each strategy.
            reports = tuple(self.__score(collection_id, strategy) for strategy in strategies)
        finally:
            # 3. Only this run's collection is removed; any other bench collection stays.
            if not self._keep_collection:
                self._client.delete_collection(collection_id)
        self.logger.info(
            f"END fusion comparison (collection={collection_id}, kept={self._keep_collection})"
        )
        return FusionReport(collection_id, documents, ingested, reports)

    @staticmethod
    def with_branch_measure(search: dict) -> dict:
        """
        A copy of a search blob whose hybrid retrieve node measures the branch contribution.

        Args:
            search (dict): The collection's stored search blob.

        Returns:
            dict: The same blob, ``measure_branch_contribution`` on in every retrieve node.

        Raises:
            ValueError: The blob holds no retrieve node (nothing would be measured).
        """
        blob = copy.deepcopy(search)
        pending = [blob]
        found = 0
        while pending:
            node = pending.pop()
            pending.extend(node.get("nodes", []))
            if "body" in node:
                pending.append(node["body"])
            if node.get("family") == "retrieve":
                node["config"] = {**node.get("config", {}), "measure_branch_contribution": True}
                found += 1
        if not found:
            raise ValueError("the search blob has no retrieve node to measure")
        return blob

    def __create_collection(self) -> str:
        """Create the comparison collection: default ingestion, hybrid + rerank search."""
        collection_id = self._client.create_collection(
            f"{BENCH_PREFIX}fusion · slides+pdf · {len(FusionCorpus.filenames())} docs",
            self._client.chunk_blob(None, None),
            supported_formats=("pptx", "pdf"),
            search_preset="hybrid_rerank",
        )
        return collection_id

    def __enable_branch_measure(self, collection_id: str) -> None:
        """Switch ``measure_branch_contribution`` on in the collection's own search blob."""
        search = self._client.get_collection(collection_id)["search"]
        self._client.update_search(collection_id, self.with_branch_measure(search))

    def __ingest(self, collection_id: str) -> int:
        """Upload every deck and report, then wait for the whole batch."""
        jobs = [
            self._client.upload_file(collection_id, deck.filename, PptxWriter().render(deck), _PPTX)
            for deck in FusionCorpus.decks
        ]
        jobs += [
            self._client.upload_file(
                collection_id, report.filename, PdfWriter().render(report), "application/pdf"
            )
            for report in FusionCorpus.reports
        ]
        return self._client.wait_all(jobs)

    def __score(self, collection_id: str, strategy: FusionStrategy) -> StrategyReport:
        """Run every judged query under one strategy and score the rankings."""
        self.logger.info(f"START strategy (name={strategy})")
        before = self._client.metrics_text() if self._measure_branches else None
        results: list[tuple[JudgedQuery, QueryResult]] = []
        pdf_first = failed = 0
        kinds: set[str] = set()
        for query in FusionCorpus.queries:
            payload = self._client.search_payload(
                collection_id,
                {
                    "query": query.question,
                    "limit": self._limit,
                    "fusion": strategy.fusion,
                    "rerank": strategy.rerank,
                    "return_fields": ["text", "filename"],
                },
            )
            hits = (payload or {}).get("hits", [])
            failed += payload is None
            if payload is not None:
                kinds.add(payload.get("score_kind", ""))
            # A hit from another file never counts, even when its text happens to cover the evidence.
            ranked = [
                (hit.get("text") or "") if hit.get("filename") == query.filename else ""
                for hit in hits
            ]
            results.append((query, evaluate_query(ranked, [query.evidence])))
            first = hits[0].get("filename", "") if hits else ""
            pdf_first += query.kind is GoldKind.SLIDE and first.endswith(".pdf")
        after = self._client.metrics_text() if self._measure_branches else None
        branches = BranchContributionReader.between(before, after) if before and after else None
        self.logger.info(f"END strategy (name={strategy}, failed={failed})")
        return StrategyReport(
            strategy=strategy,
            overall=aggregate([result for _, result in results], KS),
            by_kind={
                kind: aggregate([result for query, result in results if query.kind is kind], KS)
                for kind in GoldKind
            },
            pdf_first_on_slide=pdf_first,
            failed=failed,
            score_kinds=tuple(sorted(kinds)),
            branches=branches,
        )


__all__ = ["FusionBenchmark", "FusionReport", "FusionStrategy", "KS", "StrategyReport"]
