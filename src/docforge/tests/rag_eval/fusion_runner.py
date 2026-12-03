# ====== Code Summary ======
# CLI entry point of the fusion comparison (fusion_benchmark.py): runs the slides + PDF corpus against
# a RUNNING stack under rrf, dbsf, rrf+rerank and dbsf+rerank and prints one Markdown table (hit@k
# and MRR overall and per answer location, PDF-first on slide questions, branch shares). It measures
# only: no product default changes. Without a reachable, authenticated stack it says so and exits 2;
# an incomplete ingestion or a degraded rerank is printed as such, never as a ranking result. It
# deletes only the collection it created (kept with --keep), never other bench collections. Usage:
#
#   DOCFORGE_TOKEN=... uv run python -m tests.rag_eval.fusion_runner [--limit 10] [--no-branches]
#                                                                    [--keep]

# ====== Standard Library Imports ======
import argparse
import sys

# ====== Local Project Imports ======
from tests.rag_eval.fusion_benchmark import KS, FusionBenchmark, FusionReport, StrategyReport
from tests.rag_eval.fusion_corpus import FusionCorpus, GoldKind
from tests.rag_eval.harness import client_from_env


class FusionReportFormatter:
    """Renders a ``FusionReport`` as the Markdown table a pull request or a decision quotes."""

    _HEADER = (
        "| strategy | hit@1 | hit@5 | hit@10 | MRR | slide hit@5 | slide MRR | PDF hit@5 | PDF MRR "
        "| PDF first on slide questions | branches both / dense / sparse | notes |"
    )

    def render(self, report: FusionReport) -> str:
        """
        The whole report: the corpus line, the table, then any reason the numbers are not a measure.

        Args:
            report (FusionReport): The comparison run.

        Returns:
            str: Markdown text.
        """
        slides = sum(query.kind is GoldKind.SLIDE for query in FusionCorpus.queries)
        lines = [
            f"Corpus: {report.ingested}/{report.documents} documents ingested, "
            f"{len(FusionCorpus.queries)} judged queries ({slides} answered by a slide), "
            f"collection {report.collection_id}.",
            "",
            self._HEADER,
            "|" + "---|" * self._HEADER.count(" | ") + "---|",
        ]
        lines += [self.__row(strategy, slides) for strategy in report.strategies]
        if not report.complete:
            lines += ["", "INCOMPLETE INGESTION: the table does not measure the ranking."]
        return "\n".join(lines)

    @staticmethod
    def __row(item: StrategyReport, slides: int) -> str:
        """One strategy's table row."""
        overall, slide, pdf = item.overall, item.by_kind[GoldKind.SLIDE], item.by_kind[GoldKind.PDF]
        branches = (
            f"{item.branches.both:.2f} / {item.branches.dense_only:.2f} / "
            f"{item.branches.sparse_only:.2f}"
            if item.branches
            else "not measured"
        )
        notes = []
        if item.failed:
            notes.append(f"{item.failed} searches failed (scored as misses)")
        if item.rerank_degraded:
            notes.append(f"rerank degraded (score_kind {', '.join(item.score_kinds)})")
        cells = [
            str(item.strategy),
            f"{overall.hit_at[1]:.3f}",
            f"{overall.hit_at[5]:.3f}",
            f"{overall.hit_at[10]:.3f}",
            f"{overall.mrr:.3f}",
            f"{slide.hit_at[5]:.3f}",
            f"{slide.mrr:.3f}",
            f"{pdf.hit_at[5]:.3f}",
            f"{pdf.mrr:.3f}",
            f"{item.pdf_first_on_slide}/{slides}",
            branches,
            "; ".join(notes) or "-",
        ]
        return "| " + " | ".join(cells) + " |"


def main(argv: list[str] | None = None) -> int:
    """Parse the flags, run the comparison and print its table; the exit code says if it measured."""
    parser = argparse.ArgumentParser(description="DocForge fusion comparison (slides + PDFs).")
    parser.add_argument("--limit", type=int, default=max(KS), help="Hits retrieved per query.")
    parser.add_argument(
        "--no-branches",
        action="store_true",
        help="Leave measure_branch_contribution off (no extra probe queries, no /metrics read).",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Leave the run's collection for inspection (deleted at the end by default).",
    )
    args = parser.parse_args(argv)
    if args.limit < max(KS):
        parser.error(f"--limit must be at least {max(KS)} (the deepest hit@k reported)")

    client = client_from_env()
    if client is None:
        print(
            "DOCFORGE_TOKEN is unset or the API is unreachable: this comparison needs a running "
            "stack (see tests/rag_eval/README.md).",
            file=sys.stderr,
        )
        return 2
    try:
        report = FusionBenchmark(
            client,
            limit=args.limit,
            measure_branches=not args.no_branches,
            keep_collection=args.keep,
        ).run()
    finally:
        client.close()
    print(FusionReportFormatter().render(report))
    return 0 if report.complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
