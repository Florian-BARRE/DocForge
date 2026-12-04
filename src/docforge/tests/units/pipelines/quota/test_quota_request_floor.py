# ====== Code Summary ======
# The write-time check of a declared per-minute token limit: a quota-aware node whose SMALLEST call
# (its completion cap, plus one image for a vision node) already exceeds ``quota.minute_token_limit``
# could never be served, so its config is refused (the blob write boundary turns that into a 422:
# tests/units/api/test_quota_floor_on_write.py). A node without a declared limit, or within it, is
# unchanged.

# ====== Third-Party Library Imports ======
import pytest
from pydantic import ValidationError

# ====== Internal Project Imports ======
from shared_libs.pipelines.ingest.nodes.enrich.figure_classify.config import FigureClassifyConfig
from shared_libs.pipelines.nodes.llm.openai_compatible.config import LlmOpenAICompatibleConfig
from shared_libs.pipelines.nodes.openai_compat import IMAGE_TOKENS
from shared_libs.pipelines.nodes.vlm.openai_compatible.config import VlmOpenAICompatibleConfig

_ENDPOINT = {"base_url": "https://provider.test/v1", "api_key": "", "model": "m"}


def _quota(limit: int | None) -> dict:
    return {"mode": "headers", "minute_token_limit": limit}


def test_llm_cap_above_the_limit_is_refused() -> None:
    with pytest.raises(ValidationError, match="minute_token_limit=1000"):
        LlmOpenAICompatibleConfig(**_ENDPOINT, max_tokens=1001, quota=_quota(1000))


def test_llm_cap_at_the_limit_and_no_limit_are_accepted() -> None:
    assert LlmOpenAICompatibleConfig(**_ENDPOINT, max_tokens=1000, quota=_quota(1000))
    assert LlmOpenAICompatibleConfig(**_ENDPOINT, max_tokens=10**6, quota=_quota(None))
    assert LlmOpenAICompatibleConfig(**_ENDPOINT, max_tokens=10**6)


def test_vlm_counts_its_image() -> None:
    """A vision call sends one image: cap + image above the limit is refused, even if the cap fits."""
    with pytest.raises(ValidationError):
        VlmOpenAICompatibleConfig(**_ENDPOINT, max_tokens=600, quota=_quota(IMAGE_TOKENS + 599))
    assert VlmOpenAICompatibleConfig(**_ENDPOINT, max_tokens=600, quota=_quota(IMAGE_TOKENS + 600))


def test_local_classifier_has_no_floor() -> None:
    """The local backend sends nothing; only the hosted one is bounded by the limit."""
    local = {"classify_backend": "local", "quota": _quota(5)}
    assert FigureClassifyConfig(**local).quota_request_floor() == 0
    with pytest.raises(ValidationError):
        FigureClassifyConfig(**_ENDPOINT, quota=_quota(5))
