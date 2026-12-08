# ====== Code Summary ======
# The public category of a job failed through a LangChain chat model. langchain_openai re-raises the
# openai errors as its own subclasses (``OpenAIRateLimitError``, ``OpenAITimeoutError``, ...), and a
# job stores the raised class name: each wrapper must be served the category of its openai base,
# never ``internal``. The structure test walks every wrapper langchain_openai defines, so a wrapper a
# later version adds is classified, or this fails. Old rows are covered too: the read classifies the
# stored name.

import inspect

import openai
import pytest
from langchain_openai.chat_models import base as langchain_openai_base

from backend.libs.error_redaction import FailureCategory, FailureCategoryClassifier
from backend.libs.error_redaction.job_error_disclosure import JobErrorDisclosure


def _wrappers() -> list[type[BaseException]]:
    """Every exception class langchain_openai defines over an openai error."""
    return [
        cls
        for _, cls in inspect.getmembers(langchain_openai_base, inspect.isclass)
        if issubclass(cls, openai.OpenAIError) and not cls.__module__.startswith("openai")
    ]


def _openai_base_category(cls: type[BaseException]) -> FailureCategory:
    """The category of the nearest openai base class the classifier knows (else internal)."""
    for base in cls.__mro__[1:]:
        if base.__module__.startswith("openai"):
            category = FailureCategoryClassifier.from_error_type(base.__name__)
            if category is not FailureCategory.INTERNAL:
                return category
    return FailureCategory.INTERNAL


def test_the_langchain_openai_wrappers_are_found() -> None:
    names = {cls.__name__ for cls in _wrappers()}
    assert {
        "OpenAIRateLimitError",
        "OpenAIAPIError",
        "OpenAIAuthenticationError",
        "OpenAIPermissionDeniedError",
        "OpenAITimeoutError",
        "OpenAIConnectionError",
    } <= names


@pytest.mark.parametrize("wrapper", _wrappers(), ids=lambda cls: cls.__name__)
def test_a_wrapper_is_served_the_category_of_its_openai_base(wrapper) -> None:
    assert FailureCategoryClassifier.from_error_type(wrapper.__name__) is _openai_base_category(
        wrapper
    )


@pytest.mark.parametrize(
    ("error_type", "category"),
    [
        ("OpenAIRateLimitError", FailureCategory.PROVIDER_BUSY),
        ("OpenAIAPIError", FailureCategory.PROVIDER_BUSY),
        ("OpenAIAuthenticationError", FailureCategory.PROVIDER_AUTH_FAILED),
        ("OpenAIPermissionDeniedError", FailureCategory.PROVIDER_AUTH_FAILED),
        ("OpenAITimeoutError", FailureCategory.TIMEOUT),
        ("OpenAIConnectionError", FailureCategory.PROVIDER_UNREACHABLE),
    ],
)
def test_a_job_failed_through_langchain_reads_its_provider_category(error_type, category) -> None:
    public = JobErrorDisclosure.public_error(error_type, job_id="job-1", status="failed")

    assert f"[{category.value}]" in public
    assert "[internal]" not in public


def test_a_stage_past_its_max_failed_ratio_is_its_own_public_category() -> None:
    """ItemFailureLimitExceeded (the engine's ForEach limit) is served as too_many_item_failures."""
    category = FailureCategoryClassifier.from_error_type("ItemFailureLimitExceeded", "failed")

    assert category is FailureCategory.TOO_MANY_ITEM_FAILURES
    assert "max_failed_ratio" in category.label


@pytest.mark.parametrize(
    ("error_type", "category"),
    [
        ("GenerationRepetitionError", FailureCategory.OUTPUT_REPETITION),
        ("GenerationTruncatedError", FailureCategory.OUTPUT_TRUNCATED),
        ("LengthFinishReasonError", FailureCategory.OUTPUT_TRUNCATED),
    ],
)
def test_a_stopped_or_truncated_generation_has_its_category(error_type, category) -> None:
    assert FailureCategoryClassifier.from_error_type(error_type) is category
