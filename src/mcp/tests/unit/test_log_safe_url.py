# ====== Code Summary ======
# LogSafeUrl keeps a logged URL useful (scheme, host, port, path) and drops every part that can carry
# a secret (userinfo, query, fragment), so the startup banner never prints a credential.

from __future__ import annotations

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from libs.log_safe_url import LogSafeUrl


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://docforge:8000", "http://docforge:8000"),
        ("https://api.example.org/docforge/", "https://api.example.org/docforge/"),
        ("https://user:FakeSecret123@api.example.org:8443/x", "https://***@api.example.org:8443/x"),
        ("https://api.example.org/?api_key=FakeSecret123#frag", "https://api.example.org/"),
    ],
)
def test_the_logged_url_keeps_the_location_and_drops_the_secrets(url: str, expected: str) -> None:
    rendered = LogSafeUrl.render(url)
    assert rendered == expected
    assert "FakeSecret123" not in rendered


def test_an_unparsable_url_is_not_echoed() -> None:
    assert LogSafeUrl.render("http://[::1:8000/?token=FakeSecret123") == "<unparsable URL>"
