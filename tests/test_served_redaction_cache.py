"""Serve-time redaction is memoised by exact text, within fixed bounds, with unchanged output."""

from __future__ import annotations

import uuid

import pytest

import repo2graph.query as query
from repo2graph.security import redact_content


@pytest.fixture
def calls(monkeypatch):
    seen: list[str] = []

    def counting(text, *args, **kwargs):
        seen.append(text)
        return redact_content(text, *args, **kwargs)

    monkeypatch.setattr(query, "redact_content", counting)
    return seen


def _served(text):
    return query.Index._served(None, {"id": "c", "text": text})  # type: ignore[arg-type]


def test_a_repeated_text_is_scanned_once(calls):
    text = f"def f():\n    return '{uuid.uuid4().hex}'\n"
    assert _served(text) == _served(text) == {"id": "c", "text": text}
    assert calls == [text]


def test_a_secret_is_still_redacted_on_every_serve(calls):
    secret = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    text = f"# {uuid.uuid4().hex}\nGITHUB_TOKEN = '{secret}'\n"
    expected, n = redact_content(text)
    assert n
    for _ in range(2):
        served = _served(text)
        assert served["text"] == expected
        assert secret not in served["text"]
    assert len(calls) == 1


def test_a_large_text_has_its_own_small_memo(calls):
    text = uuid.uuid4().hex + "x = 1\n" * (query._SERVED_MEMO_MAX_CHARS // 6 + 1)
    assert query._SERVED_MEMO_MAX_CHARS < len(text) <= query._SERVED_MEMO_MAX_LARGE_CHARS
    _served(text)
    _served(text)
    assert len(calls) == 1


def test_a_text_past_the_bound_is_never_held(calls):
    text = uuid.uuid4().hex + "x" * query._SERVED_MEMO_MAX_LARGE_CHARS
    _served(text)
    _served(text)
    assert len(calls) == 2


def test_the_memo_is_bounded():
    assert query._redact_small.cache_info().maxsize == 2048
    assert query._redact_large.cache_info().maxsize == 32
