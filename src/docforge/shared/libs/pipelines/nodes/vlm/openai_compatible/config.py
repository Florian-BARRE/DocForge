# ====== Code Summary ======
# Config of the OpenAI-compatible VLM node — the shared VLM knobs (system prompt, generation,
# chart-to-table) plus the endpoint specifics. One node covers every OpenAI-compatible vision API:
# a local vLLM serving Qwen-VL, OpenAI itself, Mistral Pixtral… only the base_url/model change. Its
# calls can be quota-aware (``quota``, off by default).

# ====== Third-Party Library Imports ======
from pydantic import Field

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import QuotaPolicyField
from shared_libs.pipelines.nodes.openai_compat import IMAGE_TOKENS
from shared_libs.public_models import OpenAICompatConfig

# ====== Local Project Imports ======
from ..base import BaseVlmConfig


class VlmOpenAICompatibleConfig(BaseVlmConfig, OpenAICompatConfig, QuotaPolicyField):
    """OpenAI-compatible vision endpoint + model (endpoint + timeout/retry fields inherited)."""

    model: str = Field(description="Vision-capable model name (e.g. Qwen/Qwen2.5-VL-7B-Instruct).")

    def quota_request_floor(self) -> int:
        """Every description sends one image and reserves the completion cap."""
        return self.max_tokens + IMAGE_TOKENS


__all__ = ["VlmOpenAICompatibleConfig"]
