# ====== Code Summary ======
# LogSafeUrl renders a configured URL for a log line without the parts that can carry a secret: the
# userinfo (`user:password@`), the query string (`?api_key=…`) and the fragment. The startup banner
# logs DOCFORGE_API_URL, and logs travel further than the operators who set it.

from __future__ import annotations

# ====== Standard Library Imports ======
from urllib.parse import urlsplit, urlunsplit


class LogSafeUrl:
    """Strips the secret-bearing parts of a URL before it is logged."""

    @staticmethod
    def render(url: str) -> str:
        """
        Return `url` reduced to scheme, host, port and path.

        Args:
            url (str): The configured URL.

        Returns:
            str: The URL without userinfo, query and fragment (``***@`` marks removed userinfo);
                ``<unparsable URL>`` when it cannot be parsed at all.
        """
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            port = f":{parts.port}" if parts.port is not None else ""
        except ValueError:
            return "<unparsable URL>"
        userinfo = "***@" if "@" in parts.netloc else ""
        return urlunsplit((parts.scheme, f"{userinfo}{host}{port}", parts.path, "", ""))


__all__ = ["LogSafeUrl"]
