"""Seeded random edits: an incremental build writes what a clean one writes."""

from __future__ import annotations

import json
import random
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from repo2graph.cli import main


def _py(r: random.Random) -> str:
    return (
        f"from {r.choice(['pkg.a', '.a', 'b', 'pkg'])} import {r.choice('fgC')}\n\n"
        f"class {r.choice('CD')}({r.choice(['object', 'C', 'Base'])}):\n"
        f"    def run(self):\n        return {r.choice(['f', 'self.run', 'C'])}()\n\n"
        f"def {r.choice('fg')}(x={r.randrange(99)}):\n    return {r.choice('fg')}()\n"
    )


def _ts(r: random.Random) -> str:
    target = r.choice(["./util", "@/util", "mylib", "#int", ".."])
    return (
        f"import {{ {r.choice('fg')} }} from '{target}';\n"
        f"export function {r.choice('fg')}() {{ return {r.choice('fg')}({r.randrange(99)}); }}\n"
    )


def _go(r: random.Random) -> str:
    return (
        f'package main\nimport "{r.choice(["example.com/m/util", "fmt", "util"])}"\n'
        f"func {r.choice('FG')}() int {{ return util.{r.choice('FG')}() }}\n"
    )


def _rs(r: random.Random) -> str:
    return (
        f"use {r.choice(['crate::util', 'my_core::util', 'super::util'])}::{r.choice('fg')};\n"
        f"pub fn {r.choice('fg')}() -> u32 {{ {r.choice('fg')}(); {r.randrange(99)} }}\n"
    )


SOURCES: dict[str, Callable[[random.Random], str]] = {
    ".py": _py,
    ".ts": _ts,
    ".go": _go,
    ".rs": _rs,
}
CONFIGS: dict[str, Callable[[random.Random], str]] = {
    "package.json": lambda r: json.dumps(
        {"name": r.choice(["mylib", "other"]), "imports": {"#int": r.choice(["./src/util.ts"])}}
    ),
    "tsconfig.json": lambda r: json.dumps(
        {"compilerOptions": {"paths": {"@/*": [r.choice(["src/*", "web/*"])]}}}
    ),
    "go.mod": lambda r: f"module example.com/{r.choice('mn')}\n",
    "Cargo.toml": lambda r: f'[package]\nname = "{r.choice(["my-core", "other"])}"\n',
    ".repo2graph.toml": lambda r: r.choice(['exclude = ["web/**"]\n', "reference-edges = true\n"]),
}
DIRS = ["", "src/", "pkg/", "web/"]
STEMS = ["a", "b", "util", "index", "C", "test_a", "__init__"]


def _path(r: random.Random) -> str:
    return r.choice(DIRS) + r.choice(STEMS) + r.choice(list(SOURCES))


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    if not path.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _edit(r: random.Random, repo: Path, broken: list[Path]) -> None:
    code = sorted(p for p in repo.rglob("*") if p.is_file() and p.suffix in SOURCES)
    op = r.choice("add delete rename body body config unconfig case break restore".split())
    if op == "add" or not code:
        rel = _path(r)
        _write(repo, rel, SOURCES[Path(rel).suffix](r))
        return
    path = r.choice(code)
    if op == "delete":
        path.unlink()
    elif op in ("rename", "case"):
        new = path.with_name(
            (r.choice(STEMS) if op == "rename" else path.stem.swapcase()) + path.suffix
        )
        if not new.exists():
            path.rename(new)
    elif op == "body":
        path.write_text(SOURCES[path.suffix](r), encoding="utf-8")
    elif op in ("config", "unconfig"):
        name = r.choice(list(CONFIGS))
        if op == "config":
            _write(repo, name, CONFIGS[name](r))
        else:
            (repo / name).unlink(missing_ok=True)
    elif op == "break":  # there, but not readable as a file
        path.unlink()
        path.mkdir()
        broken.append(path)
    elif broken:
        path = broken.pop()
        if path.is_dir():
            shutil.rmtree(path)
            path.write_text(SOURCES[path.suffix](r), encoding="utf-8")


#: Stats that describe the run, not the repository.
_ABOUT_THE_RUN = ("performance", "build_id", "created_at", "parse_cache_invalidated", "incremental")


def _scrub(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    return {k: _scrub(v) for k, v in value.items() if k not in _ABOUT_THE_RUN}


def _snapshot(out: Path) -> dict[str, object]:
    snap: dict[str, object] = {}
    for path in sorted(p for p in out.rglob("*") if p.is_file()):
        rel = path.relative_to(out).as_posix()
        # Per-machine marker, and the changelog against the previous build.
        if rel in ("local.json", "human/CHANGELOG.md"):
            continue
        if rel in ("agent/manifest.json", "agent/stats.json"):
            data = _scrub(json.loads(path.read_bytes()))
            for name in ("human/CHANGELOG.md", "agent/stats.json"):
                data.get("checksums", {}).pop(name, None)
            if isinstance(data.get("files"), dict):  # a count in stats.json
                data["files"].pop("CHANGELOG.md", None)
            if "written" in data:
                data["written"] = [w for w in data["written"] if w != "human/CHANGELOG.md"]
            snap[rel] = data
        else:
            snap[rel] = path.read_bytes()
    return snap


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_incremental_equals_clean(tmp_path: Path, seed: int) -> None:
    r = random.Random(seed)
    repo, kept, clean = tmp_path / "repo", tmp_path / "kept", tmp_path / "clean"
    for rel in [_path(r) for _ in range(8)]:
        _write(repo, rel, SOURCES[Path(rel).suffix](r))
    for name in r.sample(list(CONFIGS), 3):
        _write(repo, name, CONFIGS[name](r))
    build = ["build", str(repo), "--jobs", "1", "--parse-timeout", "0", "-o"]
    assert main([*build, str(kept), "--incremental"]) == 0
    broken: list[Path] = []
    for step in range(8):
        for _ in range(r.choice([1, 1, 2])):
            _edit(r, repo, broken)
        shutil.rmtree(clean, ignore_errors=True)
        assert main([*build, str(kept), "--incremental"]) == main([*build, str(clean)])
        got, want = _snapshot(kept), _snapshot(clean)
        differ = [k for k in sorted(got.keys() | want.keys()) if got.get(k) != want.get(k)]
        assert not differ, f"seed {seed}, step {step}: {differ}"
