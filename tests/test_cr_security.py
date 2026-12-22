"""Regression tests for the security.py review findings (fake secrets only)."""

from __future__ import annotations

import pytest

from repo2graph.security import (
    count_hidden_unicode,
    redact_content,
    sanitize_params,
    sanitize_url,
    sanitize_value,
)

FAKE = "Zk9xT2vB7nQ4mW8yR3sL"


@pytest.mark.parametrize(
    "text",
    [
        f'api_key = """\n{FAKE}\n"""',
        f"token = '''\n{FAKE}\n'''",
        f"password:\n  {FAKE}\n",
        f"db:\n  password: |\n    {FAKE}\n    {FAKE}x\nother: 1\n",
        f"secret: >-\n  {FAKE}\n",
    ],
)
def test_sec1_multiline_secret_redacted_and_lines_kept(text):
    out, n = redact_content(text)
    assert n >= 1 and FAKE not in out
    assert out.count("\n") == text.count("\n")


def test_sec1_neighbours_survive():
    out, _ = redact_content(f"password: |\n  {FAKE}\nname: keep-me\n")
    assert "name: keep-me" in out


@pytest.mark.parametrize(
    "text",
    ['doc = """\nhello there\n"""', "password:\n  nested: value\n", "password: ''\nx: 1\n"],
)
def test_sec1_no_false_positive(text):
    assert redact_content(text) == (text, 0)


@pytest.mark.parametrize(
    "url",
    [
        f"https://x/a?client_secret={FAKE}",
        f"https://x/a?refresh_token={FAKE}&id_token={FAKE}",
        f"https://x/a?passwd={FAKE}&pwd={FAKE}",
        f"https://x/cb#access_token={FAKE}",
    ],
)
def test_sec2_sanitize_url(url):
    assert FAKE not in sanitize_url(url)


@pytest.mark.parametrize(
    "text",
    [
        f"https://a.blob.core.windows.net/c?se=2030&sig={FAKE}%3D",
        f"https://b.s3.amazonaws.com/k?X-Amz-Signature={'0123456789abcdef' * 4}",
        f"Cookie: session={FAKE}",
        f"Set-Cookie: sid={FAKE}; HttpOnly",
    ],
)
def test_sec2_content_rules(text):
    out, n = redact_content(text)
    assert n >= 1 and FAKE not in out and "0123456789abcdef" not in out


@pytest.mark.parametrize(
    "ch", ["\U000e0041", "\u00ad", "\u180e", "\u2065", "\u3164", "\u034f", "\ufe01", "\U000e0100"]
)
def test_sec5_hidden_unicode(ch):
    assert count_hidden_unicode(f"a{ch}b") == 1


def test_sec5_emoji_variation_selector_not_flagged():
    assert count_hidden_unicode("\u2764\ufe0f \u2600\ufe0e") == 0


def test_sec6_numeric_and_nested_values():
    got = sanitize_params(
        {
            "password": 482913,
            "pin_token": 123456789012,
            "credentials": {"user": "bob", "value": "hunter2hunter2", "n": [1234567]},
            "retries_token": 3,
            "reserve_tokens": 8000,
        }
    )
    assert got["password"].startswith("[redacted:")
    assert got["pin_token"].startswith("[redacted:")
    assert got["credentials"]["user"].startswith("[redacted:")
    assert got["credentials"]["value"].startswith("[redacted:")
    assert got["credentials"]["n"][0].startswith("[redacted:")
    assert got["retries_token"] == 3
    assert got["reserve_tokens"] == 8000


@pytest.mark.parametrize(
    ("key", "val"),
    [("password", "a\ud800b"), ("x", "ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789\ud800")],
)
def test_sec7_lone_surrogate(key, val):
    assert sanitize_value(key, val).startswith("[redacted:")


def test_sec8_tag_key_is_escaped_and_hash_salted():
    got = sanitize_value("password\nFAKE: line", "v")
    assert "\n" not in got
    import hashlib

    from repo2graph.security import _fingerprint

    assert _fingerprint("hunter2") != hashlib.blake2b(b"hunter2", digest_size=16).hexdigest()[:8]
    assert _fingerprint("hunter2") == _fingerprint("hunter2")
