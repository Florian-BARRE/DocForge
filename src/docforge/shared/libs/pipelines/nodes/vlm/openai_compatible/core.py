# ====== Code Summary ======
# The OpenAI-compatible VLM node — the first concrete child of BaseVlmNode. Sends the image
# (base64 data URL) + the textual context through LangChain's ChatOpenAI multimodal messages;
# works against any OpenAI-compatible vision endpoint (vLLM/Qwen-VL local, OpenAI, Pixtral…).
# VLMs report no usable confidence → score 1.0 on a non-empty answer, 0.0 otherwise. Each attempt runs
# under the node's quota policy (QuotaAwareCall: a plain call while the policy is off).

# ====== Standard Library Imports ======
import base64

# ====== Third-Party Library Imports ======
from langchain_core.messages import HumanMessage, SystemMessage

# ====== Internal Project Imports ======
from shared_libs.pipelines.nodes.openai_compat import (
    ChatTokenEstimate,
    EndpointReachability,
    LangChainClientPool,
    OpenAICompatHelpers,
    QuotaAwareCall,
    UsageAccumulator,
)
from shared_libs.pipelines.registry import NodeRegistry

# ====== Local Project Imports ======
from ..base import BaseVlmNode
from .config import VlmOpenAICompatibleConfig


@NodeRegistry.register("vlm")
class VlmOpenAICompatibleNode(BaseVlmNode):
    """
    Describe figures through any OpenAI-compatible vision API.

    The system prompt (per figure class) drives the behaviour: photo caption, scanned-text
    complement, diagram rewriting, chart reading with optional table extraction.
    """

    KIND = "openai_compatible"
    NAME = "OpenAI-compatible VLM"
    SUMMARY = "Describe an image via any OpenAI-compatible vision endpoint."
    HOW_IT_WORKS = (
        "Sends the system prompt, the textual context (e.g. prior OCR text) and the image "
        "(base64 data URL) as a multimodal chat message and returns the model's answer."
    )
    Config = VlmOpenAICompatibleConfig

    async def preflight(self) -> None:
        """Verify the vision endpoint is reachable and its credentials accepted, before any spend."""
        config: VlmOpenAICompatibleConfig = self.config
        await EndpointReachability.check(
            node_kind=self.KIND,
            base_url=config.base_url,
            api_key=config.api_key,
            timeout_seconds=config.preflight_timeout_seconds,
        )

    async def _describe(
        self,
        image: bytes,
        context: str,
        system_prompt: str,
        usage_sink: UsageAccumulator | None = None,
    ) -> tuple[str, float]:
        """Run the multimodal chat call, attributing every attempt's usage to the shared sink."""
        config: VlmOpenAICompatibleConfig = self.config
        # 1. Build the multimodal message: optional context text + the image as a data URL.
        encoded = base64.b64encode(image).decode("ascii")
        content: list[dict] = []
        if context:
            content.append(
                {"type": "text", "text": f"Context extracted from the image:\n{context}"}
            )
        content.append(
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}}
        )

        # 2. Invoke the endpoint. The underlying client is pooled + shared across the per-figure
        #    ForEach; the usage sink is overlaid by the factory as a PER-CALL callback binding (never
        #    baked into the shared client) so THIS attempt's tokens fold into the base's per-run
        #    accumulator while the client stays reusable — a local sink threaded across the retry loop
        #    never clobbers a concurrent item.
        #    The call self-heals a dead pooled socket left by an endpoint restart (connect-phase
        #    error → evict + retry once on a fresh client), re-applying the sink binding each build.
        #    Quota-aware (``quota.mode=headers``): the response headers feed the shared budget, a
        #    quota refusal waits in place or suspends the run (see QuotaAwareCall).
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=content)]
        call = QuotaAwareCall.for_endpoint(config.quota, config, f"vlm '{self.KIND}'")
        answer = await call.run(
            lambda: LangChainClientPool.arun(
                lambda: OpenAICompatHelpers.chat(
                    config,
                    temperature=config.temperature,
                    max_tokens=config.max_tokens,
                    usage_sink=usage_sink,
                    response_headers=call.active,
                ),
                lambda model: model.ainvoke(messages),
                label=f"vlm '{self.KIND}'",
            ),
            ChatTokenEstimate.of(messages, config.max_tokens),
        )

        # 3. No usable confidence from a chat VLM — non-empty answer = accepted.
        text = str(answer.content)
        return text, 1.0 if text.strip() else 0.0


__all__ = ["VlmOpenAICompatibleNode"]
