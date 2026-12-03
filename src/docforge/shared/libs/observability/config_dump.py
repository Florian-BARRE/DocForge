# ====== Code Summary ======
# Log-safe rendering of a RUNTIME_CONFIG for the startup dump, plus a reusable free-text redactor.
# configplusplus masks values whose ATTRIBUTE NAME contains a secret keyword
# (SECRET/API_KEY/PASSWORD/TOKEN/CREDENTIAL), but connection strings named POSTGRES_DSN / REDIS_URL
# carry their password in the VALUE (``scheme://user:pass@host``) under a name the heuristic never
# catches — so they would print in clear (and reach Loki). This helper renders the config through the
# library (keeping its name-based masking) and then redacts the userinfo of any URL/DSN in the output,
# regardless of the variable's name. A broader redaction is exposed as ``redact_text`` so an
# arbitrary free-text string (a persisted provider exception message, a probe detail) can be scrubbed
# of embedded credentials (``scheme://user:pass@host``, a secret query parameter, a bearer token)
# before it is stored or returned to a client.

# ====== Standard Library Imports ======
import re
from typing import Any

# The authority userinfo of a URL/DSN: everything between ``://`` and the ``@`` that closes it. The
# character class stops at the first ``@`` or ``/``, so only the credentials segment is redacted — the
# scheme, host, port, path and query are preserved for diagnostics.
_URL_USERINFO = re.compile(r"(://)[^/@\s]+@")

# A credential echoed by name, in a query string (``?api_key=…``, ``&X-Amz-Signature=…``), a JSON or
# ``key: value`` form (``"client_secret": "…"``) or a form body: any name ENDING in one of these words
# (any prefix, any case), so ``refresh_token`` / ``X-Amz-Security-Token`` match and ``max_tokens``
# does not. Only the value is redacted, the name stays for diagnostics.
_SECRET_NAME = r"[A-Za-z0-9_.-]*(?:key|token|secret|password|passwd|signature|credential|sig)"
_NAMED_SECRET = re.compile(
    r"((?<![A-Za-z0-9_.-])[\"']?" + _SECRET_NAME + r"[\"']?\s*[:=]\s*[\"']?)[^\"'\s&#,;})\]]+",
    re.IGNORECASE,
)
# An HTTP authorization value echoed in a message (``Bearer …``, ``Basic …``).
_AUTH_SCHEME = re.compile(r"(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)


class ConfigDumpHelpers:
    """Static helpers producing a log-safe string of a config object for the startup dump."""

    def __new__(cls, *args: object, **kwargs: object) -> None:
        raise TypeError("ConfigDumpHelpers is a static-only class and cannot be instantiated.")

    @classmethod
    def redact_text(cls, text: str) -> str:
        """
        Redact the credentials embedded anywhere in a free-text string.

        Used to scrub a persisted provider exception message (``job.error``), a reachability probe
        detail or a failure text served to a read_technical caller: a provider whose ``base_url``
        carries credentials (``https://user:pass@host``, ``?api_key=…``) can echo them back inside an
        error/timeout message. Only the credential values are dropped — the scheme, host, port, path,
        parameter names and the surrounding message are preserved so the diagnostic value is never
        lost.

        Args:
            text (str): The free-text string to scrub (e.g. an exception message).

        Returns:
            str: The same string with every URL/DSN userinfo replaced by ``scheme://***@``, and the
            value of every secret-named parameter or field and of every Bearer / Basic credential
            replaced by ``***``.
        """
        # 1. Replace only the credentials segment of each occurrence, in place.
        text = _URL_USERINFO.sub(r"\1***@", text)
        text = _NAMED_SECRET.sub(r"\1***", text)
        return _AUTH_SCHEME.sub(r"\1***", text)

    @classmethod
    def masked(cls, config: Any) -> str:
        """
        Render a config object for logging with URL/DSN credentials redacted.

        The object is first stringified through configplusplus (which masks values whose attribute
        name looks like a secret), then any ``scheme://user:pass@host`` userinfo remaining in the
        output is replaced with ``scheme://***@host`` — catching POSTGRES_DSN / REDIS_URL and any
        other credential-bearing URL the name heuristic misses.

        Args:
            config (Any): The config object (e.g. RUNTIME_CONFIG) to render.

        Returns:
            str: The rendered config with all URL/DSN credentials redacted.
        """
        # 1. Stringify through the library (name-based masking already rendered the secret-named
        #    values), then scrub the value-embedded userinfo.
        return _URL_USERINFO.sub(r"\1***@", str(config))


__all__ = ["ConfigDumpHelpers"]
