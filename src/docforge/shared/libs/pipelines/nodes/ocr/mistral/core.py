# ====== Code Summary ======
# The Mistral OCR node — the ROBUST tail of an OCR escalation. POSTs the crop (base64 data URL) to
# the Mistral document-OCR API and joins the returned pages' markdown. The API reports no
# confidence → score 1.0 on non-empty text, 0.0 otherwise (as the escalation tail, nothing gates
# after it).

# ====== Standard Library Imports ======
import base64

# ====== Third-Party Library Imports ======
import httpx

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import NodeUsage
from shared_libs.pipelines.nodes.http_pool import HttpClientPool
from shared_libs.pipelines.nodes.openai_compat import EndpointReachability
from shared_libs.pipelines.nodes.retry import NetworkRetry
from shared_libs.pipelines.registry import NodeRegistry

# ====== Local Project Imports ======
from ..base import BaseOcrNode
from .config import OcrMistralConfig


@NodeRegistry.register("ocr")
class OcrMistralNode(BaseOcrNode):
    """Hosted robust OCR (Mistral OCR API) — the chain's safety net."""

    # A paid provider call: a resumed run of the same job is served what this node already produced.
    MEMOIZE = True

    KIND = "mistral"
    NAME = "Mistral OCR"
    SUMMARY = "Hosted robust OCR via the Mistral document-OCR API."
    HOW_IT_WORKS = (
        "POSTs the crop as a base64 data URL to the Mistral /ocr endpoint and joins the returned "
        "pages' markdown. Typically wired as the robust tail of an OCR escalation (ScoreBelow)."
    )
    Config = OcrMistralConfig

    async def preflight(self) -> None:
        """Verify the Mistral OCR endpoint is reachable and its key accepted, before any spend."""
        config: OcrMistralConfig = self.config
        await EndpointReachability.check(
            node_kind=self.KIND,
            base_url=config.base_url,
            api_key=config.api_key,
            timeout_seconds=config.preflight_timeout_seconds,
        )

    async def _read(self, image: bytes, language: str) -> tuple[str, float]:
        """Call the OCR endpoint on one image, with a bounded transient retry.

        ``language`` is part of the family contract but unused here — the Mistral OCR API
        auto-detects the script (only Tesseract consumes the detected language).
        """
        config: OcrMistralConfig = self.config
        # 1. The API takes the image as a data URL document.
        encoded = base64.b64encode(image).decode("ascii")
        payload = {
            "model": config.model,
            "document": {
                "type": "image_url",
                "image_url": f"data:image/png;base64,{encoded}",
            },
        }
        page_count = 0

        async def _post(client: httpx.AsyncClient) -> str:
            """POST and join the pages' markdown — the retryable network operation."""
            nonlocal page_count
            response = await client.post(
                "/ocr",
                json=payload,
                headers={"Authorization": f"Bearer {config.api_key}"},
            )
            response.raise_for_status()
            pages = response.json().get("pages", [])
            # Mistral bills per PAGE — record how many the API actually returned for the crop.
            page_count = len(pages)
            return "\n\n".join(page.get("markdown", "") for page in pages).strip()

        # 2. The pooled client keeps the connection alive across retries (bearer rides per-request)
        #    and self-heals a dead socket; a non-transient error re-raises at once.
        text = await NetworkRetry.run(
            lambda: HttpClientPool.run(
                _post, base_url=config.base_url, timeout=config.timeout_seconds
            ),
            max_retries=config.max_retries,
            retry_backoff_seconds=config.retry_backoff_seconds,
            label=f"ocr '{self.KIND}'",
        )

        # 3. Stash per-page usage for the post-hoc meter to price (Mistral is the only PAID OCR kind).
        #    Defensive: no page count reported → no usage rather than a fabricated one; the base node
        #    lifts this onto the output with no await between (race-free under a per-figure ForEach).
        self._last_usage = (
            NodeUsage(model=self.KIND, prompt_tokens=0, completion_tokens=0, pages=page_count)
            if page_count > 0
            else None
        )

        # 4. No confidence from the API — non-empty text = accepted.
        return text, 1.0 if text else 0.0


__all__ = ["OcrMistralNode"]
