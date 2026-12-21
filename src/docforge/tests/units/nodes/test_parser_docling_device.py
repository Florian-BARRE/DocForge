# ====== Code Summary ======
# Where the docling parse runs: the device plan (GPU -> torch models and OCR on "cuda"; no GPU ->
# everything on the CPU with the onnxruntime OCR; the CPU-OCR fallback), the in-subprocess torch probe
# (fake torch modules: CUDA usable, a CPU build, no torch, a broken driver) and the worker's torch-free
# startup probe (fake /dev and /proc trees, the torch build tag).

import pathlib
from types import ModuleType, SimpleNamespace

import pytest

from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.device import (
    CudaStatus,
    DoclingDevicePlan,
    NvidiaDriverProbe,
    OcrBackend,
    TorchCudaProbe,
)

# ==================== DoclingDevicePlan ====================


def test_a_usable_gpu_puts_the_models_and_the_ocr_on_cuda() -> None:
    plan = DoclingDevicePlan.for_status(CudaStatus(available=True, detail="Tesla V100"))

    assert (plan.device, plan.ocr_backend, plan.ocr_device) == ("cuda", OcrBackend.TORCH, "cuda")
    assert plan.gpu_ocr
    assert plan.describe() == (
        "layout=cuda, table=cuda, vlm=cuda, ocr=rapidocr/torch on cuda (Tesla V100)"
    )


def test_no_gpu_keeps_everything_on_the_cpu() -> None:
    plan = DoclingDevicePlan.for_status(CudaStatus(available=False, detail="torch not installed"))

    assert (plan.device, plan.ocr_backend, plan.ocr_device) == (
        "cpu",
        OcrBackend.ONNXRUNTIME,
        "cpu",
    )
    assert not plan.gpu_ocr


def test_the_cpu_ocr_fallback_keeps_the_models_on_the_gpu() -> None:
    plan = DoclingDevicePlan.for_status(CudaStatus(available=True, detail="gpu")).with_cpu_ocr()

    assert (plan.device, plan.ocr_backend, plan.ocr_device) == (
        "cuda",
        OcrBackend.ONNXRUNTIME,
        "cpu",
    )
    assert "ocr=rapidocr/onnxruntime on cpu" in plan.describe()


# ==================== TorchCudaProbe (inside the parse subprocess) ====================


def _fake_torch(built: bool = True, available: bool = True, name: str = "Tesla V100") -> ModuleType:
    torch = ModuleType("torch")
    torch.__version__ = "2.13.0+cu126" if built else "2.13.0+cpu"
    torch.backends = SimpleNamespace(cuda=SimpleNamespace(is_built=lambda: built))
    torch.cuda = SimpleNamespace(is_available=lambda: available, get_device_name=lambda _i: name)
    return torch


def test_torch_with_a_visible_gpu_is_usable() -> None:
    status = TorchCudaProbe.detect(import_torch=_fake_torch)

    assert status == CudaStatus(available=True, detail="Tesla V100, torch 2.13.0+cu126")


@pytest.mark.parametrize(
    "torch",
    [_fake_torch(built=False, available=False), _fake_torch(built=True, available=False)],
    ids=["cpu-build", "no-gpu-visible"],
)
def test_torch_without_a_usable_gpu_falls_back_to_the_cpu(torch: ModuleType) -> None:
    status = TorchCudaProbe.detect(import_torch=lambda: torch)

    assert not status.available
    assert status.detail.startswith("no CUDA GPU visible to torch")


def test_no_torch_is_a_cpu_run() -> None:
    def _missing() -> ModuleType:
        raise ImportError("No module named 'torch'")

    assert TorchCudaProbe.detect(import_torch=_missing) == CudaStatus(
        available=False, detail="torch not installed"
    )


def test_a_broken_cuda_driver_is_a_cpu_run_never_a_crash() -> None:
    torch = _fake_torch()

    def _broken() -> bool:
        raise RuntimeError("CUDA driver initialization failed: secret detail")

    torch.cuda.is_available = _broken
    status = TorchCudaProbe.detect(import_torch=lambda: torch)

    assert status == CudaStatus(available=False, detail="CUDA check failed: RuntimeError")


# ==================== NvidiaDriverProbe (worker startup, torch-free) ====================


def _gpu_tree(tmp_path: pathlib.Path, model: str | None = "Tesla V100-PCIE-32GB") -> tuple:
    dev = tmp_path / "dev"
    gpus = tmp_path / "gpus"
    dev.mkdir()
    gpus.mkdir()
    (dev / "nvidiactl").write_text("")
    (dev / "nvidia0").write_text("")
    if model is not None:
        (gpus / "0000_00_1e.0").mkdir()
        (gpus / "0000_00_1e.0" / "information").write_text(
            f"Model: \t\t {model}\nIRQ:   \t\t 42\n", encoding="utf-8"
        )
    return dev, gpus


def test_a_granted_gpu_and_a_cuda_torch_build_plan_the_gpu(tmp_path: pathlib.Path) -> None:
    dev, gpus = _gpu_tree(tmp_path)

    status = NvidiaDriverProbe.detect(dev, gpus, torch_version=lambda: "2.13.0+cu126")

    assert status == CudaStatus(available=True, detail="Tesla V100-PCIE-32GB, torch 2.13.0+cu126")


def test_a_device_node_alone_still_counts_as_a_gpu(tmp_path: pathlib.Path) -> None:
    dev, gpus = _gpu_tree(tmp_path, model=None)

    status = NvidiaDriverProbe.detect(dev, gpus, torch_version=lambda: "2.13.0+cu126")

    assert status.available
    assert status.detail.startswith("unknown model")


def test_the_cpu_image_on_a_gpu_host_stays_on_the_cpu(tmp_path: pathlib.Path) -> None:
    dev, gpus = _gpu_tree(tmp_path)

    status = NvidiaDriverProbe.detect(dev, gpus, torch_version=lambda: "2.13.0+cpu")

    assert not status.available
    assert "CPU build" in status.detail


def test_no_gpu_granted_is_a_cpu_plan(tmp_path: pathlib.Path) -> None:
    # Only the control node, no numbered GPU node and no /proc tree: no GPU was granted.
    (tmp_path / "nvidiactl").write_text("")

    status = NvidiaDriverProbe.detect(
        tmp_path, tmp_path / "absent", torch_version=lambda: "2.13.0+cu126"
    )

    assert status == CudaStatus(available=False, detail="no NVIDIA GPU granted, torch 2.13.0+cu126")


def test_no_torch_installed_is_a_cpu_plan(tmp_path: pathlib.Path) -> None:
    dev, gpus = _gpu_tree(tmp_path)

    assert NvidiaDriverProbe.detect(dev, gpus, torch_version=lambda: None) == CudaStatus(
        available=False, detail="torch not installed"
    )


@pytest.mark.parametrize("cls", [TorchCudaProbe, NvidiaDriverProbe])
def test_the_probes_are_static_only(cls: type) -> None:
    with pytest.raises(TypeError):
        cls()
