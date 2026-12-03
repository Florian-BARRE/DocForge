# ====== Code Summary ======
# ConfigDumpHelpers.masked: the startup config dump must never leak a credential. configplusplus
# masks values whose NAME looks like a secret; this helper additionally redacts the ``user:pass@``
# userinfo of URL/DSN values (POSTGRES_DSN / REDIS_URL carry the password in the value under a name the
# name-heuristic misses). No app bootstrap — the helper is pure string work.

import time

import pytest
from configplusplus import ConfigBase

from shared_libs.observability import ConfigDumpHelpers


class _FakeConfig:
    """Stands in for a rendered RUNTIME_CONFIG (configplusplus already applied its name-based mask)."""

    def __init__(self, text: str) -> None:
        self._text = text

    def __str__(self) -> str:
        return self._text


def test_masks_postgres_dsn_password() -> None:
    out = ConfigDumpHelpers.masked(
        _FakeConfig(
            "POSTGRES_DSN=postgresql+asyncpg://docforge:s3cr3t@docforge_postgres:5432/docforge"
        )
    )
    assert "s3cr3t" not in out
    assert "postgresql+asyncpg://***@docforge_postgres:5432/docforge" in out


def test_masks_redis_url_password_including_userless_form() -> None:
    out = ConfigDumpHelpers.masked(_FakeConfig("REDIS_URL=redis://:redispw@docforge_redis:6379/0"))
    assert "redispw" not in out
    assert "redis://***@docforge_redis:6379/0" in out


def test_preserves_credential_free_urls() -> None:
    """A URL with no userinfo (the common in-stack service alias) is left untouched for diagnostics."""
    out = ConfigDumpHelpers.masked(_FakeConfig("BGE_BASE=http://bge_server:8000/health"))
    assert out == "BGE_BASE=http://bge_server:8000/health"


def test_completes_the_partial_name_based_mask_of_the_library() -> None:
    """The library's mask keeps a secret's edges (most of a short one): the helper drops them too."""
    out = ConfigDumpHelpers.masked(_FakeConfig("AUTH_ROOT_TOKEN = 'df_…xy (hidden)'"))
    assert "df_" not in out
    assert "xy" not in out
    assert out == "AUTH_ROOT_TOKEN = '***'"


def test_redacts_only_userinfo_not_the_path() -> None:
    """Only the authority credentials are dropped — scheme, host, port and path survive."""
    out = ConfigDumpHelpers.masked(_FakeConfig("DSN=scheme://u:p@host:5432/db?opt=1"))
    assert out == "DSN=scheme://***@host:5432/db?opt=1"


def test_redact_text_scrubs_userinfo_in_a_free_text_message() -> None:
    """A provider exception message embedding credentials is scrubbed while the rest survives."""
    out = ConfigDumpHelpers.redact_text(
        "EndpointUnreachableError: cannot reach https://u:secret@host/path (timeout)"
    )
    assert "secret" not in out
    assert "https://***@host/path" in out
    assert out.startswith("EndpointUnreachableError:")
    assert out.endswith("(timeout)")


def test_redact_text_preserves_a_credential_free_message() -> None:
    """A message with no embedded userinfo is returned verbatim (full diagnostic value)."""
    message = "ConnectionError: cannot reach http://bge_server:8000/health"
    assert ConfigDumpHelpers.redact_text(message) == message


@pytest.mark.parametrize(
    ("message", "secret", "kept"),
    [
        ("401 for url 'https://h/v1?model=m&api_key=S1&x=1'", "S1", "?model=m&api_key=***&x=1"),
        ("sent Authorization: Bearer sk.live-S2_9", "sk.live-S2_9", "Bearer ***"),
        ("sent Authorization: Basic dXNlcjpwdw==", "dXNlcjpwdw==", "Basic ***"),
        ("GET /b?X-Amz-Signature=S3&X-Amz-Date=1", "S3", "X-Amz-Signature=***&X-Amz-Date=1"),
        ("GET /b?X-Amz-Credential=AK/s3/aws4", "AK/s3", "X-Amz-Credential=***"),
        ("GET /b?X-Amz-Security-Token=S8", "S8", "X-Amz-Security-Token=***"),
        ("form client_secret=S4&grant=x", "S4", "client_secret=***&grant=x"),
        ('body {"refresh_token": "S5"}', "S5", '{"refresh_token": "***"}'),
        ('body {"api_key": "S6", "model": "m"}', "S6", '{"api_key": "***", "model": "m"}'),
        ("config api_key: S9, next", "S9", "api_key: ***, next"),
    ],
)
def test_redact_text_scrubs_named_secrets_and_auth_credentials(message, secret, kept) -> None:
    """A credential echoed by name or as an authorization value loses its value, not its name."""
    out = ConfigDumpHelpers.redact_text(message)  # gitleaks:allow — deliberate fake secrets
    assert secret not in out
    assert kept in out


def test_redact_text_keeps_non_secret_names() -> None:
    """A name that only CONTAINS a secret word (max_tokens) and topology fields stay readable."""
    message = "max_tokens: 4096 exceeded at host='paddle', port=8080"
    assert ConfigDumpHelpers.redact_text(message) == message


# ====== redact_text: the authorization schemes, bare provider keys and encoded names ======
@pytest.mark.parametrize(
    ("message", "secret", "kept"),
    [
        ("sent Authorization: Token 9f8e7d6c5b4a", "9f8e7d6c5b4a", "Authorization: Token ***"),
        ("headers Authorization=Token abcdef", "abcdef", "Authorization=Token ***"),
        ('{"Authorization": "ApiKey S10x"}', "S10x", '{"Authorization": "ApiKey ***"}'),
        ("Proxy-Authorization: S11raw next", "S11raw", "Proxy-Authorization: *** next"),
        ("sent Bearer: abcdef", "abcdef", "Bearer: ***"),
        (
            "Incorrect API key provided: sk-proj-AbCdEf1234567890abcdef.",
            "AbCdEf1234567890abcdef",
            "provided: sk-***.",
        ),
        ("invalid credentials sk-ant-api03-S12xxxxxxxxxxxxxxx", "S12x", "credentials sk-***"),
        ("key AIzaSyA1234567890abcdefghijklmnopqrstu rejected", "SyA1234", "key AIza*** rejected"),
        ("token hf_AbCdEfGhIjKlMnOpQrStUvWxYz01234567 bad", "AbCdEf", "token hf_*** bad"),
        (
            "GET /b?u=https%3A%2F%2Fh%3Fapi_key%3DS13secret%26m%3D1",
            "S13secret",
            "api_key%3D***%26m",
        ),
        ("form api_key%3aS14secret", "S14secret", "api_key%3a***"),
    ],
)
def test_redact_text_scrubs_authorization_values_and_bare_provider_keys(
    message, secret, kept
) -> None:
    """A credential behind an Authorization scheme, a URL-encoded separator or a known key prefix."""
    out = ConfigDumpHelpers.redact_text(message)  # gitleaks:allow — deliberate fake secrets
    assert secret not in out
    assert kept in out


@pytest.mark.parametrize(
    "message",
    [
        "Token limit exceeded: 9000 > 8192",
        "Basic: unsupported scheme",
        "pip install scikit-learn sk-learn",
        "hf_hub_download failed for model bge-m3",
    ],
)
def test_redact_text_keeps_ordinary_words_that_look_like_schemes_or_prefixes(message) -> None:
    """``Token``/``Key`` outside an Authorization value and short prefixed words stay readable."""
    assert ConfigDumpHelpers.redact_text(message) == message


# ====== masked: a real configplusplus rendering ======
class _DumpedConfig(ConfigBase):
    """A config rendered by configplusplus itself, as the API and worker lifespans log it."""

    REDIS_URL = "redis://redis:6379/0?password=SuperSecret123"
    QDRANT_URL = "http://qdrant:6333?api_key=QdrantKey123"
    S3_ACCESS_KEY = "AKIAIOSFODNN7EXAMPLE"
    AUTH_ROOT_TOKEN = "root9999"
    QDRANT_TIMEOUT_S = 30


def test_masked_redacts_query_secrets_unlisted_names_and_partial_masks() -> None:
    """Every secret of the real rendering is gone; topology and plain values stay for diagnostics."""
    out = ConfigDumpHelpers.masked(_DumpedConfig)  # gitleaks:allow — deliberate fake secrets
    for secret in ("SuperSecret123", "QdrantKey123", "AKIAIOSFODNN7EXAMPLE", "roo", "99 (hidden)"):
        assert secret not in out
    assert "redis://redis:6379/0?password=***" in out
    assert "http://qdrant:6333?api_key=***" in out
    assert "QDRANT_TIMEOUT_S = 30" in out


# ====== Review round 1: unencoded DSN passwords, the exact partial mask, unset secrets, cost ======
@pytest.mark.parametrize(
    ("dsn", "secret", "kept"),
    [
        # redis-py parses password='p@ss', host='redis'.
        ("redis://:p@ss@redis:6379/0", "ss@redis", "redis://***@redis:6379/0"),
        # SQLAlchemy parses password='p/ss', host='db'.
        ("postgresql+asyncpg://df:p/ss@db:5432/x", "p/ss", "postgresql+asyncpg://***@db:5432/x"),
    ],
)
def test_a_password_holding_an_unencoded_at_or_slash_is_masked(dsn, secret, kept) -> None:
    """The userinfo ends at the LAST ``@``: the dump and every redact_text read path hide it all."""
    for out in (
        ConfigDumpHelpers.masked(_FakeConfig(f"POSTGRES_DSN = '{dsn}'")),
        ConfigDumpHelpers.redact_text(f"cannot connect to {dsn} (timeout)"),
    ):
        assert secret not in out
        assert kept in out


def test_userinfo_stops_before_the_query_and_a_path_at_hides_the_host() -> None:
    """An ``@`` in the query stays; an ``@`` in the path hides the host (the accepted cost)."""
    assert (
        ConfigDumpHelpers.redact_text("postgresql://u:p@db/x?a=b@c")
        == "postgresql://***@db/x?a=b@c"
    )
    assert ConfigDumpHelpers.redact_text("see https://host/@user") == "see https://***@user"


class _EdgeSecrets(ConfigBase):
    """Secret-named values whose last two characters hold a space or a quote, and an unset one."""

    SPACE_TOKEN = "abcdef g"
    QUOTE_TOKEN = "abcdef'h"
    QDRANT_API_KEY = None
    LITERAL_PASSWORD = "None"


def test_masked_hides_partial_masks_ending_in_a_space_or_a_quote() -> None:
    """The library renders ``'abc… g (hidden)'`` and ``"abc…'h (hidden)"``: no edge survives."""
    out = ConfigDumpHelpers.masked(_EdgeSecrets)
    for edge in ("abc", " g (hidden)", "'h (hidden)"):
        assert edge not in out
    assert "SPACE_TOKEN = '***'" in out
    assert 'QUOTE_TOKEN = "***"' in out


def test_masked_keeps_an_unset_secret_visible() -> None:
    """``None`` says "not configured"; a secret whose value is the text None is still masked."""
    out = ConfigDumpHelpers.masked(_EdgeSecrets)
    assert "QDRANT_API_KEY = None" in out
    assert "LITERAL_PASSWORD = '***'" in out


@pytest.mark.parametrize(
    "value",
    [
        "x" * 100_000,
        "'" + "a…" * 50_000,
        "://" * 33_000,
        "://" + "a@" * 50_000,
        "api_key=" * 12_000,
    ],
)
def test_masked_and_redact_text_stay_bounded_on_a_large_value(value) -> None:
    """A 100 KB value (a PEM, a JSON list) never blocks a lifespan: both stay linear, well under 2 s."""
    started = time.perf_counter()
    ConfigDumpHelpers.masked(_FakeConfig(f"BIG_TOKEN = '{value[:3]}… g (hidden)'\nBIG = {value!r}"))
    ConfigDumpHelpers.redact_text(value)
    assert time.perf_counter() - started < 2.0


# ====== Review round 2: no cap on a credential's length, None kept only as the whole value ======
_LONG_TOKEN = "t0K" * 136  # 408 characters, like a cloud IAM or JWT token used as a password


@pytest.mark.parametrize(
    ("dsn", "kept"),
    [
        (
            f"postgresql+asyncpg://app:{_LONG_TOKEN}@db.example:5432/x",
            "postgresql+asyncpg://***@db",
        ),
        (f"redis://:{_LONG_TOKEN}@redis:6379/0", "redis://***@redis:6379/0"),
    ],
)
def test_a_password_longer_than_256_characters_is_masked(dsn, kept) -> None:
    """A credential has no length cap: the dump and redact_text hide a 408-character password."""
    for out in (
        ConfigDumpHelpers.masked(_FakeConfig(f"POSTGRES_DSN = '{dsn}'")),
        ConfigDumpHelpers.redact_text(f"cannot connect to {dsn} (timeout)"),
    ):
        assert _LONG_TOKEN not in out
        assert "t0Kt0K" not in out
        assert kept in out


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("password=None.abc", "password=***"),
        ("token: None-xyz rest", "token: *** rest"),
        ("password=None", "password=None"),
        ("X_KEY = None", "X_KEY = None"),
        ("PASSWORD = 'None'", "PASSWORD = '***'"),
    ],
)
def test_none_is_kept_only_when_it_is_the_whole_value(message, expected) -> None:
    """A secret that merely starts with ``None`` is masked; a bare ``None`` (unset) stays visible."""
    assert ConfigDumpHelpers.redact_text(message) == expected
