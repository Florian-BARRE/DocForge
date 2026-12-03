# ====== Code Summary ======
# The fusion corpus is a valid set of judgments — pure, no stack. Each query's evidence is verbatim
# in its gold document and covered by NO slide or paragraph of another document, so a measured hit
# can only be the gold one; the split leans to slide answers (the shape being measured) and every
# text is ASCII (the stdlib PDF writer's font encoding). Run with:
# `uv run python -m pytest tests/rag_eval/test_fusion_corpus.py`.

import pytest

from tests.rag_eval.fusion_corpus import FusionCorpus, GoldKind
from tests.rag_eval.metrics import covers


def _units() -> list[tuple[str, str]]:
    """(filename, text) of every slide and every report paragraph — a chunk at its smallest."""
    units = [
        (deck.filename, " ".join((slide.title, *slide.bullets)))
        for deck in FusionCorpus.decks
        for slide in deck.slides
    ]
    units += [
        (report.filename, paragraph)
        for report in FusionCorpus.reports
        for section in report.sections
        for paragraph in section.paragraphs
    ]
    return units


def test_the_corpus_holds_20_to_30_queries_mostly_answered_by_slides() -> None:
    queries = FusionCorpus.queries
    slides = [query for query in queries if query.kind is GoldKind.SLIDE]

    assert 20 <= len(queries) <= 30
    assert len(slides) > len(queries) / 2
    assert len({query.question for query in queries}) == len(queries)


def test_documents_have_unique_names_and_the_right_extension() -> None:
    names = FusionCorpus.filenames()

    assert len(set(names)) == len(names)
    assert all(deck.filename.endswith(".pptx") for deck in FusionCorpus.decks)
    assert all(report.filename.endswith(".pdf") for report in FusionCorpus.reports)


@pytest.mark.parametrize("query", FusionCorpus.queries, ids=lambda query: query.question)
def test_each_evidence_is_in_its_gold_document_of_the_declared_kind(query) -> None:
    assert query.evidence in FusionCorpus.text_of(query.filename)
    expected = ".pptx" if query.kind is GoldKind.SLIDE else ".pdf"
    assert query.filename.endswith(expected)


@pytest.mark.parametrize("query", FusionCorpus.queries, ids=lambda query: query.question)
def test_no_other_document_covers_the_evidence(query) -> None:
    others = [text for filename, text in _units() if filename != query.filename]

    assert not [text for text in others if covers(text, query.evidence)]


def test_every_text_is_ascii() -> None:
    for filename in FusionCorpus.filenames():
        assert FusionCorpus.text_of(filename).isascii(), filename


def test_an_unknown_document_is_a_named_error() -> None:
    with pytest.raises(KeyError, match="no document named"):
        FusionCorpus.text_of("missing.pdf")
