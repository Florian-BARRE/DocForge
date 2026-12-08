# ====== Code Summary ======
# The app's RUNTIME_CONFIG.validate() (called by the entrypoint before the app is built) runs the
# cross-variable rules of AppConfigChecks: auth ON without a root token refuses to boot with a named
# RuntimeError; auth ON with a token, or auth OFF, boots; the checks class cannot be instantiated.

# ====== Third-Party Library Imports ======
import pytest

from config import RUNTIME_CONFIG
from config.checks import AppConfigChecks


def test_auth_without_root_token_refuses_to_boot(monkeypatch) -> None:
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ENABLED", True)
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ROOT_TOKEN", "")

    with pytest.raises(RuntimeError, match="AUTH_ENABLED is true but AUTH_ROOT_TOKEN is empty"):
        RUNTIME_CONFIG.validate()


def test_auth_with_root_token_boots_even_behind_a_wildcard_cors(monkeypatch) -> None:
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ENABLED", True)
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ROOT_TOKEN", "df_test_root")  # gitleaks:allow
    monkeypatch.setattr(RUNTIME_CONFIG, "FASTAPI_CORS_ALLOWED_ORIGINS", "*")

    RUNTIME_CONFIG.validate()


def test_auth_off_boots_without_root_token(monkeypatch) -> None:
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ENABLED", False)
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ROOT_TOKEN", "")

    RUNTIME_CONFIG.validate()


def test_the_checks_class_is_static_only() -> None:
    with pytest.raises(TypeError):
        AppConfigChecks()


def test_a_non_positive_job_timeout_ceiling_refuses_to_boot(monkeypatch) -> None:
    monkeypatch.setattr(RUNTIME_CONFIG, "AUTH_ENABLED", False)
    monkeypatch.setattr(RUNTIME_CONFIG, "WORKER_JOB_TIMEOUT_MAX_SECONDS", 0.0)

    with pytest.raises(RuntimeError, match="WORKER_JOB_TIMEOUT_MAX_SECONDS must be > 0"):
        RUNTIME_CONFIG.validate()
