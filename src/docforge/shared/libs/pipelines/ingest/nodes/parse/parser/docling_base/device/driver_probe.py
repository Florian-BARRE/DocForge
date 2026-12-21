# ====== Code Summary ======
# NvidiaDriverProbe — the worker's STARTUP view of the parse devices, without importing torch: the
# worker (the parent of the forked parse children) must never initialise CUDA, and must not carry
# torch's memory either. It reads the NVIDIA driver's nodes the container was granted (/dev/nvidia0,
# /proc/driver/nvidia/gpus/*/information for the model name) and the installed torch build tag
# ("+cu126" or "+cpu", from the package metadata). Both are needed for a GPU run: a -cpu image on a GPU
# host stays on the CPU. The parse subprocess confirms with TorchCudaProbe when it builds its models.

# ====== Standard Library Imports ======
import pathlib
from collections.abc import Callable
from importlib import metadata

# ====== Local Project Imports ======
from .device_plan import CudaStatus

DEFAULT_DEV_DIR = pathlib.Path("/dev")
DEFAULT_GPUS_DIR = pathlib.Path("/proc/driver/nvidia/gpus")


def _installed_torch_version() -> str | None:
    """The installed torch distribution's version (with its build tag), or None when absent."""
    try:
        return metadata.version("torch")
    except metadata.PackageNotFoundError:
        return None


class NvidiaDriverProbe:
    """Static-only: whether a GPU is granted to the container and the torch build can use it."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("NvidiaDriverProbe is a static-only class and cannot be instantiated.")

    @staticmethod
    def __gpu_model(dev_dir: pathlib.Path, gpus_dir: pathlib.Path) -> str | None:
        """The first granted GPU's model name ("unknown model" when only its node shows), or None."""
        # 1. The driver's per-GPU information file names the model.
        try:
            for info in sorted(gpus_dir.glob("*/information")):
                for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("Model:"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            pass
        # 2. Otherwise a device node granted to the container (nvidia0, nvidia1…).
        try:
            if any(node.name.removeprefix("nvidia").isdigit() for node in dev_dir.glob("nvidia*")):
                return "unknown model"
        except OSError:
            pass
        return None

    @classmethod
    def detect(
        cls,
        dev_dir: pathlib.Path = DEFAULT_DEV_DIR,
        gpus_dir: pathlib.Path = DEFAULT_GPUS_DIR,
        torch_version: Callable[[], str | None] = _installed_torch_version,
    ) -> CudaStatus:
        """
        Whether the parse subprocess should find a usable GPU.

        Args:
            dev_dir (pathlib.Path): Where the NVIDIA device nodes appear.
            gpus_dir (pathlib.Path): The driver's per-GPU /proc directory.
            torch_version (Callable[[], str | None]): The installed torch version (tests inject it).

        Returns:
            CudaStatus: Available when a GPU is granted AND torch is a CUDA build, with the detail.
        """
        version = torch_version()
        if version is None:
            return CudaStatus(available=False, detail="torch not installed")
        model = cls.__gpu_model(dev_dir, gpus_dir)
        if model is None:
            return CudaStatus(available=False, detail=f"no NVIDIA GPU granted, torch {version}")
        if "+cu" not in version:
            return CudaStatus(
                available=False, detail=f"GPU {model} granted but torch {version} is a CPU build"
            )
        return CudaStatus(available=True, detail=f"{model}, torch {version}")


__all__ = ["NvidiaDriverProbe"]
