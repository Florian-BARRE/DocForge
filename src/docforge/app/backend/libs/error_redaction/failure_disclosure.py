# ====== Code Summary ======
# FailureDisclosure — the one rule deciding which failure text a caller is served. A caller holding
# read_technical (the restricted operations surface) gets the raw diagnostic text with its embedded
# credentials redacted again at read time (old rows included); every other caller gets a fixed public
# sentence (a FailureCategory label or a route's own fixed sentence) plus a reference (the request's
# correlation id, or the job id) to find the detail in the server logs. Never a masked copy of the
# raw text.

# ====== Internal Project Imports ======
from shared_libs.observability import ConfigDumpHelpers

# ====== Local Project Imports ======
from ..auth import AuthPrincipal, AuthzGuard, Capability


class FailureDisclosure:
    """Static rule serving a failure as raw text (read_technical) or as a fixed public sentence."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        """Block instantiation — this is a static-only helper class."""
        raise TypeError("FailureDisclosure is a static-only class and cannot be instantiated.")

    @staticmethod
    def sees_raw(principal: AuthPrincipal) -> bool:
        """Whether the caller may read raw failure texts (it holds read_technical)."""
        return AuthzGuard.holds(principal, Capability.READ_TECHNICAL)

    @staticmethod
    def public_text(sentence: str, reference: str | None) -> str:
        """
        Compose the public form of a failure: the fixed sentence and, when known, its reference.

        Args:
            sentence (str): A fixed, input-free sentence (never built from an exception).
            reference (str | None): The id that finds the detail in the logs (correlation or job id).

        Returns:
            str: ``"<sentence> (reference: <id>)"``, or the bare sentence without a reference.
        """
        return f"{sentence} (reference: {reference})" if reference else sentence

    @classmethod
    def for_principal(
        cls, raw: str, sentence: str, principal: AuthPrincipal, reference: str | None
    ) -> str:
        """
        Serve a failure as the caller may see it.

        Args:
            raw (str): The diagnostic text (its credentials are redacted here).
            sentence (str): The fixed public sentence of the failure's category.
            principal (AuthPrincipal): The authenticated caller.
            reference (str | None): The id that finds the detail in the logs.

        Returns:
            str: ``raw`` minus its credentials for a read_technical caller, else the public
            sentence with its reference.
        """
        # 1. The restricted operations surface keeps the diagnostic text, never its credentials.
        if cls.sees_raw(principal):
            return ConfigDumpHelpers.redact_text(raw)
        # 2. Everyone else gets the fixed sentence, never a masked copy of the raw text.
        return cls.public_text(sentence, reference)

    @classmethod
    def optional(
        cls, raw: str | None, sentence: str, principal: AuthPrincipal, reference: str | None
    ) -> str | None:
        """The same rule for an optional failure field: None stays None."""
        return None if raw is None else cls.for_principal(raw, sentence, principal, reference)


__all__ = ["FailureDisclosure"]
