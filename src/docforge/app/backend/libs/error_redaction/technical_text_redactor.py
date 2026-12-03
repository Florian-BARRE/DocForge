# ====== Code Summary ======
# TechnicalTextRedactor — read-time credential redaction for the failure texts the read_technical
# surface serves raw from a ROUTE: a preview's error and its trace messages (inline and polled). The
# raw text stays (it is how an operator diagnoses a provider fault) but never a credential; applied
# where the text is read, so results stored before the redaction widened are covered too. The
# response models that map a stored row themselves (job status, stage event, transfer) call
# ConfigDumpHelpers.redact_text directly, being loadable without the app package.

# ====== Internal Project Imports ======
from shared_libs.observability import ConfigDumpHelpers
from shared_libs.pipelines.preview import PreviewResponse


class TechnicalTextRedactor:
    """Static read-time redaction of the credentials in a technical failure text."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        """Block instantiation — this is a static-only helper class."""
        raise TypeError("TechnicalTextRedactor is a static-only class and cannot be instantiated.")

    @staticmethod
    def text(value: str | None) -> str | None:
        """
        Redact the credentials of an optional failure text.

        Args:
            value (str | None): The stored or computed failure text.

        Returns:
            str | None: The text minus its credentials (None stays None).
        """
        return None if value is None else ConfigDumpHelpers.redact_text(value)

    @classmethod
    def preview(cls, response: PreviewResponse) -> PreviewResponse:
        """
        Return a preview report whose failure texts (its error and each trace message) are redacted.

        Args:
            response (PreviewResponse): The dry-run report (computed inline or read from the queue).

        Returns:
            PreviewResponse: A copy with the redacted texts.
        """
        # 1. The per-node trace messages, then the report's own error.
        trace = [
            node.model_copy(update={"error_message": cls.text(node.error_message)})
            for node in response.trace
        ]
        return response.model_copy(update={"error": cls.text(response.error), "trace": trace})


__all__ = ["TechnicalTextRedactor"]
