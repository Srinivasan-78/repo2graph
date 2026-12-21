"""Fixes from the CodeRabbit review of PR #634, one test each."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from repo2graph.cli import main
from repo2graph.graph import build
from repo2graph.security import redact_content

_TOKEN = "ghp_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z5BcD"


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8")
    return root


def _calls(g) -> set[tuple[str, str]]:
    return {(e["src"], e["dst"]) for e in g.edges if e["type"] == "CALLS"}


def test_a_vendor_token_under_a_weak_pass_name_stays_redacted():
    assert _TOKEN not in redact_content(f'testPass = "{_TOKEN}"\n')[0]


def test_a_long_backslash_run_before_a_quote_does_not_recurse():
    start = time.perf_counter()
    redact_content("\\" * 3000 + '"')
    assert time.perf_counter() - start < 2.0


def test_a_pem_key_built_from_short_quoted_fragments_is_redacted():
    body = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj"]
    text = (
        'key = ("-----BEGIN PRIVATE KEY-----\\n"\n'
        + "".join(f'    "{b}\\n"\n' for b in body)
        + '    "-----END PRIVATE KEY-----")\n'
    )
    out = redact_content(text)[0]
    assert not any(b in out for b in body)
    lone = 'if s.startswith("-----BEGIN PRIVATE KEY-----"):\n    return True\n'
    assert redact_content(lone)[0] == lone


def test_a_rust_macro_call_receiver_is_redacted_before_the_parse_cache():
    from repo2graph.parse import parse_source

    src = f'fn t() {{ assert!(Client::new("{_TOKEN}").send()); }}\n'.encode()
    pf = parse_source(src, "rust", redact=True)
    heads = [str(d.get("receiver_head")) for s in pf.symbols for d in s.call_details]
    assert not any(_TOKEN in h for h in heads), heads


def test_a_rag_index_built_with_cli_only_secret_dirs_is_not_auto_refreshed(tmp_path):
    from repo2graph.tasks import _is_auto_built

    repo = _write(tmp_path / "repo", {"a.py": "def f():\n    return 1\n"})
    assert main(["rag", str(repo), "f", "--secret-dir", "restricted"]) == 0
    assert not _is_auto_built(repo / ".r2g")


def test_a_rag_index_built_without_include_secrets_is_rebuilt_when_asked(tmp_path):
    from repo2graph.cli_query import _same_secret_filters

    repo = _write(tmp_path / "repo", {"a.py": "def f():\n    return 1\n"})
    assert main(["rag", str(repo), "f"]) == 0
    out = repo / ".r2g"
    plain = argparse.Namespace(include_secrets=False)
    assert _same_secret_filters(out, plain)
    assert not _same_secret_filters(out, argparse.Namespace(include_secrets=True))


def test_explain_path_excludes_a_binary_document_by_extension(tmp_path):
    from repo2graph.discovery import explain_path

    (tmp_path / "logo.ai").write_text("%!PS-Adobe-3.0\n", encoding="utf8")
    res = explain_path(tmp_path, tmp_path / "logo.ai")
    assert res["included"] is False and res["rule"] == "binary"


def test_a_go_import_alias_binds_its_alias_not_the_package_leaf(tmp_path):
    repo = _write(
        tmp_path / "repo",
        {
            "go.mod": "module ex.com/a\n\ngo 1.21\n",
            "a.go": (
                'package a\n\nimport stdjson "encoding/json"\n\ntype Codec struct{}\n\n'
                "func (Codec) Marshal() int {\n\treturn 1\n}\n\n"
                "func Run(json Codec) int {\n\treturn json.Marshal()\n}\n\n"
                "func Std() ([]byte, error) {\n\treturn stdjson.Marshal(1)\n}\n"
            ),
        },
    )
    g = build(repo)
    assert any(s.endswith("::Run") and d.endswith("::Codec.Marshal") for s, d in _calls(g))


def test_a_rust_pub_use_alias_does_not_bind_a_js_call(tmp_path):
    repo = _write(
        tmp_path / "repo",
        {
            "Cargo.toml": '[package]\nname = "m"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod math;\npub use crate::math::double_it as dbl;\n",
            "src/math.rs": "pub fn double_it(x: i32) -> i32 {\n    x * 2\n}\n",
            "web/app.js": "import { dbl } from 'external-package';\nexport function go() {\n"
            "  return dbl(2);\n}\n",
        },
    )
    g = build(repo)
    assert not any("app.js" in s and d.endswith("::double_it") for s, d in _calls(g))


def test_a_file_capped_index_is_fresh_on_an_unchanged_tree(tmp_path):
    from repo2graph.export import AGENT_DIR
    from repo2graph.status import compute_freshness

    repo = _write(tmp_path / "repo", {"README.md": "# r\n", "a.py": "def f():\n    pass\n"})
    out = tmp_path / "idx"
    assert main(["build", str(repo), "-o", str(out), "--max-files", "1"]) == 0
    fresh = compute_freshness(repo, out, out / AGENT_DIR)
    assert fresh.status != "stale", fresh.reasons


def test_malformed_freshness_state_does_not_crash_a_query(tmp_path):
    from repo2graph.status import indexed_files_changed

    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "index.state.json").write_text(json.dumps({"files": [[1, "x"]]}))
    assert indexed_files_changed(tmp_path, tmp_path / "agent") == []


def test_the_package_holder_cache_never_answers_for_another_file_set():
    from repo2graph.imports import _HOLDER_CACHE, _package_holders

    a = {"lib/pkg/__init__.py", "lib/pkg/x.py"}
    assert _package_holders(a) == ["lib"]
    b = {"python/pkg/__init__.py", "python/pkg/x.py"}
    # a freed set's id can be reused by the next one: simulate that directly
    _HOLDER_CACHE[id(b)] = _HOLDER_CACHE.pop(id(a))
    assert _package_holders(b) == ["python"]


def test_package_json_imports_resolve_within_the_importers_package(tmp_path):
    files = {"package.json": '{"private": true}\n'}
    for p in ("a", "b"):
        files[f"packages/{p}/package.json"] = json.dumps(
            {"name": p, "imports": {"#internal": "./src/internal.js"}}
        )
        files[f"packages/{p}/src/internal.js"] = f"export function in{p}() {{ return 1; }}\n"
        files[f"packages/{p}/src/main.js"] = (
            f"import {{ in{p} }} from '#internal';\nexport function m{p}() {{ return in{p}(); }}\n"
        )
    g = build(_write(tmp_path / "repo", files))
    imports = {
        (e["src"], e["dst"]) for e in g.edges if e["type"] == "IMPORTS" and "main.js" in e["src"]
    }
    assert ("file:packages/b/src/main.js", "file:packages/b/src/internal.js") in imports, imports


def test_a_one_line_function_keeps_its_whole_body():
    import re

    from repo2graph.chunks import _own_parts, _split_spans

    body = "function bigfn(){" + "0;" * 5000 + "return 'only_in_tail';}" + "x();" * 2000
    parts = _own_parts(body, _split_spans(body), re.compile(r"(?<![\w$])bigfn(?![\w$])"))
    joined = "".join(p[0] for p in parts)
    assert "only_in_tail" in joined
    assert len(parts) < len(_split_spans(body))


def test_a_residual_read_of_a_shortened_file_does_not_overrun():
    from repo2graph.chunks import _residual

    _residual(["x=1"], [(5, 7)])


def test_an_empty_last_page_says_to_raise_the_budget_not_to_continue():
    from repo2graph.mcp.retrieval import _say_when_empty

    msg = _say_when_empty("", {"skipped_seeds": 1, "next_seed_offset": None}, True, 300)
    assert "next_cursor" not in msg
    msg = _say_when_empty("", {"skipped_seeds": 1, "next_seed_offset": 4}, True, 300)
    assert "next_cursor" in msg


def test_a_comment_like_line_inside_a_string_or_a_rust_doc_is_not_inert():
    from repo2graph.graphdiff import _inert

    assert _inert("a.py", ["-# old", "+# new"], ["-# old", "+# new"])
    hunk = ['     return """', "-#old", "+#new", '     """']
    assert not _inert("a.py", ["-#old", "+#new"], hunk)
    assert not _inert("src/lib.rs", ["-/// a", "+/// b"], ["-/// a", "+/// b"])


def test_an_edited_dunder_method_keeps_its_class_seeded():
    from repo2graph.graphdiff import _narrowest

    cls = {"id": "a.py::Bag", "name": "Bag", "start_line": 1, "end_line": 6}
    dunder = {"id": "a.py::Bag.__len__", "name": "__len__", "start_line": 2, "end_line": 3}
    sure = {"a.py::Bag.__len__": [{"type": "CALLS", "src": "x", "confidence": 1.0}]}
    assert _narrowest(sure, [cls, dunder], 3, 3) == [cls, dunder]


def test_a_namesake_the_working_tree_still_defines_keeps_the_deletion_warning(tmp_path):
    from repo2graph.graphdiff import _defined_now

    (tmp_path / "a.py").write_text(
        "class B:\n    def summary(self):\n        return 1\n", encoding="utf8"
    )
    syms = [{"id": "a.py::B.summary", "name": "summary", "start_line": 2}]
    assert _defined_now(tmp_path, "a.py", "summary", syms, ["a.py::B.summary"])
    assert not _defined_now(tmp_path, "a.py", "summary", syms, [])
