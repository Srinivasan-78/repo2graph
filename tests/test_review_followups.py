"""The defects the last review of PR 558 left for later."""

from __future__ import annotations

import itertools
import json

import pytest
from conftest import assert_linear

import repo2graph.export as export
from repo2graph import cli
from repo2graph.chunks import iter_chunks
from repo2graph.config import load as load_config
from repo2graph.discovery import _glob_parts, _glob_re, _glob_walk, matches_any
from repo2graph.discovery import _many_wildcards as many_wildcards
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.imports import import_targets
from repo2graph.mcp.retrieval import tool_repo_neighbours
from repo2graph.parse import _cjs_forwarding, component_script, parse_import_details
from repo2graph.query import Index


def _graph(root, files):
    src = root / "src"
    src.mkdir()
    for name, text in files.items():
        (src / name).write_text(text, encoding="utf8", newline="\n")
    return build(src, jobs=1)


def _calls(g):
    return {(e["src"], e["dst"]) for e in g.edges if e["type"] in ("CALLS", "CALLS_EXTERNAL")}


@pytest.mark.parametrize("pattern", ["*a*a*a*a*b", "**a**a**a**a**b", "**/a/**/a/**/a/**/a/**/b"])
def test_a_pattern_with_many_wildcards_does_not_backtrack(pattern):
    def run(n):
        assert not matches_any("a" * n, [pattern])
        assert not matches_any("a/" * (n // 2) + "a", [pattern])

    assert_linear(run, 400)


def test_walking_a_glob_agrees_with_its_regex():
    """`_glob_walk` replaces the regex past three wildcards, so it must mean the same."""
    import re

    from repo2graph.discovery import _GLOB_FLAGS, _WILD

    pieces = ["**/", "**", "*", "a", "b/", "?", "[ab]", "a.b"]
    paths = ["".join(p) for n in range(1, 6) for p in itertools.product("ab/", repeat=n)]
    paths += ["a.b", "a/a.b", "b/a.b/a", "a//b"]
    for n in (1, 2, 3):
        for combo in itertools.product(pieces, repeat=n):
            pattern = "".join(combo)
            parts = tuple(
                p if p in _WILD else re.compile(p, _GLOB_FLAGS) for p in _glob_parts(pattern)
            )
            rx = _glob_re(pattern)
            for path in paths:
                assert _glob_walk(parts, path) == bool(rx.match(path)), (pattern, path)


def test_an_ordinary_config_with_several_wildcards_is_accepted(tmp_path):
    pattern = "**/test*/**/fixtures/**/*.snap.*"
    (tmp_path / ".repo2graph.toml").write_text(f'exclude = ["{pattern}"]\n', encoding="utf8")
    load_config(tmp_path)
    assert many_wildcards(pattern)
    assert matches_any("x/tests/y/fixtures/z/a.snap.js", [pattern])
    assert not matches_any("x/tests/y/fixtures/z/a.js", [pattern])


@pytest.mark.parametrize("text", ["<script>", "<script>x</script", "<script"])
def test_unclosed_script_tags_are_read_in_linear_time(text):
    assert_linear(lambda n: component_script((text * n).encode()), 100_000)


def test_script_blocks_keep_their_lines_and_language():
    raw = b"<template/>\n<SCRIPT lang='ts'>\nlet a = 1\n</SCRIPT >\n<script>\nlet b\n</script>\n"
    lang, code = component_script(raw)
    assert lang == "typescript"
    assert [line.strip() for line in code.decode().split("\n")][:7] == [
        "", "", "let a = 1", "", "", "let b", "",
    ]  # fmt: skip


def test_a_rebuild_that_fails_midway_leaves_the_build_ids_agreeing(tmp_path, monkeypatch):
    staging, target = tmp_path / "staging", tmp_path / "target"
    for d, text in ((staging, "new"), (target, "old")):
        (d / "agent").mkdir(parents=True)
        (d / "agent" / "manifest.json").write_text(text)
        (d / "local.json").write_text(text)
    real = export._rename

    def busy(src, dst):
        if src == staging / "agent":
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(export, "_rename", busy)
    with pytest.raises(PermissionError):
        export._swap_entries(staging, target)
    assert (target / "local.json").read_text() == "old"
    assert (target / "agent" / "manifest.json").read_text() == "old"


def test_a_rebuild_that_fails_on_the_last_entry_restores_the_ones_before(tmp_path, monkeypatch):
    """`agent/` is replaced, then `local.json` refuses: the old `agent/` must come back,
    or the new manifest sits beside the old build id and MCP calls the index foreign."""
    staging, target = tmp_path / "staging", tmp_path / "target"
    for d, text in ((staging, "new"), (target, "old")):
        (d / "agent").mkdir(parents=True)
        (d / "agent" / "manifest.json").write_text(text)
        (d / "local.json").write_text(text)
    real = export._rename

    def busy(src, dst):
        if src == staging / "local.json":
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(export, "_rename", busy)
    with pytest.raises(PermissionError):
        export._swap_entries(staging, target)
    assert (target / "local.json").read_text() == "old"
    assert (target / "agent" / "manifest.json").read_text() == "old"
    assert not [p for p in target.iterdir() if ".old." in p.name]


def test_an_entry_swap_drops_what_the_new_build_no_longer_writes(tmp_path):
    staging, target = tmp_path / "staging", tmp_path / "target"
    (staging / "agent").mkdir(parents=True)
    (staging / "agent" / "manifest.json").write_text("new")
    (target / "human").mkdir(parents=True)
    (target / "human" / "overview.md").write_text("stale map")
    (target / "graph.sqlite").write_text("open cache")
    (target / ".gitignore").write_text("mine")
    export._swap_entries(staging, target)
    assert sorted(p.name for p in target.iterdir()) == [".gitignore", "agent", "graph.sqlite"]


def test_a_comment_inside_an_import_hides_nothing():
    raw = "from .billing import (\n    charge,  # noqa, really\n    refund,\n)"
    assert [d.name for d in parse_import_details(raw, "python")] == ["charge", "refund"]
    raw = "from pkg import (\n    a,  # why\n    b,\n)"
    assert import_targets(raw, "python") == ["pkg.a", "pkg.b"]


def test_a_default_import_beside_named_ones_is_kept():
    raw = "import D, {\n  x, // why\n  y as z,\n} from './a'"
    got = {(d.name, d.alias) for d in parse_import_details(raw, "javascript")}
    assert got == {("x", None), ("y", "z"), ("default", "D")}


def test_a_route_decorator_is_not_a_call_to_a_method_of_the_same_name(tmp_path):
    api = (
        "from fastapi import FastAPI\n\napp = FastAPI()\n\n\n"
        "class Gateway:\n    def post(self):\n        return 1\n\n\n"
        "@app.post('/x')\ndef handler():\n    return 2\n"
    )
    assert ("sym:api.py::handler", "sym:api.py::Gateway.post") not in _calls(
        _graph(tmp_path, {"api.py": api})
    )


def test_a_decorator_from_this_repository_is_still_a_call(tmp_path):
    reg = (
        "class Registry:\n    def add(self, fn):\n        return fn\n\n\n"
        "class Other:\n    def add(self, fn):\n        return fn\n\n\n"
        "reg = Registry()\n\n\n@reg.add\ndef task():\n    return 1\n"
    )
    calls = _calls(_graph(tmp_path, {"reg.py": reg}))
    assert ("sym:reg.py::task", "sym:reg.py::Registry.add") in calls
    assert ("sym:reg.py::task", "sym:reg.py::Other.add") not in calls


@pytest.mark.parametrize("callers, sampled", [(3, False), (30, True)])
def test_a_sampled_neighbour_list_says_so(tmp_path, callers, sampled):
    files = {"m.py": "def target():\n    return 1\n"}
    for i in range(callers):
        files[f"c{i}.py"] = f"from m import target\n\n\ndef call{i}():\n    return target()\n"
    g = _graph(tmp_path, files)
    dump_all(g, iter_chunks(g), tmp_path / "out", {"jsonl"})
    reply = tool_repo_neighbours(Index(tmp_path / "out"), "sym:m.py::target", format="json")
    assert json.loads(str(reply)[str(reply).index("{") :])["truncated"] is sampled


def test_github_reports_a_bad_repository_name():
    with pytest.raises(SystemExit, match="error:"):
        cli.main(["github", "bad spec"])


@pytest.mark.parametrize("lang", ["javascript", "typescript", "tsx"])
def test_an_apostrophe_in_a_comment_between_imported_names_opens_no_string(lang):
    names = "{\n  spare,\n  // the helpers below don't tree-shake\n  work, /* it's */\n}"
    assert import_targets(f"import {names} from './foo';", lang) == ["./foo"]
    assert import_targets(f"export {names} from './foo';", lang) == ["./foo"]
    assert import_targets(f"const {names} = require('./foo')", lang) == ["./foo"]


@pytest.mark.parametrize(
    "member",
    [
        "files: `${__dirname}/*.js`,",
        "isUrl: (s) => /^https?:\\/\\//.test(s),",
        "quoted: (s) => !/[\"'/]/.test(s),",
        "name: 'util', // don't remove\n",
        "/** The user's limits. */",
        "// old: require('./gone'),\n",
    ],
)
def test_module_exports_loads_what_it_requires_and_nothing_else(member):
    raw = f"module.exports = {{\n  work: require('./work').work, {member}  ...require('./util')\n}}"
    assert import_targets(raw, "javascript") == ["./work", "./util"]


@pytest.mark.parametrize(
    "member",
    [
        "{0}: require('./{0}'),",
        "...require('./{0}'),",
        "u{0}: (b) => `${{b ? `${{b}}/*` : '*'}}`, {0}: require('./{0}'),",
        "q{0}(s) {{ return /^https?:\\/\\//.test(s); }}, {0}: require('./{0}'),",
        "{0}: require('./{0}').{0}, // don't remove, was: require('./gone')",
    ],
)
@pytest.mark.parametrize("count", [2, 12])
def test_a_commonjs_barrel_links_every_module_it_loads(tmp_path, member, count):
    names = [f"m{i}" for i in range(count)]
    for name in names:
        (tmp_path / f"{name}.js").write_text(f"exports.{name} = 1;\n", encoding="utf-8")
    body = "\n  ".join(member.format(name) for name in names)
    (tmp_path / "index.js").write_text(f"module.exports = {{\n  {body}\n}};\n", encoding="utf-8")
    imports = {e["dst"] for e in build(tmp_path).edges if e["type"] == "IMPORTS"}
    assert imports == {f"file:{name}.js" for name in names}


@pytest.mark.parametrize(
    "text",
    [
        "module.exports = { a: require('./a') };",
        "module.exports = { b: 1, v1: { a: require('./a') } };",
        "module.exports = { c: wrap(require('./a')) };",
        "module.exports = [process.env.X ? require('./a') : null];",
        "module.exports = wrap(require('./a').a);",
        "module.exports = app.use(require('./a'))" + ".use(b)" * 40 + ";",
        "const k = { a: require('./a') };\nmodule.exports = k;",
        "module.exports = { a: require('./a')! as A };",
    ],
)
def test_a_commonjs_barrel_hands_on_what_it_requires_at_any_depth(tmp_path, text):
    (tmp_path / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    (tmp_path / "index.ts").write_text(text + "\n", encoding="utf-8")
    (tmp_path / "own.ts").write_text("const own = wrap(require('./a'));\n", encoding="utf-8")
    imports = {e["src"]: e.get("reexport") for e in build(tmp_path).edges if e["type"] == "IMPORTS"}
    assert imports == {"file:index.ts": True, "file:own.ts": None}


def test_the_climb_from_a_require_to_its_export_is_bounded():
    climbed = []

    class Link:  # one call of an endless `.use(require(..)).use(..)` chain
        type = "call_expression"

        def child_by_field_name(self, _name):
            return None

        @property
        def parent(self):
            climbed.append(1)
            assert len(climbed) < 100, "each level costs a walk from the root"
            return self

    assert _cjs_forwarding(b"", Link()) == "module.exports"
