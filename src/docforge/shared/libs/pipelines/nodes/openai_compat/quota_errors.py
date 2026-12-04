# ====== Code Summary ======
# The named errors a quota-aware call fails with when no wait can lift the provider's refusal. Each
# has its public failure category (by class name, in the app's FailureCategoryClassifier) and a fixed
# message built from codes and numbers only: never the provider's message, a URL or a key. None of
# them is transient, so no retry loop above the call (the VLM's, NetworkRetry) sends the request again.


class ProviderBillingError(Exception):
    """The provider refused the call for the account's credit or a spending or usage limit."""

    def __init__(self, model: str) -> None:
        """
        Args:
            model (str): The model requested (a configured name, never a secret).
        """
        super().__init__(
            f"The provider refused the call to model '{model}' for the account's credit or a "
            f"spending limit; no wait restores it."
        )
        self.model = model


class ProviderRequestTooLargeError(Exception):
    """The request alone exceeds the provider's per-minute token limit: it is refused at every reset."""

    def __init__(self, model: str, estimate_tokens: int, limit: int | None) -> None:
        """
        Args:
            model (str): The model requested.
            estimate_tokens (int): The request's token estimate.
            limit (int | None): The per-minute token limit it exceeds, when known.
        """
        known = f" of {limit}" if limit is not None else ""
        super().__init__(
            f"The request to model '{model}' (about {estimate_tokens} tokens) exceeds the "
            f"provider's per-minute token limit{known}; it can never be admitted."
        )
        self.model = model
        self.estimate_tokens = estimate_tokens
        self.limit = limit


class ProviderQuotaDeniedError(Exception):
    """The provider reports a quota of zero for the model: the account has no access to it."""

    def __init__(self, model: str) -> None:
        """
        Args:
            model (str): The model requested.
        """
        super().__init__(f"The provider grants no quota for model '{model}' to this account.")
        self.model = model


__all__ = ["ProviderBillingError", "ProviderQuotaDeniedError", "ProviderRequestTooLargeError"]
