# ====== Code Summary ======
# DoclingDevicePlan — where each docling model runs, decided ONCE from what CUDA the process sees, so
# the device is explicit and logged instead of left to docling's silent "auto". With a GPU: the layout,
# table and VLM models (torch) on "cuda", and RapidOCR on its TORCH backend on the same GPU — the
# image's torch is CUDA 12.6 (Volta-capable), while the onnxruntime wheel is CPU-only and the PyPI
# onnxruntime-gpu targets CUDA 13, which dropped the V100. Without a GPU: everything on "cpu" and
# RapidOCR on onnxruntime, docling's own default (the CPU image's behaviour, unchanged). A plan whose
# GPU OCR cannot start degrades to the CPU OCR (with_cpu_ocr) instead of failing every parse.

# ====== Standard Library Imports ======
from dataclasses import dataclass, replace
from enum import StrEnum


class OcrBackend(StrEnum):
    """The RapidOCR inference backends the plan picks between (docling's RapidOcrOptions.backend)."""

    ONNXRUNTIME = "onnxruntime"
    TORCH = "torch"


@dataclass(frozen=True, slots=True)
class CudaStatus:
    """What a probe saw: whether a CUDA GPU is usable, and a readable detail for the logs."""

    available: bool
    detail: str


@dataclass(frozen=True, slots=True)
class DoclingDevicePlan:
    """The device of each docling component.

    Attributes:
        device (str): docling's accelerator device for its torch models ("cuda" or "cpu").
        ocr_backend (OcrBackend): The RapidOCR backend.
        ocr_device (str): Where the OCR really runs ("cuda" only on the torch backend).
        detail (str): The probe's detail (GPU name, or why there is none).
    """

    device: str
    ocr_backend: OcrBackend
    ocr_device: str
    detail: str

    @classmethod
    def for_status(cls, status: CudaStatus) -> "DoclingDevicePlan":
        """
        The plan for what the probe saw.

        Args:
            status (CudaStatus): The CUDA status of this process.

        Returns:
            DoclingDevicePlan: Everything on the GPU when CUDA is usable, else everything on the CPU.
        """
        if status.available:
            return cls("cuda", OcrBackend.TORCH, "cuda", status.detail)
        return cls("cpu", OcrBackend.ONNXRUNTIME, "cpu", status.detail)

    @property
    def gpu_ocr(self) -> bool:
        """Whether the OCR is planned on the GPU (the part that may need the CPU fallback)."""
        return self.ocr_backend is OcrBackend.TORCH

    def with_cpu_ocr(self) -> "DoclingDevicePlan":
        """The same plan with the OCR back on onnxruntime on the CPU (its GPU backend failed)."""
        return replace(self, ocr_backend=OcrBackend.ONNXRUNTIME, ocr_device="cpu")

    def describe(self) -> str:
        """One log line: the device of every component, and the probe's detail."""
        return (
            f"layout={self.device}, table={self.device}, vlm={self.device}, "
            f"ocr=rapidocr/{self.ocr_backend.value} on {self.ocr_device} ({self.detail})"
        )


__all__ = ["CudaStatus", "DoclingDevicePlan", "OcrBackend"]
