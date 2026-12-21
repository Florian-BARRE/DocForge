# ====== Code Summary ======
# The -gpu image's build step that bakes the GPU OCR's weights (worker/scripts/prefetch_gpu_ocr.py):
# it starts docling's RapidOCR stage exactly as the parse's GPU plan does (torch backend, library-
# managed models), returns the torch checkpoints RapidOCR stored, and fails the build (exit 1) when
# the download fails or stores nothing. The Dockerfile runs it in the -gpu image only, as the user
# who owns the venv. Docling and RapidOCR are faked: no download, no torch.

import importlib.util
import pathlib
import sys
from types import ModuleType, SimpleNamespace

import pytest
from worker_process_env import WORKER_ROOT

from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base import OcrBackend

_SCRIPT = WORKER_ROOT / "scripts" / "prefetch_gpu_ocr.py"
_DOCKERFILE = WORKER_ROOT / "Dockerfile"


def _load_script() -> ModuleType:
    """Import the build script from its file (it is run as a script, never imported by the app)."""
    spec = importlib.util.spec_from_file_location("prefetch_gpu_ocr_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_ocr_stack(
    monkeypatch: pytest.MonkeyPatch,
    models_dir: pathlib.Path,
    stores: list[str],
    error: Exception | None = None,
) -> list[dict]:
    """Fake rapidocr (its models dir) and docling's RapidOcrModel, which "downloads" ``stores``."""
    built: list[dict] = []
    models_dir.mkdir()

    class _RapidOcrModel:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)
            if error is not None:
                raise error
            for name in stores:
                (models_dir / name).write_bytes(b"weights")

    def _module(name: str, **attrs: object) -> None:
        module = ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        monkeypatch.setitem(sys.modules, name, module)

    _module("rapidocr", __file__=str(models_dir.parent / "__init__.py"))
    _module("docling")
    _module("docling.datamodel")
    _module("docling.datamodel.accelerator_options", AcceleratorOptions=SimpleNamespace)
    _module("docling.datamodel.pipeline_options", RapidOcrOptions=SimpleNamespace)
    _module("docling.models.stages.ocr.rapid_ocr_model", RapidOcrModel=_RapidOcrModel)
    return built


def test_the_prefetch_backend_is_the_one_the_gpu_plan_runs() -> None:
    assert _load_script().GPU_OCR_BACKEND == OcrBackend.TORCH.value


def test_the_prefetch_starts_the_parse_ocr_and_returns_the_stored_weights(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    stored = ["PP-OCRv6_det_small.pth", "PP-OCRv6_rec_small.pth"]
    built = _fake_ocr_stack(monkeypatch, tmp_path / "models", stored)
    script = _load_script()
    checkpoints = script.GpuOcrPrefetch().run()
    assert [path.name for path in checkpoints] == stored
    (kwargs,) = built
    # The parse's GPU options, library-managed models (RapidOCR's own dir), read on the CPU.
    assert kwargs["enabled"] is True and kwargs["artifacts_path"] is None
    assert kwargs["options"].backend == "torch"
    assert kwargs["accelerator_options"].device == "cpu"
    assert script.main() == 0


def test_no_weights_stored_fails_the_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    _fake_ocr_stack(monkeypatch, tmp_path / "models", stores=["PP-OCRv6_det_small.onnx"])
    script = _load_script()
    with pytest.raises(RuntimeError, match="no torch checkpoint"):
        script.GpuOcrPrefetch().run()
    assert script.main() == 1


def test_a_failed_download_fails_the_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    _fake_ocr_stack(monkeypatch, tmp_path / "models", [], error=OSError("model host unreachable"))
    assert _load_script().main() == 1


def test_the_gpu_image_runs_the_prefetch_as_the_venv_owner() -> None:
    """In the runtime stage (it has the GL libraries OpenCV loads), as appuser (who owns /opt/venv),
    only for TORCH_VARIANT=gpu, with the script copied alone BEFORE the rest of the code: a code
    change must keep the weights layer cached, not download the weights again."""
    text = _DOCKERFILE.read_text(encoding="utf-8")
    runtime = text[text.index("AS runtime") :]
    script_copy = (
        "COPY --chown=appuser:appuser worker/scripts/prefetch_gpu_ocr.py "
        "/app/worker/scripts/prefetch_gpu_ocr.py"
    )
    run_line = 'RUN if [ "${TORCH_VARIANT}" = "gpu" ]; then python /app/worker/scripts/prefetch_gpu_ocr.py; fi'
    assert run_line in runtime and script_copy in runtime
    position = runtime.index(run_line)
    assert runtime.index("ARG TORCH_VARIANT") < position
    assert runtime.index("COPY --from=py-build --chown=appuser:appuser /opt/venv") < position
    assert runtime.index(script_copy) < position
    assert position < runtime.index("COPY --chown=appuser:appuser shared /app/shared")
    assert position < runtime.index("COPY --chown=appuser:appuser worker /app/worker")
    assert runtime.rindex("USER appuser", 0, position) > runtime.rfind("USER root", 0, position)
