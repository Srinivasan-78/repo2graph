"""Regressions introduced by earlier review fixes (RG-1..RG-7; fake secrets only)."""

from __future__ import annotations

import re

import pytest

from repo2graph import parse
from repo2graph.cli import main
from repo2graph.security import redact_content

FAKE = "Xq7vR2pLm9Kd4Ws8Tn3Bz6Hc1Jf5Gy0A"


def _build(repo, out, fmt, *extra):
    main(["build", str(repo), "-o", str(out), "--formats", fmt, *extra])


def test_rg1_export_scan_is_one_pass(monkeypatch):
    src = "".join(f'const d{i} = require("./d{i}");\n' for i in range(40))
    src += "".join(f'exports.C{i} = "EN";\n' for i in range(3000))
    src += "module.exports.all = { d0, x: { d1 } };\nexports.z = d2;\n"
    src += "Object.assign(module.exports, d3, d4);\n"
    data = src.encode()
    scans = []
    real = parse._EXPORT_HEAD_RE

    class Counting:
        def finditer(self, text):
            scans.append(1)
            return real.finditer(text)

    monkeypatch.setattr(parse, "_EXPORT_HEAD_RE", Counting())
    parse._exported_names.cache_clear()
    found = [i for i in range(40) if parse._exported_later(data, f"d{i}")]
    assert found == [0, 1, 2, 3, 4]
    assert len(scans) == 1
    # A tail that ran to EOF used to be kept per `exports.C =` line.
    assert not parse._exported_later(data, "d39")


@pytest.mark.parametrize("name", ["a", "b", "c", "$d", "e", "EN"])
def test_rg1_same_answer_as_the_full_text_search(name):
    src = 'exports.x = "EN"; module.exports = { a, y: {}, b };\nexports = c\n$d;e'
    n = re.escape(name)
    old = re.search(
        rf"(?:module\.)?exports(?:\.\w+)?\s*=\s*(?:{n}\b|\{{[^}}]*\b{n}\b)"
        rf"|Object\.assign\(\s*(?:module\.)?exports\s*,[^)]*\b{n}\b",
        src,
    )
    assert parse._exported_later(src.encode(), name) == (old is not None)


@pytest.fixture
def proj(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "a.py").write_text("def f():\n    return 1\n", encoding="utf8")
    return repo


def test_rg2_index_without_jsonl_is_not_corrupt(proj, tmp_path, capsys):
    out = tmp_path / "idx"
    _build(proj, out, "html")
    capsys.readouterr()
    main(["index-status", str(out)])
    assert "CORRUPT" not in capsys.readouterr().out


def test_rg2_a_written_artifact_gone_missing_is_still_flagged(proj, tmp_path):
    from repo2graph.integrity import verify_artifacts

    out = tmp_path / "idx"
    _build(proj, out, "jsonl")
    (out / "agent" / "nodes.jsonl").unlink()
    assert verify_artifacts(out).errors


def test_rg3_rebuild_without_jsonl(proj, tmp_path):
    out = tmp_path / "idx"
    _build(proj, out, "overview,html")
    _build(proj, out, "overview,html")
    other = tmp_path / "idx2"
    _build(proj, other, "jsonl")
    with pytest.raises(SystemExit, match="no jsonl"):
        _build(proj, other, "html")


@pytest.mark.parametrize(
    "use", ["pub use calc::double_it as dbl;", "pub use crate::calc::{double_it as dbl};"]
)
def test_rg4_pub_alias_names_its_own_module(tmp_path, use):
    from repo2graph.graph import build

    files = {
        "Cargo.toml": '[package]\nname = "rsone"\nversion = "0.1.0"\n',
        "src/lib.rs": f"pub mod calc;\npub mod legacy;\n{use}\n",
        "src/calc.rs": "pub fn double_it(x: i32) -> i32 { x * 2 }\n",
        "src/legacy.rs": "pub fn double_it(x: i32) -> i32 { x }\npub fn other() {}\n",
        "tests/t.rs": "use rsone::dbl;\nuse rsone::legacy::other;\nfn t() { dbl(3); other(); }\n",
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
    g = build(tmp_path)
    calls = {
        e["dst"]: e["confidence"]
        for e in g.edges
        if e["type"] == "CALLS" and "double_it" in e["dst"]
    }
    assert calls == {"sym:src/calc.rs::double_it": 1.0}


@pytest.mark.parametrize(
    "text",
    [
        'TOKEN_HELP = """\nThe token to use when talking to the API.\n"""\n',
        'token_query = """\n    SELECT * FROM tokens WHERE id = ?\n"""\n',
        'password_reset_email_template = """\nHello,\nreset it below.\n"""\n',
        "secret_santa_rules: |\n  Draw a name.\n  Keep it quiet.\n",
        "mint_token: |\n  echo hello\n",
        "token_help: >\n  Create a token in settings and paste it here.\n",
    ],
)
def test_rg5_prose_and_scripts_survive(text):
    assert redact_content(text) == (text, 0)


@pytest.mark.parametrize(
    "value",
    [
        "process.env.API_KEY,",
        "process.env.API_KEY",
        "hashedPassword,",
        "getToken(),",
        'os.environ["API_KEY2"]',
        "${TOKEN}",
        "{{ vault_token }}",
        "<your-token>",
    ],
)
def test_rg6_wrapped_code_references_survive(value):
    text = f"apiKey:\n    {value}\n"
    assert redact_content(text) == (text, 0)


@pytest.mark.parametrize(
    "text",
    [
        'x = "Set-Cookie: session={session_id}; HttpOnly"',
        "log(`Cookie: session=${token}`)",
        "Cookie: session={{ session_value }}",
        "Cookie: session=<session-id>",
        "?a=1&sig=your_signature_here_please",
        "?a=1&sig=<signature>",
    ],
)
def test_rg7_placeholders_survive(text):
    assert redact_content(text) == (text, 0)


@pytest.mark.parametrize("quote", ['"', "'"])
def test_rg7_redaction_keeps_the_closing_quote(quote):
    out, n = redact_content(f"h = {quote}Cookie: session={FAKE}{quote}\n")
    assert n == 1 and FAKE not in out and out.endswith(f"]{quote}\n")
    out, n = redact_content(f'password:\n  "{FAKE}"\n')
    assert n == 1 and FAKE not in out and out.endswith(']"\n')
    out, n = redact_content(f'Cookie: a={FAKE}; b="{FAKE}"\n')
    assert FAKE not in out


def test_numbers_under_count_keys_are_not_redacted():
    from repo2graph.security import sanitize_value

    for key in ("total_tokens", "max_keys", "token_count", "num_secrets", "prompt_tokens"):
        assert sanitize_value(key, 123456) == 123456, key
    assert sanitize_value("password", 482913) != 482913


def test_index_built_without_jsonl_is_not_indexed_as_source(tmp_path):
    """R3D-2: `--formats overview,html` writes no nodes.jsonl; the next build must still skip that index."""
    from repo2graph.discovery import _is_index_dir

    agent = tmp_path / "idx" / "agent"
    agent.mkdir(parents=True)
    import json

    from repo2graph.discovery import INDEX_MARKER_FORMAT

    (agent / "manifest.json").write_text(
        json.dumps({"format": INDEX_MARKER_FORMAT}), encoding="utf8"
    )
    (agent / "chunks.jsonl").write_text("", encoding="utf8")
    assert _is_index_dir(tmp_path / "idx")


def test_astral_hidden_characters_escape_to_valid_json():
    """A Tag-block character (U+E0001) escapes to a surrogate pair, not a 5-digit `\\u`."""
    import json

    from repo2graph.security import HIDDEN_UNICODE_RE, escape_hidden_unicode

    for text in ("\U000e0001", "a\U000e0041b", "\U000e01ef\u200b"):
        line = escape_hidden_unicode(json.dumps(text, ensure_ascii=False))
        assert not HIDDEN_UNICODE_RE.search(line)
        assert json.loads(line) == text
