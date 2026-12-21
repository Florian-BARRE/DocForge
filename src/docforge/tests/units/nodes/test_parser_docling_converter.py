# ====== Code Summary ======
# The standard Docling parser's converter build: the OCR / table knobs reach PdfPipelineOptions, the
# OCR, layout and table batches run one page at a time (a multi-page scan's peak RSS stays under the
# parse watchdog, #163), and the devices are explicit: with a GPU the torch models AND the OCR
# (RapidOCR's torch backend) run on "cuda"; without one everything stays on the CPU with docling's
# default OCR; a GPU OCR that cannot start falls back to the CPU OCR instead of failing the parse.
# Fake `docling.*` modules are injected only for the `_build_converter` call, as for the granite
# node, so the test stays offline; the device plan is pinned (no real torch probe).

import sys
from types import ModuleType, SimpleNamespace

import pytest

from shared_libs.pipelines.ingest.nodes.parse.parser.docling.config import ParserDoclingConfig
from shared_libs.pipelines.ingest.nodes.parse.parser.docling.core import ParserDoclingNode
from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base import (
    BaseDoclingParserNode,
    DoclingDevicePlan,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.device import CudaStatus

_GPU = CudaStatus(available=True, detail="Tesla V100, torch 2.13.0+cu126")
_CPU = CudaStatus(available=False, detail="no CUDA GPU visible to torch 2.13.0+cpu")


def _install_fake_docling(
    monkeypatch: pytest.MonkeyPatch,
    captured: dict,
    status: CudaStatus = _CPU,
    init_error: Exception | None = None,
) -> None:
    """Inject fake docling.* modules (lazy imports resolve and are captured) and pin the device plan.

    Every DocumentConverter built is appended to ``captured["built"]``; ``initialize_pipeline``
    raises ``init_error`` (once) when given, as a GPU OCR whose weights cannot be fetched would.
    """
    monkeypatch.setattr(
        BaseDoclingParserNode, "_device_plan_cache", DoclingDevicePlan.for_status(status)
    )
    captured["built"] = []
    errors = [init_error] if init_error is not None else []

    def _module(name: str, **attrs: object) -> ModuleType:
        mod = ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    class _DocumentConverter:
        def __init__(self, format_options: dict) -> None:
            captured["format_options"] = format_options
            captured["built"].append(self)

        def initialize_pipeline(self, _format: str) -> None:
            if errors:
                raise errors.pop()

    class _PdfFormatOption(SimpleNamespace):
        pass

    class _PdfPipelineOptions(SimpleNamespace):
        """Docling's defaults for the fields under test: batches of 4 pages, the auto OCR."""

        def __init__(self) -> None:
            super().__init__(
                ocr_batch_size=4, layout_batch_size=4, table_batch_size=4, ocr_options="auto"
            )

    _module("docling", datamodel=None, document_converter=None)
    _module("docling.datamodel")
    _module("docling.datamodel.accelerator_options", AcceleratorOptions=SimpleNamespace)
    _module("docling.datamodel.base_models", InputFormat=SimpleNamespace(PDF="pdf"))
    _module(
        "docling.datamodel.pipeline_options",
        PdfPipelineOptions=_PdfPipelineOptions,
        RapidOcrOptions=SimpleNamespace,
    )
    _module(
        "docling.document_converter",
        DocumentConverter=_DocumentConverter,
        PdfFormatOption=_PdfFormatOption,
    )


def _options(captured: dict) -> SimpleNamespace:
    """The pipeline options of the LAST converter built."""
    return captured["format_options"]["pdf"].pipeline_options


def test_build_converter_runs_ocr_layout_and_tables_one_page_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batches of 1 instead of docling's 4: a lower multi-page peak RSS, the same output."""
    captured: dict = {}
    _install_fake_docling(monkeypatch, captured)

    node = ParserDoclingNode(id="p", config=ParserDoclingConfig())
    node._build_converter()

    options = _options(captured)
    assert options.ocr_batch_size == 1
    assert options.layout_batch_size == 1
    assert options.table_batch_size == 1


@pytest.mark.parametrize(("do_ocr", "do_table_structure"), [(True, False), (False, True)])
def test_build_converter_applies_the_ocr_and_table_knobs(
    monkeypatch: pytest.MonkeyPatch, do_ocr: bool, do_table_structure: bool
) -> None:
    """The node's Config axes land on the PDF pipeline options unchanged."""
    captured: dict = {}
    _install_fake_docling(monkeypatch, captured)

    config = ParserDoclingConfig(do_ocr=do_ocr, do_table_structure=do_table_structure)
    ParserDoclingNode(id="p", config=config)._build_converter()

    options = _options(captured)
    assert options.do_ocr is do_ocr
    assert options.do_table_structure is do_table_structure


def test_with_a_gpu_the_models_and_the_ocr_run_on_cuda(monkeypatch: pytest.MonkeyPatch) -> None:
    """Layout/table on "cuda", and RapidOCR on its torch backend (the image's CUDA 12.6 torch)."""
    captured: dict = {}
    _install_fake_docling(monkeypatch, captured, status=_GPU)

    ParserDoclingNode(id="p", config=ParserDoclingConfig())._build_converter()

    options = _options(captured)
    assert options.accelerator_options.device == "cuda"
    assert options.ocr_options.backend == "torch"
    assert len(captured["built"]) == 1


def test_without_a_gpu_everything_stays_on_the_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CPU image keeps docling's default OCR (RapidOCR on onnxruntime): unchanged behaviour."""
    captured: dict = {}
    _install_fake_docling(monkeypatch, captured, status=_CPU)

    ParserDoclingNode(id="p", config=ParserDoclingConfig())._build_converter()

    options = _options(captured)
    assert options.accelerator_options.device == "cpu"
    assert options.ocr_options == "auto"


def test_a_gpu_ocr_that_cannot_start_falls_back_to_the_cpu_ocr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No egress to the OCR weights' host (or a CUDA error): the parse still runs, OCR on CPU."""
    captured: dict = {}
    _install_fake_docling(
        monkeypatch, captured, status=_GPU, init_error=OSError("Failed to download")
    )

    ParserDoclingNode(id="p", config=ParserDoclingConfig())._build_converter()

    options = _options(captured)
    assert len(captured["built"]) == 2
    assert options.accelerator_options.device == "cuda"
    assert options.ocr_options == "auto"


def test_the_gpu_ocr_is_not_started_when_ocr_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """do_ocr off: no OCR to start, no early pipeline load, a single converter."""
    captured: dict = {}
    _install_fake_docling(
        monkeypatch, captured, status=_GPU, init_error=AssertionError("must not initialise")
    )

    ParserDoclingNode(id="p", config=ParserDoclingConfig(do_ocr=False))._build_converter()

    assert len(captured["built"]) == 1
    assert _options(captured).accelerator_options.device == "cuda"
