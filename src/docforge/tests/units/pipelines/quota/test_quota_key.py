# ====== Code Summary ======
# QuotaKey: one identity per account and model, stable across URL spellings, distinct per key, endpoint
# and model, and never carrying the API key (in its fields, its repr or its string form).

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base.quota import QuotaKey

SECRET = "sk-test-0123456789abcdef"  # gitleaks:allow (a fake key for the leak assertions)


def test_the_key_never_appears_in_the_identity() -> None:
    key = QuotaKey.for_account("https://api.example.test/v1", SECRET, "model-a")
    for text in (key.account_fp, key.model, repr(key), str(key)):
        assert SECRET not in text
        assert "sk-test" not in text
    assert len(key.account_fp) == 16
    assert all(char in "0123456789abcdef" for char in key.account_fp)


def test_url_spellings_of_one_endpoint_share_a_quota() -> None:
    spellings = [
        "https://api.example.test/v1",
        "https://API.example.test:443/v1/",
        "https://api.example.test/v2",
        " https://api.example.test ",
    ]
    keys = {QuotaKey.for_account(url, SECRET, "model-a") for url in spellings}
    assert len(keys) == 1


@pytest.mark.parametrize(
    ("base_url", "api_key", "model"),
    [
        ("https://api.example.test/v1", "sk-other", "model-a"),
        ("https://other.example.test/v1", SECRET, "model-a"),
        ("https://api.example.test/v1", SECRET, "model-b"),
        ("https://api.example.test/v1", None, "model-a"),
    ],
)
def test_another_account_or_model_is_another_quota(
    base_url: str, api_key: str | None, model: str
) -> None:
    reference = QuotaKey.for_account("https://api.example.test/v1", SECRET, "model-a")
    assert QuotaKey.for_account(base_url, api_key, model) != reference


def test_a_keyless_endpoint_is_identified_by_its_endpoint() -> None:
    assert QuotaKey.for_account("http://llm:8000", None, "m") == QuotaKey.for_account(
        "http://llm:8000/v1", "", "m"
    )


def test_the_model_is_stripped() -> None:
    assert QuotaKey.for_account("http://llm:8000", None, " m ").model == "m"


@pytest.mark.parametrize(("base_url", "model"), [("", "m"), ("   ", "m"), ("http://llm", " ")])
def test_an_incomplete_identity_is_refused(base_url: str, model: str) -> None:
    with pytest.raises(ValueError):
        QuotaKey.for_account(base_url, SECRET, model)
