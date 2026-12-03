# ====== Code Summary ======
# The stdlib PDF and PPTX writers produce files a reader opens and whose text is the corpus's — no
# stack. The PDF goes through pypdf (a project dependency) and every paragraph's words must come back
# from its text layer; the PPTX is unzipped and its slide XML read back in order, with the title and
# body placeholders an Office reader keys on. Both are deterministic. Run with:
# `uv run python -m pytest tests/rag_eval/test_document_writers.py`.

import io
import zipfile
from xml.etree import ElementTree

import pypdf
import pytest

from tests.rag_eval.fusion_corpus import FusionCorpus
from tests.rag_eval.fusion_documents import Report, ReportSection, Slide, SlideDeck
from tests.rag_eval.metrics import covers
from tests.rag_eval.pdf_writer import PdfWriter
from tests.rag_eval.pptx_writer import PptxWriter

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


@pytest.mark.parametrize("report", FusionCorpus.reports, ids=lambda report: report.filename)
def test_pdf_text_layer_carries_every_paragraph(report: Report) -> None:
    reader = pypdf.PdfReader(io.BytesIO(PdfWriter().render(report)), strict=True)
    text = "\n".join(page.extract_text() for page in reader.pages)

    assert report.title in text
    for section in report.sections:
        assert section.heading in text
        for paragraph in section.paragraphs:
            assert covers(text, paragraph, threshold=1.0)


def test_pdf_breaks_a_long_report_across_pages_and_escapes_parentheses() -> None:
    long = Report(
        "long.pdf",
        "Long (test) report",
        tuple(ReportSection(f"Section {i}", ("word " * 200,)) for i in range(8)),
    )
    reader = pypdf.PdfReader(io.BytesIO(PdfWriter().render(long)), strict=True)

    assert len(reader.pages) > 1
    assert "Long (test) report" in reader.pages[0].extract_text()


def test_pdf_refuses_text_its_font_cannot_carry() -> None:
    report = Report("x.pdf", "Café", ())

    with pytest.raises(ValueError, match="only carries ASCII"):
        PdfWriter().render(report)


def test_pdf_and_pptx_bytes_are_deterministic() -> None:
    report, deck = FusionCorpus.reports[0], FusionCorpus.decks[0]

    assert PdfWriter().render(report) == PdfWriter().render(report)
    assert PptxWriter().render(deck) == PptxWriter().render(deck)


@pytest.mark.parametrize("deck", FusionCorpus.decks, ids=lambda deck: deck.filename)
def test_pptx_slides_read_back_in_order_with_title_and_body(deck: SlideDeck) -> None:
    archive = zipfile.ZipFile(io.BytesIO(PptxWriter().render(deck)))
    types = archive.read("[Content_Types].xml").decode()

    for index, slide in enumerate(deck.slides, start=1):
        assert f"/ppt/slides/slide{index}.xml" in types
        root = ElementTree.fromstring(archive.read(f"ppt/slides/slide{index}.xml"))
        shapes = root.iter(f"{_P}sp")
        title, body = ([run.text for run in shape.iter(f"{_A}t")] for shape in shapes)
        assert title == [slide.title]
        assert body == list(slide.bullets)
        placeholder = root.find(f".//{_P}ph")
        assert placeholder is not None and placeholder.get("type") == "title"


def test_pptx_escapes_xml_special_characters() -> None:
    deck = SlideDeck("x.pptx", "x", (Slide("R&D <plan>", ("a < b & c",)),))
    archive = zipfile.ZipFile(io.BytesIO(PptxWriter().render(deck)))
    root = ElementTree.fromstring(archive.read("ppt/slides/slide1.xml"))

    assert [run.text for run in root.iter(f"{_A}t")] == ["R&D <plan>", "a < b & c"]
