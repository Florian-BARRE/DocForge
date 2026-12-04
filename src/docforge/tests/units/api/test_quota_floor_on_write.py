# ====== Code Summary ======
# The collection blob write boundary refuses a quota-aware node whose smallest call exceeds its
# declared per-minute token limit (a 422 naming the limit, before anything is stored), and accepts the
# shipped ``albert`` preset as is.

# ====== Third-Party Library Imports ======
import pytest
from fastapi import HTTPException

# ====== Internal Project Imports ======
from backend.utils.pipeline_validation import PipelineBlobValidator
from shared_libs.pipelines.ingest import IngestPipeline


def test_a_blob_with_an_unservable_node_is_a_422_on_write() -> None:
    """The collection write boundary rejects the blob, naming the limit, before anything is stored."""
    blob = IngestPipeline.preset_blob("albert").model_dump(mode="json")
    loop = next(node for node in blob["nodes"] if node.get("body"))
    vlm = next(
        node
        for node in loop["body"]["nodes"]
        if node.get("family") == "vlm" and isinstance(node.get("config"), dict)
    )
    vlm["config"]["max_tokens"] = 200_000
    with pytest.raises(HTTPException) as caught:
        PipelineBlobValidator.validate(blob)
    assert caught.value.status_code == 422
    assert "minute_token_limit" in str(caught.value.detail)


def test_the_albert_preset_fits_its_declared_limit() -> None:
    """The shipped preset itself passes the write check."""
    PipelineBlobValidator.validate(IngestPipeline.preset_blob("albert").model_dump(mode="json"))
