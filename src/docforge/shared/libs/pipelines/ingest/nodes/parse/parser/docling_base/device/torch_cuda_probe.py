# ====== Code Summary ======
# TorchCudaProbe — the REAL CUDA check, run inside the parse subprocess right before docling builds its
# models: the same torch.cuda question docling's own device choice asks, plus the GPU's name for the
# log. It must never run in the worker (the parent): initialising CUDA there would be inherited by
# every forked parse child, which CUDA does not survive. Any failure (no torch, a CPU build, a broken
# driver) reads as "no GPU" with its cause, so the plan falls back to the CPU.

# ====== Standard Library Imports ======
import importlib
from collections.abc import Callable
from types import ModuleType

# ====== Local Project Imports ======
from .device_plan import CudaStatus


class TorchCudaProbe:
    """Static-only: whether torch sees a usable CUDA GPU in THIS process."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("TorchCudaProbe is a static-only class and cannot be instantiated.")

    @staticmethod
    def detect(
        import_torch: Callable[[], ModuleType] = lambda: importlib.import_module("torch"),
    ) -> CudaStatus:
        """
        Ask torch for a CUDA GPU.

        Args:
            import_torch (Callable[[], ModuleType]): Loads torch (tests inject a fake).

        Returns:
            CudaStatus: Available with the GPU name, or unavailable with the reason.
        """
        # 1. No torch at all (a slim environment): nothing can run on a GPU.
        try:
            torch = import_torch()
        except ImportError:
            return CudaStatus(available=False, detail="torch not installed")
        # 2. The question docling asks itself: a CUDA build AND a visible device.
        try:
            if not (torch.backends.cuda.is_built() and torch.cuda.is_available()):
                return CudaStatus(
                    available=False, detail=f"no CUDA GPU visible to torch {torch.__version__}"
                )
            name = torch.cuda.get_device_name(0)
        except Exception as exc:
            # A broken driver/runtime is a CPU run, named — never a crash of the parse.
            return CudaStatus(available=False, detail=f"CUDA check failed: {type(exc).__name__}")
        return CudaStatus(available=True, detail=f"{name}, torch {torch.__version__}")


__all__ = ["TorchCudaProbe"]
