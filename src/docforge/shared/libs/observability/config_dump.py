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
# before it is stored or returned to a client. The startup dump goes through that redactor too, so a
# secret in a query parameter (``?password=``) or under a name the library's keywords miss
# (``S3_ACCESS_KEY``) is masked, and the library's partial mask (first and last characters) is made
# full.

# ====== Standard Library Imports ======
import re
from typing import Any

# The authority userinfo of a URL/DSN: everything between ``://`` and the LAST ``@`` before the query,
# the fragment or the end of the token. A password may hold an unencoded ``@`` or ``/`` and drivers
# still parse it (redis-py: ``redis://:p@ss@redis``; SQLAlchemy: ``postgresql://u:p/ss@db``), so the
# first ``@`` or ``/`` is not the end of the credentials. Each repetition stops at an ``@`` and never
# runs across the next ``://``: a text of repeated ``://`` is then scanned once (linear), with no cap
# on a credential's length (a token used as a password is often over 256 characters). Accepted cost:
# a path holding an ``@`` (``https://h/@user``) hides the host too. The query, the fragment and what
# follows the last ``@`` stay for diagnostics.
_URL_USERINFO = re.compile(r"(://)(?:(?:(?!://)[^\s'\"@?#])*@)+")

# A credential echoed by name, in a query string (``?api_key=…``, ``&X-Amz-Signature=…``), a JSON or
# ``key: value`` form (``"client_secret": "…"``) or a form body: any name ENDING in one of these words
# (any prefix, any case), so ``refresh_token`` / ``X-Amz-Security-Token`` match and ``max_tokens``
# does not. Only the value is redacted, the name stays for diagnostics. The separator may be
# URL-encoded (``api_key%3D…`` in a logged, encoded URL), and an encoded ``&`` (``%26``) ends the
# value like a plain one. A value that is exactly a bare ``None`` (an unset optional secret in the
# config dump) stays visible: "is the key configured?" is what a startup dump is read for. A value
# that only starts with ``None`` (``None.abc``) is masked.
_SECRET_NAME = r"[A-Za-z0-9_.-]*(?:key|token|secret|password|passwd|signature|credential|sig)"
_NAMED_SECRET = re.compile(
    r"((?<![A-Za-z0-9_.-])[\"']?"
    + _SECRET_NAME
    + r"[\"']?\s*(?:[:=]|%3[AD])\s*[\"']?)(?!(?<![\"'])None(?![^\"'\s&#,;})\]]))(?:(?!%26)[^\"'\s&#,;})\]])+",
    re.IGNORECASE,
)
# An HTTP authorization value echoed in a message (``Bearer …``, ``Bearer: …``, ``Basic …``).
_AUTH_SCHEME = re.compile(
    r"(\b(?:Bearer\s*:\s*|(?:Bearer|Basic)\s+))[A-Za-z0-9._~+/=-]+", re.IGNORECASE
)
# The value of an ``Authorization`` header or field, after its scheme when it has a known one
# (``Authorization: Token …``, ``Authorization=ApiKey …``). Schemes other than Bearer / Basic are
# ordinary words (``Token limit exceeded``), so they are only trusted after the header's name.
_AUTHORIZATION = re.compile(
    r"((?<![A-Za-z0-9_-])[\"']?(?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?"
    r"(?:(?:Bearer|Basic|Token|ApiKey|Api-Key|Key|Digest)\s+)?)[^\"'\s&#,;})\]]+",
    re.IGNORECASE,
)
# A provider key quoted bare, with no name before it (``Incorrect API key provided: sk-proj-…``,
# ``invalid credentials sk-ant-…``): the well-known prefixes of OpenAI / Anthropic (``sk-``), Google
# (``AIza``), Slack (``xox?-``), GitHub (``gh?_``) and Hugging Face (``hf_``) keys. The prefix stays
# for diagnostics; each prefix takes the body length and alphabet of its keys, so ordinary words
# (``sk-learn``, ``hf_hub_download``) stay readable.
_PREFIXED_KEY = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(sk-)[A-Za-z0-9_-]{16,}|(AIza)[A-Za-z0-9_-]{30,}"
    r"|(xox[abposr]-)[A-Za-z0-9-]{10,}|(gh[pousr]_|hf_)[A-Za-z0-9]{30,})"
)
# The partial mask configplusplus renders for a secret-named value (``'roo…99 (hidden)'``): its first
# three and last two characters, which is most of a short secret. The exact rendered shape, with
# bounded quantifiers (linear on any value): the opening quote, the first characters (up to 30 printed
# characters, room for ``repr`` escapes), ``…``, the last ones (any character but a newline, a space or
# a quote included) and `` (hidden)`` closed by the same quote.
_PARTIAL_MASK = re.compile(r"(['\"])[^\n]{1,30}…[^\n]{1,20} \(hidden\)\1")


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
            value of every secret-named parameter or field, of every ``Authorization`` value and of
            every Bearer / Basic credential replaced by ``***``, and every bare provider key cut to
            its prefix (``sk-***``).
        """
        # 1. Replace only the credentials segment of each occurrence, in place.
        text = _URL_USERINFO.sub(r"\1***@", text)
        text = _NAMED_SECRET.sub(r"\1***", text)
        text = _AUTHORIZATION.sub(r"\1***", text)
        text = _AUTH_SCHEME.sub(r"\1***", text)
        return _PREFIXED_KEY.sub(lambda match: f"{match.group(match.lastindex or 0)}***", text)

    @classmethod
    def masked(cls, config: Any) -> str:
        """
        Render a config object for logging with URL/DSN credentials redacted.

        The object is first stringified through configplusplus (which masks values whose attribute
        name looks like a secret, keeping its first and last characters), then those partial masks
        are made full and the output goes through ``redact_text``: the userinfo of POSTGRES_DSN /
        REDIS_URL, a secret query parameter of any URL (``?password=``, ``?api_key=``) and a value
        whose name ends in a secret word the library's keywords miss (``S3_ACCESS_KEY``) are all
        redacted.

        Args:
            config (Any): The config object (e.g. RUNTIME_CONFIG) to render.

        Returns:
            str: The rendered config with every credential redacted.
        """
        # 1. Stringify through the library (name-based masking already rendered the secret-named
        #    values) and drop the edges its partial mask keeps.
        rendered = _PARTIAL_MASK.sub(r"\1***hidden***\1", str(config))
        # 2. Scrub the secrets carried in a value or under a name the library's keywords miss.
        return cls.redact_text(rendered)


__all__ = ["ConfigDumpHelpers"]
