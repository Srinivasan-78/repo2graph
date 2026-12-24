"""Regression tests for the graph.py / parse.py / imports.py review findings (GR-1..GR-6)."""

from __future__ import annotations

from pathlib import Path

from conftest import assert_linear

from repo2graph import graph as graph_mod
from repo2graph.graph import build
from repo2graph.imports import repo_context
from repo2graph.parse import parse_source


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, "utf8")


def _calls(g) -> list[tuple[str, str]]:
    return [(e["src"], e["dst"]) for e in g.edges if e["type"] == "CALLS"]


def test_gr1_repo_context_ignores_file_order(tmp_path):
    cargo = 'name = "dup"\n'
    _write(
        tmp_path,
        {
            "a/Cargo.toml": f"[package]\n{cargo}",
            "b/Cargo.toml": f"[package]\n{cargo}",
            **{
                f"{d}/tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["src/*"]}}}'
                for d in "abc"
            },
        },
    )
    names = [
        "a/Cargo.toml",
        "b/Cargo.toml",
        "a/tsconfig.json",
        "b/tsconfig.json",
        "c/tsconfig.json",
    ]
    # A set arrives in hash order; any order of the same files must give the same context.
    assert repo_context(tmp_path, names) == repo_context(tmp_path, names[::-1])
    assert repo_context(tmp_path, names)["rust_crates"]["dup"] == "b"


def test_gr2_js_comment_strip_runs_once_per_file(tmp_path, monkeypatch):
    n = 30
    _write(
        tmp_path,
        {
            "a.js": "import fs from 'fs';\n"
            + "".join(f"function f{i}(a){{ return a; }}\n" for i in range(n)),
            "b.js": "export function g(o){\n"
            + "".join(f"  o.f{i}(1);\n" for i in range(n))
            + "}\n",
        },
    )
    calls = []
    real = graph_mod._JS_TEXT_OR_COMMENT_RE

    class Counting:
        def sub(self, repl, text):
            calls.append(1)
            return real.sub(repl, text)

    monkeypatch.setattr(graph_mod, "_JS_TEXT_OR_COMMENT_RE", Counting())
    build(str(tmp_path))
    assert len(calls) == 1  # was one per function name


def test_gr3_require_heavy_file_parses_in_linear_time():
    def run(n):
        src = (
            "".join(f"const m{i} = require('./m{i}');\n" for i in range(n))
            + "".join(f"function f{i}(){{ return m{i}; }}\n" for i in range(n))
            + "module.exports = {m0};\n"
        )
        pf = parse_source(src.encode(), "javascript", "a.js")
        assert len(pf.imports) == n
        assert any("module.exports = " in i for i in pf.imports)  # the exported require is tagged

    assert_linear(run, 1500)  # ~8s before the fix


def test_gr4_rust_aliased_use_resolves_through_its_module(tmp_path):
    _write(
        tmp_path,
        {
            **{f"src/m{i}.rs": "pub fn double_it(x: i32) -> i32 { x * 2 }\n" for i in range(9)},
            "src/main.rs": "use crate::m7::double_it as dbl;\nfn main(){ dbl(1); }\n",
        },
    )
    dsts = [d for _, d in _calls(build(str(tmp_path)))]
    assert dsts == ["sym:src/m7.rs::double_it"]


def _java(root: Path, use: str) -> None:
    _write(root, {"Calc.java": "class Calc { void add(int x){} }\n", "Use.java": use})


def test_gr5_file_vanishing_mid_build_does_not_raise(tmp_path, monkeypatch):
    _java(
        tmp_path,
        'class Use { void m(){ java.util.List<String> xs = null; xs.add("q"); } }\n',
    )
    armed = []
    init = graph_mod._CallResolver.__init__
    read = graph_mod._safe_read_bytes

    def arm(self, *a, **k):
        init(self, *a, **k)
        armed.append(1)

    def gone(path):
        if armed and Path(path).name == "Use.java":
            raise FileNotFoundError(path)
        return read(path)

    monkeypatch.setattr(graph_mod._CallResolver, "__init__", arm)
    monkeypatch.setattr(graph_mod, "_safe_read_bytes", gone)
    g = build(str(tmp_path))  # must not raise
    assert g.stats["files_changed_during_build"] >= 1


def test_gr6_long_line_declaration_scan_is_linear(tmp_path):
    def run(n):
        junk = "A<B, " * n
        root = tmp_path / str(n)
        root.mkdir()
        _java(
            root,
            f'class Use {{\n  // {junk}\n  void m(){{ java.util.List<String> xs = null; xs.add("q"); }}\n}}\n',
        )
        build(str(root))

    assert_linear(run, 16000)  # 80 KB: ~6s before the fix


def test_gr6_receiver_file_is_read_once_per_build(tmp_path, monkeypatch):
    def reads(n_receivers: int) -> int:
        root = tmp_path / f"r{n_receivers}"
        root.mkdir()
        decls = "".join(
            f'java.util.List<String> x{i} = null; x{i}.add("q"); ' for i in range(n_receivers)
        )
        _java(root, f"class Use {{ void m(){{ {decls} }} }}\n")
        seen = []
        real = graph_mod._safe_read_bytes
        monkeypatch.setattr(
            graph_mod, "_safe_read_bytes", lambda p: (seen.append(Path(p).name), real(p))[1]
        )
        build(str(root))
        monkeypatch.undo()
        return seen.count("Use.java")

    assert reads(6) == reads(1)
