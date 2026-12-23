"""Build time grows with the file, not with its square (or cube)."""

from __future__ import annotations

import time
from pathlib import Path

from repo2graph.graph import build
from repo2graph.parse import parse_source


def _build_cpu(tmp_path: Path, name: str, text: str, n: int) -> float:
    repo = tmp_path / f"r{n}"
    repo.mkdir()
    (repo / name).write_text(text, encoding="utf-8")
    start = time.process_time()
    build(repo, jobs=1)
    return time.process_time() - start


def _chain(n: int) -> str:
    """`n` classes each extending the one before, all with a method of the same name."""
    return "".join(
        f"class C{i} extends C{i - 1 if i else 'x'} {{ int m(C{i} o) {{ return o.m(o); }} }}\n"
        for i in range(n)
    )


def test_a_deep_hierarchy_of_same_named_methods(tmp_path: Path) -> None:
    small = _build_cpu(tmp_path, "A.java", _chain(100), 100)
    large = _build_cpu(tmp_path, "A.java", _chain(400), 400)
    assert large < 3 or large < 10 * small  # it was cubic: 64x


def _kotlin(n: int) -> str:
    package = "a." * 200  # long import lines, joined again for every bare call before
    return (
        "".join(f"import {package}p{i}.Q{i}\n" for i in range(n))
        + "fun go() {\n"
        + "".join(f"  Q{i}()\n" for i in range(n))
        + "}\n"
        + "".join(f"fun Q{i}() {{}}\n" for i in range(n))
    )


def test_many_kotlin_imports_and_calls(tmp_path: Path) -> None:
    small = _build_cpu(tmp_path, "a.kt", _kotlin(600), 600)
    large = _build_cpu(tmp_path, "a.kt", _kotlin(2400), 2400)
    assert large < 3 or large < 10 * small


def _locals(n: int) -> bytes:
    lines = "".join(f"  v{i} = local.v{i - 1 if i else 0}\n" for i in range(n))
    return f"locals {{\n{lines}}}\n".encode()


def _parse_cpu(source: bytes) -> float:
    start = time.process_time()
    parse_source(source, "hcl")
    return time.process_time() - start


def test_a_large_locals_block() -> None:
    small, large = _parse_cpu(_locals(1500)), _parse_cpu(_locals(6000))
    assert large < 1 or large < 10 * small


def test_a_local_does_not_take_an_earlier_locals_comment() -> None:
    parsed = parse_source(b"locals {\n  a = 1\n  # about b\n  b = 2\n  c = 3\n}\n", "hcl")
    docs = {s.name: s.docstring for s in parsed.symbols if s.name != "locals"}
    assert docs == {"local.a": "", "local.b": "# about b", "local.c": ""}
