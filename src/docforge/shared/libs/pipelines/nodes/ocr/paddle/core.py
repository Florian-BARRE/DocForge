# ====== Code Summary ======
# The PaddleOCR node — an OCR provider backed by the in-stack paddle_server sidecar's OCR-only
# endpoint (POST /ocr, raw image bytes in, {text, confidence} out). A cheap-to-mid local-network
# head or tail of an OCR escalation, interchangeable with rapidocr/mistral behind the family
# contract. Pure httpx client: zero new worker deps, no device logic (the sidecar owns cpu/gpu).
# The sidecar reports the mean recognition confidence, which is what a ScoreBelow transition
# escalates on. A crop that meets a STARTING sidecar (refused, or 503 "loading") waits for it, bounded
# by cold_start_wait_seconds and at most once per node run: every crop shares the node's one wait.

# ====== Third-Party Library Imports ======
import httpx

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.http_pool import HttpClientPool
from shared_libs.pipelines.nodes.model_server import ModelServerStartup
from shared_libs.pipelines.nodes.openai_compat import EndpointReachability
from shared_libs.pipelines.nodes.retry import NetworkRetry
from shared_libs.pipelines.registry import NodeRegistry

# ====== Local Project Imports ======
from ..base import BaseOcrNode
from .config import OcrPaddleConfig


@NodeRegistry.register("ocr")
class OcrPaddleNode(BaseOcrNode):
    """OCR via the in-stack paddle_server sidecar (PaddleOCR text detection + recognition)."""

    KIND = "paddle"
    NAME = "PaddleOCR (sidecar)"
    SUMMARY = "OCR a crop via the in-stack paddle_server sidecar (PaddleOCR text det+rec)."
    HOW_IT_WORKS = (
        "POSTs the crop's raw bytes to the paddle_server sidecar's /ocr endpoint and returns the "
        "joined recognized text scored by the sidecar's mean recognition confidence; a weak "
        "reading escalates via a ScoreBelow transition."
    )
    Config = OcrPaddleConfig

    def __init__(self, id: str, config: OcrPaddleConfig) -> None:
        super().__init__(id, config)
        # One wait per node run, shared by every crop (a node is built once per run).
        self.__startup = ModelServerStartup(
            node_kind=self.KIND,
            base_url=config.base_url,
            api_key=config.api_key,
            wait_seconds=config.cold_start_wait_seconds,
            probe_timeout_seconds=config.preflight_timeout_seconds,
        )

    def startup_wait_seconds(self) -> float:
        """The bound of the wait for this sidecar while it starts (the worker's preflight reads it)."""
        config: OcrPaddleConfig = self.config
        return config.cold_start_wait_seconds

    async def preflight(self) -> None:
        """Verify the sidecar can serve before any spend: its ``/health`` must answer 200.

        paddle_server answers 503 while its pipelines build (or after a failed build).
        """
        config: OcrPaddleConfig = self.config
        await EndpointReachability.check_ready(
            node_kind=self.KIND,
            base_url=config.base_url,
            api_key=config.api_key,
            timeout_seconds=config.preflight_timeout_seconds,
        )

    async def _read(self, image: bytes, language: str) -> tuple[str, float]:
        """Call the sidecar's OCR endpoint on one image, with a bounded transient retry.

        ``language`` is part of the family contract but unused here — the paddle_server sidecar
        owns its own language configuration (only Tesseract consumes the detected language).
        """
        config: OcrPaddleConfig = self.config
        headers = {"Content-Type": "image/png"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"

        async def _post(client: httpx.AsyncClient) -> tuple[str, float]:
            """POST the raw image bytes and read back {text, confidence} — the retryable call."""
            response = await client.post("/ocr", content=image, headers=headers)
            response.raise_for_status()
            body = response.json()
            # Clamp to [0, 1] so a ScoreBelow gate stays well-defined even if the sidecar ever
            # reports an out-of-range confidence.
            confidence = max(0.0, min(1.0, float(body.get("confidence", 0.0))))
            return str(body.get("text", "")), confidence

        # The pooled client keeps the connection alive across retries (headers ride per-request) and
        # self-heals a dead socket left by a sidecar restart; a non-transient error re-raises at once.
        # A sidecar still STARTING joins the node's one bounded wait, then the crop is read once more.
        return await self.__startup.run(
            lambda: NetworkRetry.run(
                lambda: HttpClientPool.run(
                    _post, base_url=config.base_url, timeout=config.timeout_seconds
                ),
                max_retries=config.max_retries,
                retry_backoff_seconds=config.retry_backoff_seconds,
                label=f"ocr '{self.KIND}'",
            )
        )


__all__ = ["OcrPaddleNode"]
