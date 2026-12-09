"""Policy tests for the remote OAuth surface (no network, no new dependency).

The HTTP surface is read-only by construction; what is worth pinning down is
which clients may complete the authorization code flow. A regression here either
locks a real client out (Google, ChatGPT) or lets an arbitrary host receive an
authorization code.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bridge.http_readonly import (  # noqa: E402
    CHATGPT_REDIRECT_PREFIXES,
    GOOGLE_REDIRECT_PREFIXES,
    pkce_matches,
    redirect_allowed,
    token_digest,
)

CHATGPT_REDIRECTS = (
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://chatgpt.com/connector/oauth/0f3c9a12b7",
)


@pytest.mark.parametrize("uri", CHATGPT_REDIRECTS)
def test_chatgpt_callbacks_are_allowed(uri: str):
    assert redirect_allowed(uri)


@pytest.mark.parametrize("uri", [prefix + "r/abc123" for prefix in GOOGLE_REDIRECT_PREFIXES[:2]])
def test_google_callbacks_still_work(uri: str):
    assert redirect_allowed(uri)


def test_loopback_allowed_only_when_requested():
    assert redirect_allowed("http://127.0.0.1:9000/callback")
    assert not redirect_allowed("http://127.0.0.1:9000/callback", allow_local=False)


@pytest.mark.parametrize(
    "uri",
    [
        "https://attacker.example/callback",
        "https://chatgpt.com.evil.example/connector/oauth/x",
        "https://chatgpt.com/",
        "http://chatgpt.com/connector/oauth/x",
    ],
)
def test_foreign_callbacks_are_rejected(uri: str):
    assert not redirect_allowed(uri, allow_local=False)


def test_chatgpt_allowlist_is_https_only():
    assert all(prefix.startswith("https://") for prefix in CHATGPT_REDIRECT_PREFIXES)


def test_pkce_rejects_wrong_verifier():
    verifier = "a" * 48
    import base64
    import hashlib

    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    assert pkce_matches(verifier, challenge)
    assert not pkce_matches("b" * 48, challenge)


def test_tokens_are_stored_hashed():
    assert token_digest("secret") != "secret"
    assert len(token_digest("secret")) == 64
