# ====== Code Summary ======
# QuotaKey — the identity a provider quota is counted under: one account (endpoint + API key) and one
# model, since providers set their limits per account and per model. The account is kept only as a
# fingerprint (the first 16 hex characters of a SHA-256 over the normalised endpoint and the key), so
# the key itself never reaches a shared store key, a log line, a metric label or an API payload. Two
# collections using the same key on the same endpoint, however its URL is spelled, share one quota.
# The endpoint is normalised by EndpointKey, which drops any userinfo of the URL: two accounts told
# apart only by credentials inside ``base_url`` (with no ``api_key``) share one fingerprint.

# ====== Standard Library Imports ======
import hashlib
from dataclasses import dataclass

# ====== Internal Project Imports ======
from ..provider_limiter import EndpointKey

_FINGERPRINT_LENGTH = 16


@dataclass(frozen=True, slots=True)
class QuotaKey:
    """
    One account-and-model quota identity, safe to store, log and expose.

    Attributes:
        account_fp (str): Fingerprint of the account (normalised endpoint + API key), never the key.
        model (str): The model id the provider counts the quota against.
    """

    account_fp: str
    model: str

    @classmethod
    def for_account(cls, base_url: str, api_key: str | None, model: str) -> "QuotaKey":
        """
        Build the quota identity of a provider account and model.

        Args:
            base_url (str): The provider URL as configured (its path and spelling do not matter).
            api_key (str | None): The account's API key; None or empty for a keyless endpoint.
            model (str): The model id sent to the provider.

        Returns:
            QuotaKey: The identity, carrying only a fingerprint of the account.

        Raises:
            ValueError: An empty ``base_url`` or ``model``.
        """
        endpoint = EndpointKey.normalize(base_url)
        if not endpoint:
            raise ValueError("A quota key needs a provider base_url.")
        if not model.strip():
            raise ValueError("A quota key needs a model id.")
        material = f"{endpoint}\n{(api_key or '').strip()}".encode()
        digest = hashlib.sha256(material).hexdigest()[:_FINGERPRINT_LENGTH]
        return cls(account_fp=digest, model=model.strip())


__all__ = ["QuotaKey"]
