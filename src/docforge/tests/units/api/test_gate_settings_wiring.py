# ====== Code Summary ======
# The composition root's configuration wiring: the API gates' settings are built from the runtime
# configuration at boot, ONE instance of each is shared by every middleware that reads it (so a gate can
# never disagree with another on the same setting), and the services that used to read the global
# configuration carry the configured values.

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from backend.context import CONTEXT
from backend.libs.audit import AuditMiddleware
from backend.libs.auth import AuthMiddleware
from backend.libs.ratelimit import RateLimitMiddleware
from config import RUNTIME_CONFIG


@pytest.fixture
def middleware_kwargs(fastapi_app) -> dict[type, dict]:
    """The keyword arguments each gate middleware was registered with, keyed by its class."""
    return {entry.cls: entry.kwargs for entry in fastapi_app.user_middleware}


def test_gate_settings_mirror_the_runtime_configuration(fastapi_app, monkeypatch) -> None:
    """Each settings field is the configured value (the api conftest only overrides auth + audit)."""
    monkeypatch.undo()  # drop the conftest's per-test overrides: compare the boot values
    assert CONTEXT.auth_settings.enabled == RUNTIME_CONFIG.AUTH_ENABLED
    assert CONTEXT.auth_settings.key_cache_ttl_seconds == RUNTIME_CONFIG.AUTH_KEY_CACHE_TTL_SECONDS
    assert CONTEXT.rate_limit_settings.enabled == RUNTIME_CONFIG.RATE_LIMIT_ENABLED
    assert CONTEXT.rate_limit_settings.per_minute == RUNTIME_CONFIG.RATE_LIMIT_PER_MINUTE
    assert (
        CONTEXT.rate_limit_settings.trust_forwarded_for
        == RUNTIME_CONFIG.RATE_LIMIT_TRUST_FORWARDED_FOR
    )
    assert CONTEXT.audit_settings.enabled == RUNTIME_CONFIG.AUDIT_ENABLED


def test_every_gate_shares_the_one_settings_instance(middleware_kwargs) -> None:
    """The limiter, the auth gate's failed-auth throttle and the audit trail read ONE rate-limit
    settings object, and the auth gate resolves through the app's shared authenticator."""
    assert middleware_kwargs[RateLimitMiddleware]["settings"] is CONTEXT.rate_limit_settings
    assert middleware_kwargs[AuthMiddleware]["rate_limit"] is CONTEXT.rate_limit_settings
    assert middleware_kwargs[AuthMiddleware]["authenticator"] is CONTEXT.authenticator
    assert middleware_kwargs[AuditMiddleware]["rate_limit"] is CONTEXT.rate_limit_settings
    assert middleware_kwargs[AuditMiddleware]["settings"] is CONTEXT.audit_settings


def test_the_key_cache_follows_the_shared_auth_settings(fastapi_app, monkeypatch) -> None:
    """The authenticator's cache reads the shared settings live: a zero TTL disables it at once."""
    cache = CONTEXT.authenticator.key_cache
    monkeypatch.setattr(CONTEXT.auth_settings, "key_cache_ttl_seconds", 10.0)
    cache.put("probe-hash", None)
    assert cache.get("probe-hash") == (True, None)

    monkeypatch.setattr(CONTEXT.auth_settings, "key_cache_ttl_seconds", 0.0)
    assert cache.get("probe-hash") == (False, None)


def test_services_carry_the_configured_values(fastapi_app) -> None:
    """The bounds the services used to read from the global configuration are injected at boot."""
    cap = RUNTIME_CONFIG.SEARCH_MAX_DISABLED_DOC_EXCLUSIONS
    assert CONTEXT.search_service._max_disabled_exclusions == cap
    assert CONTEXT.chunk_browser._max_disabled_exclusions == cap
    assert CONTEXT.estimate_service._sample_cap == RUNTIME_CONFIG.ESTIMATE_MAX_SAMPLE_DOCUMENTS
    assert CONTEXT.describe_cache._ttl_seconds == RUNTIME_CONFIG.DESCRIBE_CACHE_TTL_SECONDS
