# ====== Code Summary ======
# GpuOcrPrefetch — a BUILD step of the -gpu worker image (worker/Dockerfile, TORCH_VARIANT=gpu). On a
# GPU, docling's OCR runs through RapidOCR's torch backend, whose weights are not in the rapidocr
# wheel: RapidOCR downloads them (from its model host, SHA256-checked) the first time the OCR starts.
# At runtime that first start happens inside a parse, so the download would eat the document's time
# limit. This step starts the same OCR once at build time — docling's RapidOcrModel with the options
# the parse uses (RapidOcrOptions(backend="torch"), library-managed models) on the CPU, which reads
# the same weights — so RapidOCR stores them in its package's models directory inside /opt/venv,
# which the runtime stage copies: the parse then finds them and downloads nothing. A failed download
# fails the build, never a later parse.

# ====== Standard Library Imports ======
import pathlib
import sys

# ====== Third-Party Library Imports ======
from loggerplusplus import loggerplusplus

# The RapidOCR backend the parse subprocess runs on a GPU: the value of the device plan's
# OcrBackend.TORCH (a coherence test keeps the two equal; this build step cannot import shared_libs).
GPU_OCR_BACKEND = "torch"

# RapidOCR's torch checkpoints, by file extension.
_TORCH_CHECKPOINT_GLOB = "*.pth"


class GpuOcrPrefetch:
    """Starts the GPU OCR once so RapidOCR stores its torch weights in the image."""

    def __init__(self) -> None:
        self.logger = loggerplusplus.bind(identifier="GpuOcrPrefetch")

    @staticmethod
    def models_dir() -> pathlib.Path:
        """RapidOCR's own models directory (inside the venv), where it stores what it downloads."""
        import rapidocr

        return pathlib.Path(rapidocr.__file__).resolve().parent / "models"

    @staticmethod
    def _start_ocr() -> None:
        """Build docling's RapidOCR stage as the parse does, on the CPU (it downloads the weights)."""
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.pipeline_options import RapidOcrOptions
        from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel

        RapidOcrModel(
            enabled=True,
            artifacts_path=None,
            options=RapidOcrOptions(backend=GPU_OCR_BACKEND),
            accelerator_options=AcceleratorOptions(device="cpu"),
        )

    def run(self) -> list[pathlib.Path]:
        """
        Download the GPU OCR weights into RapidOCR's models directory.

        Returns:
            list[pathlib.Path]: The torch checkpoints now in that directory.

        Raises:
            RuntimeError: The OCR started but no torch checkpoint was stored.
        """
        models_dir = self.models_dir()
        self.logger.info(f"START gpu-ocr prefetch (backend={GPU_OCR_BACKEND}, dir={models_dir})")
        # 1. Start the OCR the way the parse does: RapidOCR downloads and checks what is missing.
        self._start_ocr()
        # 2. The weights must now be on disk, or the parse would download them after all.
        checkpoints = sorted(models_dir.glob(_TORCH_CHECKPOINT_GLOB))
        if not checkpoints:
            raise RuntimeError(f"RapidOCR stored no torch checkpoint in {models_dir}")
        sizes = ", ".join(
            f"{path.name} ({path.stat().st_size // 1024} KiB)" for path in checkpoints
        )
        self.logger.info(f"END gpu-ocr prefetch: {sizes}")
        return checkpoints


def main() -> int:
    """Run the prefetch; any failure is logged and fails the image build (exit 1)."""
    try:
        GpuOcrPrefetch().run()
    except Exception as exc:
        loggerplusplus.error(f"GPU OCR prefetch failed ({type(exc).__name__}: {exc})")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
