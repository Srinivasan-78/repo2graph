"""Tests for PR 4: Scoped Call Resolution, Evidence Metadata, Import Aliases,
Strictness Modes, Quality Metrics, Base Subtypes, and Path Precedence (Issues #270-#277)."""

import json
import subprocess
from pathlib import Path

import pytest

from repo2graph import graph as graph_mod
from repo2graph.cli import main
from repo2graph.discovery import explain_path
from repo2graph.export import load_parse_cache, make_paths
from repo2graph.graph import PARALLEL_MIN_FILES, build
from repo2graph.parse import BuildConfig, ParseError, parse_import_details, parse_source

# ==============================================================================
# Issue 11 (#270) & Issue 12 (#271): Scoped Call Resolution & Evidence Metadata
# ==============================================================================


def test_scoped_call_resolution_tiers(tmp_path: Path):
    """Verify call resolution prefers class, file, and import scopes over global matches."""
    # File A has a class with method `save` and calls it from another method in the same class
    file_a = tmp_path / "service.py"
    file_a.write_text(
        "class DataService:\n"
        "    def save(self):\n"
        "        return 'saved'\n"
        "    def execute(self):\n"
        "        return self.save()\n"
        "\n"
        "def helper():\n"
        "    return 'local_helper'\n"
        "\n"
        "def run():\n"
        "    return helper()\n",
        encoding="utf8",
    )

    # File B also defines `save` and `helper` globally
    file_b = tmp_path / "storage.py"
    file_b.write_text(
        "def save():\n    return 'storage_saved'\n\ndef helper():\n    return 'storage_helper'\n",
        encoding="utf8",
    )

    # File C defines an unambiguous unique global function
    file_c = tmp_path / "unique.py"
    file_c.write_text(
        "def unique_action():\n    return 42\n\ndef caller():\n    return unique_action()\n",
        encoding="utf8",
    )

    g = build(tmp_path)

    # 1. Check same_class resolution: DataService.execute -> DataService.save
    exec_call_edges = [
        e
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == "sym:service.py::DataService.execute"
    ]
    assert len(exec_call_edges) == 1
    assert exec_call_edges[0]["dst"] == "sym:service.py::DataService.save"
    assert exec_call_edges[0]["resolution_kind"] == "same_class"
    assert exec_call_edges[0]["confidence"] == 1.0
    assert exec_call_edges[0]["candidate_count"] == 2  # DataService.save and storage.py:save

    # 2. Check same_file resolution: service.py:run -> service.py:helper
    run_call_edges = [
        e for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:service.py::run"
    ]
    assert len(run_call_edges) == 1
    assert run_call_edges[0]["dst"] == "sym:service.py::helper"
    assert run_call_edges[0]["resolution_kind"] == "same_file"
    assert run_call_edges[0]["confidence"] == 1.0

    # 3. Check unique_global_name resolution: unique.py:caller -> unique.py:unique_action
    unique_call_edges = [
        e for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:unique.py::caller"
    ]
    assert len(unique_call_edges) == 1
    assert unique_call_edges[0]["dst"] == "sym:unique.py::unique_action"
    assert unique_call_edges[0]["resolution_kind"] in ("same_file", "unique_global_name")
    assert unique_call_edges[0]["confidence"] == 1.0


def test_call_edges_carry_evidence_metadata(tmp_path: Path):
    """Every CALLS and CALLS_EXTERNAL edge carries resolution_kind, candidate_count, call_kind."""
    src = tmp_path / "main.py"
    src.write_text(
        "def action():\n    return 1\n\ndef run():\n    action()\n    unknown_ext_func()\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    run_calls = [e for e in g.edges if e["src"] == "sym:main.py::run"]

    # Internal call
    int_call = next(e for e in run_calls if e["type"] == "CALLS")
    assert int_call["dst"] == "sym:main.py::action"
    assert "resolution_kind" in int_call
    assert "candidate_count" in int_call
    assert "call_kind" in int_call
    assert int_call["call_kind"] == "static"

    # External call
    ext_call = next(e for e in run_calls if e["type"] == "CALLS_EXTERNAL")
    assert ext_call["dst"] == "external:unknown_ext_func"
    assert ext_call["resolution_kind"] == "unresolved_external"
    assert ext_call["candidate_count"] == 0
    assert ext_call["call_kind"] == "static"


# ==============================================================================
# Issue 13 (#272): Import Parsing and Alias Resolution
# ==============================================================================


def test_import_alias_resolution(tmp_path: Path):
    """Calls through aliased imports resolve to the target symbol with resolution_kind='import_alias'."""
    (tmp_path / "lib.py").write_text(
        "def perform_calculation(x):\n    return x * 2\n",
        encoding="utf8",
    )
    (tmp_path / "client.py").write_text(
        "from lib import perform_calculation as calc\n\ndef run():\n    return calc(10)\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    run_calls = [e for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:client.py::run"]
    assert len(run_calls) == 1
    assert run_calls[0]["dst"] == "sym:lib.py::perform_calculation"
    assert run_calls[0]["resolution_kind"] == "import_alias"
    assert run_calls[0]["confidence"] == 1.0


def test_import_resolution_metrics_tracked(tmp_path: Path):
    """Stats track resolved vs unresolved imports."""
    (tmp_path / "local_mod.py").write_text("def ok(): return 1\n", encoding="utf8")
    (tmp_path / "main.py").write_text(
        "import os\nimport sys\nimport local_mod\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    assert g.stats["imports_resolved"] >= 1  # local_mod
    assert g.stats["imports_unresolved"] >= 2  # os, sys


# ==============================================================================
# Issue 14 (#273): Call Categories & Decorators
# ==============================================================================


def test_call_categories_and_decorators(tmp_path: Path):
    """CALLS edges distinguish call_kind: static, decorator, dynamic, possible."""
    code = (
        "def my_decorator(f):\n"
        "    return f\n"
        "\n"
        "@my_decorator\n"
        "def decorated_func():\n"
        "    return 42\n"
        "\n"
        "def dynamic_caller(obj):\n"
        "    getattr(obj, 'run')\n"
        "    return obj\n"
    )
    (tmp_path / "app.py").write_text(code, encoding="utf8")

    g = build(tmp_path)

    # Decorator call on decorated_func
    dec_calls = [
        e
        for e in g.edges
        if e["src"] == "sym:app.py::decorated_func" and e["call_kind"] == "decorator"
    ]
    assert len(dec_calls) >= 1
    assert dec_calls[0]["dst"] == "sym:app.py::my_decorator"

    # Dynamic call inside dynamic_caller
    dyn_calls = [
        e
        for e in g.edges
        if e["src"] == "sym:app.py::dynamic_caller" and e["call_kind"] == "dynamic"
    ]
    assert len(dyn_calls) >= 1


# ==============================================================================
# Issue 15 (#274): Graph-Quality Metrics and Stats Reporting
# ==============================================================================


def test_graph_quality_metrics_in_stats_and_manifest(tmp_path: Path):
    """Quality metrics are populated in g.stats, stats.json, and manifest.json."""
    (tmp_path / "a.py").write_text("def f(): return 1\n", encoding="utf8")
    (tmp_path / "b.py").write_text("from a import f\ndef g(): return f()\n", encoding="utf8")

    out = tmp_path / "out"
    rc = main(["build", str(tmp_path), "-o", str(out), "--formats", "jsonl,overview"])
    assert rc == 0

    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert "quality_metrics" in manifest
    qm = manifest["quality_metrics"]
    assert qm["files_discovered"] >= 2
    assert qm["files_parsed"] >= 2
    assert qm["parse_errors"] == 0
    assert qm["calls_scoped"] >= 1

    stats = json.loads((out / "agent" / "stats.json").read_text(encoding="utf8"))
    assert "calls_scoped" in stats
    assert "imports_resolved" in stats


def test_cli_stats_command_human_readable_and_json(tmp_path: Path, capsys):
    """`repo2graph stats` still prints raw JSON by default; `--format text` summarises.

    The default is asserted with no `--format` at all, because that is the half
    nothing pinned: the original test passed `--format text` explicitly while
    its own name claimed to be testing the default. Bare `stats` printing the
    raw `stats.json` is the pre-PR contract -- there was no `--format` flag
    before this feature -- and `test_existing_subcommands_are_untouched`
    in tests/test_rag.py depends on it, as does any caller piping it to jq.
    """
    (tmp_path / "a.py").write_text("def a(): return 1\n", encoding="utf8")
    out = tmp_path / "out"
    main(["build", str(tmp_path), "-o", str(out)])
    capsys.readouterr()

    # Default, no --format: unchanged from before the flag existed.
    main(["stats", "-o", str(out)])
    data = json.loads(capsys.readouterr().out)
    assert "files" in data
    assert "nodes" in data

    # --format text is the opt-in the flag was added for.
    main(["stats", "-o", str(out), "--format", "text"])
    out_text = capsys.readouterr().out
    assert "repo2graph Index Quality & Coverage Summary" in out_text
    assert "Files Discovered:" in out_text
    assert "Call Resolution Quality:" in out_text

    # Both JSON spellings agree.
    main(["stats", "-o", str(out), "--json"])
    assert "nodes" in json.loads(capsys.readouterr().out)

    main(["stats", "-o", str(out), "--format", "json"])
    assert "nodes" in json.loads(capsys.readouterr().out)


# ==============================================================================
# Issue 16 (#275): Parser Strictness Modes
# ==============================================================================


def test_parser_strictness_policies(tmp_path: Path):
    """Test best-effort, warn, and strict parse policies on invalid syntax."""
    bad_code = "def broken(x = ):\n    ???\n"
    (tmp_path / "broken.py").write_text(bad_code, encoding="utf8")

    # 1. best-effort: succeeds, counts parse errors
    g_best = build(tmp_path, config=BuildConfig(parse_policy="best-effort"))
    assert g_best.stats["parse_errors"] > 0
    assert g_best.stats["files_with_parse_errors"] == 1

    # 2. warn: succeeds, records errors
    g_warn = build(tmp_path, config=BuildConfig(parse_policy="warn"))
    assert g_warn.stats["parse_errors"] > 0

    # 3. strict: raises ParseError
    with pytest.raises(ParseError):
        build(tmp_path, config=BuildConfig(parse_policy="strict"))


def test_cli_parse_policy_flag_strict(tmp_path: Path):
    """CLI exits with error under --parse-policy strict when syntax error is present."""
    (tmp_path / "broken.py").write_text("def broken(x = ):\n    ???\n", encoding="utf8")
    out = tmp_path / "out"

    with pytest.raises(SystemExit) as excinfo:
        main(["build", str(tmp_path), "-o", str(out), "--parse-policy", "strict"])
    assert excinfo.value.code != 0


# ==============================================================================
# Issue 17 (#276): Inheritance / Interface Relationship Extraction
# ==============================================================================


def test_inheritance_relationship_subtypes(tmp_path: Path):
    """Java class extending and implementing interfaces produces EXTENDS and IMPLEMENTS subtypes."""
    java_code = (
        "interface Runnable {}\n"
        "interface AutoCloseable {}\n"
        "class BaseTask {}\n"
        "class Worker extends BaseTask implements Runnable, AutoCloseable {}\n"
    )
    (tmp_path / "Tasks.java").write_text(java_code, encoding="utf8")

    g = build(tmp_path)
    worker_edges = [
        e for e in g.edges if e["src"] == "sym:Tasks.java::Worker" and e["type"] == "INHERITS"
    ]
    assert len(worker_edges) == 3

    # Check subtypes
    extends_edge = next(e for e in worker_edges if e["dst"] == "sym:Tasks.java::BaseTask")
    assert extends_edge["subtype"] == "EXTENDS"

    implements_edges = [e for e in worker_edges if e["subtype"] == "IMPLEMENTS"]
    assert len(implements_edges) == 2
    impl_dests = {e["dst"] for e in implements_edges}
    assert "sym:Tasks.java::Runnable" in impl_dests
    assert "sym:Tasks.java::AutoCloseable" in impl_dests


def test_stdlib_base_types_not_falsely_linked(tmp_path: Path):
    """Common standard base names like Object or Exception do not falsely link across files."""
    (tmp_path / "models.py").write_text(
        "class MyModel(Object):\n    pass\n",
        encoding="utf8",
    )
    # Unrelated file that happens to define a function or class named Object
    (tmp_path / "parser.py").write_text(
        "class Object:\n    pass\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    # MyModel in models.py does not import parser.py, so it should NOT link to parser.py:Object
    model_edges = [
        e for e in g.edges if e["src"] == "sym:models.py::MyModel" and e["type"] == "INHERITS"
    ]
    assert len(model_edges) == 0
    assert g.stats["unresolved_bases"] >= 1


# ==============================================================================
# Issue 18 (#277): Exclusion/Inclusion Precedence & Explain-Path
# ==============================================================================


def test_explain_path_precedence_rules(tmp_path: Path):
    """Test explain_path reports the exact determining rule and step."""
    # Setup files
    (tmp_path / "normal.py").write_text("print(1)\n", encoding="utf8")
    (tmp_path / ".env").write_text("KEY=secret\n", encoding="utf8")
    (tmp_path / "binary.dat").write_bytes(b"\x00\x01\x02")

    node_modules = tmp_path / "node_modules"
    node_modules.mkdir()
    (node_modules / "pkg.js").write_text("console.log(1)\n", encoding="utf8")

    # 1. Normal file -> included
    res = explain_path(tmp_path, tmp_path / "normal.py")
    assert res["included"] is True
    assert res["rule"] == "included"

    # 2. Skip dir -> skip_dir (step 2)
    res_skip = explain_path(tmp_path, node_modules / "pkg.js")
    assert res_skip["included"] is False
    assert res_skip["rule"] == "skip_dir"
    assert res_skip["precedence_step"] == 2

    # 3. Secret file -> secret_file (step 7)
    res_secret = explain_path(tmp_path, tmp_path / ".env")
    assert res_secret["included"] is False
    assert res_secret["rule"] == "secret_file"
    assert res_secret["precedence_step"] == 7

    # 4. Binary file -> binary (step 10)
    res_bin = explain_path(tmp_path, tmp_path / "binary.dat")
    assert res_bin["included"] is False
    assert res_bin["rule"] == "binary"
    assert res_bin["precedence_step"] == 10

    # 5. Non-existent file -> not_found (step 1)
    res_nf = explain_path(tmp_path, tmp_path / "does_not_exist.py")
    assert res_nf["included"] is False
    assert res_nf["rule"] == "not_found"

    # 6. Include glob filter -> not_included (step 8)
    res_inc = explain_path(tmp_path, tmp_path / "normal.py", include_globs=["*.js"])
    assert res_inc["included"] is False
    assert res_inc["rule"] == "not_included"


def test_explain_path_models_the_path_shape_rules_discover_applies(tmp_path: Path):
    """`explain-path` must not answer INCLUDED for a file no build will index.

    `discover()` drops a path that is not encodable UTF-8 and one holding a
    control, line-separator or hidden character. `explain_path` modelled
    neither, so a zero-width space in a filename -- legal on NTFS and ext4 --
    got `INCLUDED`, `precedence_step: 10`, while every build silently skipped
    it. The two walk the same rules or the explainer is lying.
    """
    from repo2graph.discovery import discover

    hidden = "we​irdzwsp.py"  # U+200B ZERO WIDTH SPACE
    (tmp_path / hidden).write_text("x = 1\n", encoding="utf8")
    (tmp_path / "plain.py").write_text("x = 1\n", encoding="utf8")

    found = {Path(f[1] if isinstance(f, tuple) else f).name for f in discover(tmp_path)}
    assert found == {"plain.py"}, found

    res = explain_path(tmp_path, tmp_path / hidden)
    assert res["included"] is False
    assert res["rule"] == "unsafe_path"
    assert res["precedence_step"] == 1

    # The ordinary file beside it is untouched by the new rule.
    assert explain_path(tmp_path, tmp_path / "plain.py")["included"] is True


PLAIN = {"a.py", "src/a.py"}
VENDORED = {"vendor/v.py", "deep/vendor/w.py"}
BUILT = {"build/b.py", "src/build/c.py"}


@pytest.mark.parametrize(
    "include, by_git, by_walk",
    [
        (None, PLAIN | {"src/b.js"}, PLAIN | {"src/b.js"}),
        (["*.py"], PLAIN | VENDORED | BUILT | {"node_modules/p/i.py"}, PLAIN),
        (["vendor/**"], {"vendor/v.py"}, {"vendor/v.py"}),
        (
            ["**/vendor/**", "src/**"],
            VENDORED | {"src/a.py", "src/b.js", "src/build/c.py"},
            VENDORED | {"src/a.py", "src/b.js"},
        ),
        (["build/**"], {"build/b.py"}, {"build/b.py"}),
    ],
)
@pytest.mark.parametrize("git", [True, False], ids=["git", "walk"])
def test_explain_path_includes_exactly_the_files_a_build_does(
    tmp_path: Path, git, include, by_git, by_walk
):
    """Without git, `--include "*.py"` leaves vendor/ out, and explain-path said INCLUDED."""
    from repo2graph.discovery import discover

    names = {*PLAIN, *VENDORED, *BUILT, "src/b.js", "node_modules/p/i.py"}
    names |= {"credentials.json", ".env"}
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x = 1\n", encoding="utf8")
    if git:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    built = {rel for rel, _ in discover(tmp_path, include, announce=False)}
    said = {n for n in names if explain_path(tmp_path, n, include_globs=include)["included"]}
    assert built == said == (by_git if git else by_walk)


def test_cli_explain_path_command(tmp_path: Path, capsys):
    """CLI explain-path command outputs decision in human-readable and json formats."""
    (tmp_path / "test.py").write_text("x = 1\n", encoding="utf8")

    # Text output
    rc = main(["explain-path", "test.py", "-r", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Decision:        INCLUDED" in out
    assert "Rule:            included" in out

    # JSON output
    rc_json = main(["explain-path", "test.py", "-r", str(tmp_path), "--json"])
    assert rc_json == 0
    out_json = capsys.readouterr().out
    res = json.loads(out_json)
    assert res["included"] is True
    assert res["rule"] == "included"


# ==============================================================================
# Regression tests for the PR #325 review findings.
#
# Each of these was written against a reproduced failure, so each is a detector:
# reverting its fix turns exactly this test red. Edge assertions are literal
# `(src, dst, kind)` tuples hand-derived from the fixture above them -- never a
# value the code under test computed (CONTRIBUTING.md).
# ==============================================================================


def test_self_recursive_call_resolves_to_itself(tmp_path: Path):
    """A top-level function calling its own name recurses; it does not bind elsewhere.

    Every tier filtered the calling symbol out with `c != sid`, so `helper`'s
    recursive call was handed to the same-named *method* at confidence 1.0 and
    the recursion edge disappeared: one edge, confidently wrong.
    """
    (tmp_path / "m.py").write_text(
        "class X:\n"
        "    def helper(self):\n"
        "        return 0\n"
        "\n"
        "def helper(n):\n"
        "    return helper(n - 1)\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    got = {
        (e["src"], e["dst"], e["resolution_kind"])
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == "sym:m.py::helper"
    }
    assert got == {("sym:m.py::helper", "sym:m.py::helper", "self_recursive")}

    edge = next(e for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:m.py::helper")
    assert edge["confidence"] == 1.0
    assert edge["scope_distance"] == 0


def test_unambiguous_method_recursion_keeps_its_self_edge(tmp_path: Path):
    """A method whose name is unique in its file recurses onto itself, confidently."""
    (tmp_path / "p.py").write_text(
        "class Z:\n    def only(self, n):\n        return self.only(n - 1)\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    got = {
        (e["src"], e["dst"], e["resolution_kind"], e["confidence"])
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == "sym:p.py::Z.only"
    }
    assert got == {("sym:p.py::Z.only", "sym:p.py::Z.only", "self_recursive", 1.0)}


def test_a_methods_own_name_is_never_bound_confidently(tmp_path: Path):
    """`c.to_dict()` inside `Report.to_dict` is never a self-call.

    The call has a receiver that is not self, so the caller is not a candidate
    (audit round 2: receiver-aware tier 0) and the sibling is the only reading.

    This is the shape of repo2graph's own doctor.py:61,
    `[c.to_dict() for c in self.checks]`, which an earlier version of this fix
    resolved to `Report.to_dict` itself and got confidently wrong.
    """
    (tmp_path / "r.py").write_text(
        "class Item:\n"
        "    def to_dict(self):\n"
        "        return {}\n"
        "\n"
        "\n"
        "class Report:\n"
        "    def to_dict(self):\n"
        "        return {'items': [c.to_dict() for c in self.items]}\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    got = {
        (e["dst"], e["resolution_kind"], e["confidence"])
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == "sym:r.py::Report.to_dict"
    }
    assert got == {("sym:r.py::Item.to_dict", "same_file", 0.5)}  # `c` is untyped


def test_method_recursion_survives_a_same_named_sibling(tmp_path: Path):
    """Recursion is never dropped, even when the name is ambiguous in the file.

    The bug this guards: every tier excluded the caller with `c != sid`, so the
    self-edge could not be emitted at all and the call was handed wholesale to
    the sibling at confidence 1.0.
    """
    (tmp_path / "n.py").write_text(
        "def work(n):\n"
        "    return n\n"
        "\n"
        "\n"
        "class Y:\n"
        "    def work(self, n):\n"
        "        return self.work(n - 1)\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    got = {
        (e["dst"], e["confidence"])
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == "sym:n.py::Y.work"
    }
    # `self.work()` is a self-call: the module-level `work` is not a reading.
    assert got == {("sym:n.py::Y.work", 1.0)}, "the recursion edge must survive"


def test_decorator_call_counted_once(tmp_path: Path):
    """A Python decorator is one call, not two.

    `decorated_definition` and `prev_sibling` both matched the same decorator
    node -- in tree-sitter-python the function_definition's prev_sibling *is*
    the decorator -- so `count` came out 2 on every decorated def in the repo.
    """
    (tmp_path / "app.py").write_text(
        "def deco(f):\n    return f\n\n\n@deco\ndef target():\n    return 1\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    edges = [e for e in g.edges if e["type"] == "CALLS" and e["src"] == "sym:app.py::target"]
    assert len(edges) == 1
    assert edges[0]["dst"] == "sym:app.py::deco"
    assert edges[0]["call_kind"] == "decorator"
    assert edges[0]["count"] == 1


def test_stacked_decorators_each_counted_once(tmp_path: Path):
    """Two decorators produce two edges of one call each, not two of two."""
    (tmp_path / "stack.py").write_text(
        "def first(f):\n    return f\n\n\n"
        "def second(f):\n    return f\n\n\n"
        "@first\n@second\ndef target():\n    return 1\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    got = {
        (e["dst"], e["count"])
        for e in g.edges
        if e["type"] == "CALLS" and e["src"] == "sym:stack.py::target"
    }
    assert got == {("sym:stack.py::first", 1), ("sym:stack.py::second", 1)}


def test_dynamic_call_kind_is_language_scoped():
    """`send` is an ordinary Python method name, not a dynamic invocation.

    The heuristic matched a flat name list against the bare callee, so
    `queue.send(msg)`, `channel.send(x)` and `fn.apply(...)` were all published
    as `call_kind='dynamic'` evidence in every language.
    """
    pf = parse_source(
        b"class Q:\n"
        b"    def send(self, m):\n"
        b"        return m\n"
        b"\n"
        b"def push(q, m):\n"
        b"    q.send(m)\n"
        b"    return getattr(q, 'send')\n",
        "python",
    )
    push = next(s for s in pf.symbols if s.qualname == "push")
    kinds = {d["name"]: d["kind"] for d in push.call_details}
    assert kinds["send"] == "static"
    assert kinds["getattr"] == "dynamic"

    # ... while `apply` in JS, where it really is the dynamic-invocation idiom,
    # still reports dynamic.
    js = parse_source(b"function run(fn) {\n  return fn.apply(this, []);\n}\n", "javascript")
    run = next(s for s in js.symbols if s.qualname == "run")
    assert {d["name"]: d["kind"] for d in run.call_details}["apply"] == "dynamic"


def test_csharp_and_php_import_alias_fields():
    """C# writes `alias = target`; PHP writes `target as alias`. Both were inverted.

    `using Foo = Bar.Baz;` parsed to `module='Foo', alias='Bar'`, so a call to
    `Bar(...)` resolved at confidence 1.0 to a symbol named `Foo` while the real
    alias resolved to nothing.
    """
    (cs_alias,) = parse_import_details("using Foo = Bar.Baz;", "csharp")
    assert (cs_alias.module, cs_alias.name, cs_alias.alias) == ("Bar.Baz", "Baz", "Foo")

    (cs_plain,) = parse_import_details("using System.Text;", "csharp")
    assert (cs_plain.module, cs_plain.name, cs_plain.alias) == ("System.Text", "Text", None)

    (cs_static,) = parse_import_details("using static System.Math;", "csharp")
    assert (cs_static.module, cs_static.name, cs_static.alias) == ("System.Math", "Math", None)

    (php_alias,) = parse_import_details("use Foo\\Bar as Baz;", "php")
    assert (php_alias.module, php_alias.name, php_alias.alias) == ("Foo\\Bar", "Bar", "Baz")

    (php_plain,) = parse_import_details("use Foo\\Bar;", "php")
    assert (php_plain.module, php_plain.name, php_plain.alias) == ("Foo\\Bar", "Bar", None)


def test_long_named_import_still_yields_details():
    """Import details parse the full text, not the 300-char artifact cap.

    `imports` is capped for artifact size and `parse_import_details` consumed
    that capped string, so a barrel import lost its closing brace and its
    `from "./mod"` and produced zero details -- every binding invisible to
    tier-3 resolution, with nothing recording the loss.
    """
    names = ", ".join(f"name{i:03d}" for i in range(40))
    src = f'import {{ {names} }} from "./mod";\n'
    assert len(src) > 300, "fixture must exceed the truncation cap to be a detector"

    pf = parse_source(src.encode("utf8"), "typescript")
    got = {d.name for d in pf.import_details}
    assert "name000" in got
    assert "name039" in got
    assert {d.module for d in pf.import_details} == {"./mod"}

    # The artifact cap itself is deliberate and stays.
    assert len(pf.imports[0]) == 300


def test_inherits_edges_do_not_duplicate_their_own_dst(tmp_path: Path):
    """`resolved_target` was a verbatim copy of the edge's `dst`, in every export."""
    (tmp_path / "h.py").write_text(
        "class Base:\n    pass\n\n\nclass Child(Base):\n    pass\n",
        encoding="utf8",
    )

    g = build(tmp_path)
    inherits = [e for e in g.edges if e["type"] == "INHERITS"]
    assert inherits, "fixture must produce an INHERITS edge to be a detector"
    assert all("resolved_target" not in e for e in inherits)
    assert inherits[0]["dst"] == "sym:h.py::Base"
    assert inherits[0]["raw_base"] == "Base"


def test_explain_path_reports_a_symlink_as_non_regular(tmp_path: Path):
    """`explain-path` must answer for the link, not its target.

    It resolved the path before `lstat`, so a symlink stat'd as its regular-file
    target and was reported INCLUDED -- for a path `discover()` drops, because
    discovery lstats what it walks. Same class as commit 8ddd010.
    """
    target = tmp_path / "real.py"
    target.write_text("REAL = 1\n", encoding="utf8")
    link = tmp_path / "link.py"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this platform")

    res = explain_path(tmp_path, link)
    assert res["included"] is False
    assert res["rule"] == "non_regular_file"

    # ... and that verdict matches what the build actually indexes.
    g = build(tmp_path)
    assert "file:real.py" in g.nodes
    assert "file:link.py" not in g.nodes


def test_cache_entry_round_trip_keeps_resolution_evidence():
    """A cache entry must carry every field call resolution reads back out of it.

    `import_details`, `call_details` and `base_details` were all missing from the
    serialised entry, so a cache hit reconstructed them empty: an aliased import
    became an external call, and every decorator call came back `static`.
    """
    src = (
        b"from lib import perform as run\n"
        b"\n"
        b"\n"
        b"class Child(Base):\n"
        b"    @deco\n"
        b"    def go(self):\n"
        b"        return run()\n"
    )
    pf = parse_source(src, "python")
    assert [d.alias for d in pf.import_details] == ["run"], "fixture must carry an alias"

    restored = graph_mod.entry_read(graph_mod.cache_entry("python", len(src), 7, pf, "d" * 64))
    assert restored is not None
    _, _, pf2, _ = restored
    assert pf2 is not None
    assert [(d.module, d.name, d.alias) for d in pf2.import_details] == [("lib", "perform", "run")]
    assert pf2.symbols == pf.symbols
    assert pf2 == pf


def test_a_cache_without_resolution_evidence_is_refused(tmp_path: Path):
    """A cache written before this PR must be rejected, not half-read.

    Its entries carry no `import_details`, `call_details` or `base_details`, so
    every cached symbol would come back with `call_kind='static'` and every
    aliased import unresolved. `PARSE_CACHE_FORMAT` is the only thing standing
    between such a cache and a silently wrong incremental build, which is why
    the constant has to move whenever an entry's shape does.
    """
    (tmp_path / "a.py").write_text(
        "TABLE = {'a': 1}\n\n\ndef f():\n    return TABLE\n", encoding="utf8"
    )
    out = tmp_path / "out"
    assert main(["build", str(tmp_path), "-o", str(out), "--formats", "jsonl"]) == 0
    assert load_parse_cache(out), "the cache this build just wrote must be usable"

    cache_path = make_paths(out, "parse.cache.json")[0]
    data = json.loads(cache_path.read_text(encoding="utf8"))
    for entry in data["files"].values():
        parsed = entry.get("parsed")
        if parsed:
            parsed.pop("import_details", None)
            for sym in parsed.get("symbols", []):
                sym.pop("call_details", None)
                sym.pop("base_details", None)
    # 2 is the format that shipped exactly this shape.
    data["cache_format"] = 2
    cache_path.write_text(json.dumps(data), encoding="utf8")
    assert load_parse_cache(out) == {}


def test_strict_parse_error_is_not_retried_serially(tmp_path: Path, monkeypatch):
    """A strict-policy ParseError out of the pool is not a broken pool.

    `parse_all`'s blanket `except Exception` caught it and re-parsed every file
    serially before raising the same error, doing the whole build's parse twice
    on the way to failing.
    """
    import concurrent.futures

    files = []
    for i in range(PARALLEL_MIN_FILES):
        p = tmp_path / f"f{i}.py"
        p.write_text("X = 1\n", encoding="utf8")
        files.append((f"f{i}.py", p))

    serial_reads: list[str] = []
    real_read = graph_mod._read_and_parse

    def counting_read(item):
        serial_reads.append(item[0])
        return real_read(item)

    monkeypatch.setattr(graph_mod, "_read_and_parse", counting_read)

    class StrictFailurePool:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, fn, *args):
            raise ParseError("f0.py: 3 syntax error(s) under --parse-policy strict")

        def shutdown(self, wait=True, cancel_futures=False):
            pass

    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", StrictFailurePool)

    with pytest.raises(ParseError):
        graph_mod.parse_all(files, 2)
    assert serial_reads == []


def test_swift_ruby_and_bash_import_details():
    """Verify parse_import_details extracts clean module and name for Swift, Ruby, and Bash (#343)."""
    (sw1,) = parse_import_details("import Foundation", "swift")
    assert sw1.module == "Foundation"
    assert sw1.name is None

    (sw2,) = parse_import_details("import class UIKit.UIView", "swift")
    assert sw2.module == "UIKit.UIView"
    assert sw2.name == "UIView"

    (sw3,) = parse_import_details("@testable import MyModule", "swift")
    assert sw3.module == "MyModule"
    assert sw3.name is None

    (rb1,) = parse_import_details('require "json"', "ruby")
    assert rb1.module == "json"
    assert rb1.name == "json"

    (rb2,) = parse_import_details('require_relative "utils/helper"', "ruby")
    assert rb2.module == "utils/helper"
    assert rb2.name == "helper"

    (rb3,) = parse_import_details('load "foo.rb"', "ruby")
    assert rb3.module == "foo.rb"
    assert rb3.name == "foo.rb"

    (sh1,) = parse_import_details("source ./lib.sh", "bash")
    assert sh1.module == "./lib.sh"
    assert sh1.name == "lib.sh"

    (sh2,) = parse_import_details(". ./other.sh", "bash")
    assert sh2.module == "./other.sh"
    assert sh2.name == "other.sh"


def test_ruby_and_bash_parse_source_imports():
    """Verify parse_source captures Ruby require calls and Bash source commands in imports (#343)."""
    rb_src = b'require "json"\nrequire_relative "utils"\ndef run\n  puts "hello"\nend\n'
    rb_pf = parse_source(rb_src, "ruby")
    assert 'require "json"' in rb_pf.imports
    assert 'require_relative "utils"' in rb_pf.imports
    assert {d.module for d in rb_pf.import_details} == {"json", "utils"}

    sh_src = b'source ./lib.sh\n. ./other.sh\necho "done"\n'
    sh_pf = parse_source(sh_src, "bash")
    assert "source ./lib.sh" in sh_pf.imports
    assert ". ./other.sh" in sh_pf.imports
    assert {d.module for d in sh_pf.import_details} == {"./lib.sh", "./other.sh"}


def test_resolve_import_multilanguage_heuristics():
    """Verify resolve_import resolves in-repo files for Rust, C#, PHP, Kotlin, Scala, Swift, Ruby, and Bash (#158)."""
    # 1. Rust
    rust_files = {
        "Cargo.toml",
        "src/main.rs",
        "src/config.rs",
        "src/models/user.rs",
        "src/models/mod.rs",
        "src/utils.rs",
    }
    rust_ctx = dict(graph_mod.path_index(rust_files), rust_crate="my_crate")
    # crate::
    assert (
        graph_mod.resolve_import("crate::config", "src/main.rs", "rust", rust_files, rust_ctx)
        == "src/config.rs"
    )
    assert (
        graph_mod.resolve_import(
            "crate::config::Settings", "src/main.rs", "rust", rust_files, rust_ctx
        )
        == "src/config.rs"
    )
    assert (
        graph_mod.resolve_import("crate::models::user", "src/main.rs", "rust", rust_files, rust_ctx)
        == "src/models/user.rs"
    )
    # my_crate:: (crate name from Cargo.toml)
    assert (
        graph_mod.resolve_import("my_crate::config", "src/main.rs", "rust", rust_files, rust_ctx)
        == "src/config.rs"
    )
    # super::
    assert (
        graph_mod.resolve_import(
            "super::super::config", "src/models/user.rs", "rust", rust_files, rust_ctx
        )
        == "src/config.rs"
    )
    # external
    assert (
        graph_mod.resolve_import("serde::Serialize", "src/main.rs", "rust", rust_files, rust_ctx)
        is None
    )

    # 2. C#
    cs_files = {
        "src/Services/UserService.cs",
        "src/Models/User.cs",
        "Program.cs",
    }
    cs_ctx = graph_mod.path_index(cs_files)
    assert (
        graph_mod.resolve_import("Services.UserService", "Program.cs", "csharp", cs_files, cs_ctx)
        == "src/Services/UserService.cs"
    )
    assert (
        graph_mod.resolve_import(
            "Services.UserService.Execute", "Program.cs", "csharp", cs_files, cs_ctx
        )
        == "src/Services/UserService.cs"
    )
    assert (
        graph_mod.resolve_import(
            "System.Collections.Generic", "Program.cs", "csharp", cs_files, cs_ctx
        )
        is None
    )

    # 3. PHP
    php_files = {
        "app/Models/User.php",
        "src/Services/AuthService.php",
        "index.php",
    }
    php_ctx = graph_mod.path_index(php_files)
    assert (
        graph_mod.resolve_import(r"App\Models\User", "index.php", "php", php_files, php_ctx)
        == "app/Models/User.php"
    )
    assert (
        graph_mod.resolve_import(r"Services\AuthService", "index.php", "php", php_files, php_ctx)
        == "src/Services/AuthService.php"
    )
    assert (
        graph_mod.resolve_import(
            r"Illuminate\Support\Collection", "index.php", "php", php_files, php_ctx
        )
        is None
    )

    # 4. Kotlin
    kt_files = {
        "src/main/kotlin/com/example/app/User.kt",
        "src/main/kotlin/com/example/app/service/AuthService.kt",
    }
    kt_ctx = graph_mod.path_index(kt_files)
    assert (
        graph_mod.resolve_import(
            "com.example.app.User",
            "src/main/kotlin/com/example/app/Main.kt",
            "kotlin",
            kt_files,
            kt_ctx,
        )
        == "src/main/kotlin/com/example/app/User.kt"
    )
    assert (
        graph_mod.resolve_import(
            "com.example.app.service.AuthService",
            "src/main/kotlin/com/example/app/Main.kt",
            "kotlin",
            kt_files,
            kt_ctx,
        )
        == "src/main/kotlin/com/example/app/service/AuthService.kt"
    )
    assert (
        graph_mod.resolve_import(
            "kotlinx.coroutines.launch",
            "src/main/kotlin/com/example/app/Main.kt",
            "kotlin",
            kt_files,
            kt_ctx,
        )
        is None
    )

    # 5. Scala
    scala_files = {
        "src/main/scala/com/example/app/Server.scala",
    }
    scala_ctx = graph_mod.path_index(scala_files)
    assert (
        graph_mod.resolve_import(
            "com.example.app.Server", "Main.scala", "scala", scala_files, scala_ctx
        )
        == "src/main/scala/com/example/app/Server.scala"
    )

    # 6. Swift
    swift_files = {
        "Sources/NetworkKit/NetworkClient.swift",
        "Sources/App/main.swift",
    }
    swift_ctx = graph_mod.path_index(swift_files)
    assert (
        graph_mod.resolve_import(
            "NetworkKit", "Sources/App/main.swift", "swift", swift_files, swift_ctx
        )
        == "Sources/NetworkKit/NetworkClient.swift"
    )
    assert (
        graph_mod.resolve_import(
            "Foundation", "Sources/App/main.swift", "swift", swift_files, swift_ctx
        )
        is None
    )

    # 7. Ruby
    rb_files = {
        "lib/app/client.rb",
        "lib/app/helper.rb",
        "main.rb",
    }
    rb_ctx = graph_mod.path_index(rb_files)
    assert (
        graph_mod.resolve_import("./lib/app/helper", "main.rb", "ruby", rb_files, rb_ctx)
        == "lib/app/helper.rb"
    )
    assert (
        graph_mod.resolve_import("app/client", "main.rb", "ruby", rb_files, rb_ctx)
        == "lib/app/client.rb"
    )
    assert graph_mod.resolve_import("json", "main.rb", "ruby", rb_files, rb_ctx) is None

    # 8. Bash
    sh_files = {
        "scripts/common.sh",
        "scripts/deploy.sh",
    }
    sh_ctx = graph_mod.path_index(sh_files)
    assert (
        graph_mod.resolve_import("./common.sh", "scripts/deploy.sh", "bash", sh_files, sh_ctx)
        == "scripts/common.sh"
    )
    assert (
        graph_mod.resolve_import("scripts/common.sh", "deploy.sh", "bash", sh_files, sh_ctx)
        == "scripts/common.sh"
    )
    assert graph_mod.resolve_import("ls", "scripts/deploy.sh", "bash", sh_files, sh_ctx) is None


def test_repo_context_cargo_toml(tmp_path: Path):
    """Verify repo_context parses crate name from Cargo.toml."""
    cargo = tmp_path / "Cargo.toml"
    cargo.write_text('[package]\nname = "my-awesome-crate"\nversion = "0.1.0"\n', encoding="utf8")
    ctx = graph_mod.repo_context(tmp_path)
    assert ctx.get("rust_crate") == "my_awesome_crate"


# ==============================================================================
# Untyped receivers: `d.get()` is not a call to the repository's own `get`
# ==============================================================================


@pytest.mark.parametrize(
    ("lang", "src", "caller", "expected"),
    [
        ("python", b"def f(d):\n    return d.get(1)\n", "f", "other"),
        ("python", b"def f():\n    return os.environ.get('X')\n", "f", "other"),
        ("python", b"class C:\n    def f(self):\n        return self.get()\n", "C.f", "self"),
        ("python", b"class C:\n    def f(self):\n        return self.m.get()\n", "C.f", "other"),
        ("python", b"class C:\n    def f(self):\n        return super().get()\n", "C.f", "self"),
        ("python", b"def f():\n    return get()\n", "f", "none"),
        ("javascript", b"function f(m) { return m.get(1); }\n", "f", "other"),
        ("javascript", b"class C { f() { return this.get(); } }\n", "C.f", "self"),
        ("java", b"class C { void f() { m.get(1); } }\n", "C.f", "other"),
        ("java", b"class C { void f() { this.get(); } }\n", "C.f", "self"),
    ],
)
def test_call_details_record_the_receiver(lang, src, caller, expected):
    pf = parse_source(src, lang)
    sym = next(s for s in pf.symbols if s.qualname == caller)
    receivers = {d["name"]: d["receiver"] for d in sym.call_details}
    assert receivers["get"] == expected


def _calls_to(g, dst_suffix):
    return [e for e in g.edges if e["type"] == "CALLS" and e["dst"].endswith(dst_suffix)]


def test_builtin_method_on_untyped_receiver_is_not_bound_confidently(tmp_path: Path):
    """Flask regression: `os.environ.get(...)` in a sibling module was bound to
    `_AppCtxGlobals.get` at confidence 1.0, ranking it the 2nd most-called symbol."""
    (tmp_path / "ctx.py").write_text(
        "class Globals:\n    def get(self, name):\n        return self.__dict__.get(name)\n",
        encoding="utf8",
    )
    (tmp_path / "helpers.py").write_text(
        "import os\n\ndef flag():\n    return os.environ.get('DEBUG')\n"
        "\ndef guess(settings):\n    return settings.get('DEBUG')\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    # `os` is the standard library's, so that call provably leaves the repository.
    assert not [e for e in _calls_to(g, "Globals.get") if e["src"].endswith("::flag")]
    edges = [e for e in _calls_to(g, "Globals.get") if e["src"].endswith("::guess")]
    assert edges, "the in-repo candidate is kept, not dropped"
    for e in edges:
        assert e["confidence"] <= graph_mod.UNTYPED_RECEIVER_CONFIDENCE
        assert e["ambiguous"] is True
        assert e["untyped_receiver"] is True
    assert g.stats["calls_untyped_receiver"] == len(edges)


def test_self_and_bare_calls_keep_full_confidence(tmp_path: Path):
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def get(self, k):\n"
        "        return k\n"
        "    def load(self, k):\n"
        "        return self.get(k)\n"
        "\n"
        "def get(k):\n"
        "    return k\n"
        "\n"
        "def run():\n"
        "    return get(1)\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    by_src = {e["src"]: e for e in g.edges if e["type"] == "CALLS"}
    assert by_src["sym:store.py::Store.load"]["confidence"] == 1.0
    assert by_src["sym:store.py::Store.load"]["dst"] == "sym:store.py::Store.get"
    # A bare call in Python cannot be `Store.get`, so it is the function, surely;
    # and it is never priced as an untyped-receiver guess.
    assert by_src["sym:store.py::run"]["confidence"] == 1.0
    assert by_src["sym:store.py::run"]["dst"] == "sym:store.py::get"
    assert "untyped_receiver" not in by_src["sym:store.py::run"]


def test_domain_method_on_untyped_receiver_is_a_guess(tmp_path: Path):
    """`svc.create_order()` on an untyped `svc` is matched by name alone: kept,
    but a guess, whether or not a builtin type has that method."""
    (tmp_path / "svc.py").write_text(
        "class OrderService:\n    def create_order(self):\n        return 1\n",
        encoding="utf8",
    )
    (tmp_path / "api.py").write_text(
        "from svc import OrderService\n\ndef handler(svc):\n    return svc.create_order()\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    (edge,) = _calls_to(g, "OrderService.create_order")
    assert edge["confidence"] == 0.5
    assert edge["ambiguous"] is True


def test_repo_map_ignores_low_confidence_callers(tmp_path: Path):
    (tmp_path / "ctx.py").write_text(
        "class Globals:\n    def get(self, name):\n        return name\n",
        encoding="utf8",
    )
    (tmp_path / "use.py").write_text(
        "".join(f"def f{i}(d):\n    return d.get({i})\n\n" for i in range(5)),
        encoding="utf8",
    )
    out = tmp_path / "out"
    assert main(["build", str(tmp_path), "-o", str(out)]) == 0
    overview = (out / "agent" / "overview.md").read_text(encoding="utf8")
    assert "Globals.get" not in overview


# ==============================================================================
# Audit round: qualified receivers, decorators, Kotlin/Swift/C#, gates, super()
# ==============================================================================


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8")
    return root


def _call_edges(g, src: str) -> dict[str, dict]:
    return {e["dst"]: e for e in g.edges if e["type"] == "CALLS" and e["src"] == src}


@pytest.mark.parametrize(
    ("files", "caller", "callee"),
    [
        # module-qualified: `store` is an imported module, not a dict
        (
            {
                "store.py": "TABLE = {'a': 1}\ndef get(k):\n    return TABLE[k]\n",
                "app.py": "import store\n\ndef handler():\n    return store.get('a')\n",
            },
            "sym:app.py::handler",
            "sym:store.py::get",
        ),
        # type-qualified (static method on an imported class)
        (
            {
                "util.py": "class Util:\n    @staticmethod\n    def remove(x):\n        return x\n",
                "app.py": "from util import Util\n\ndef run():\n    return Util.remove(1)\n",
            },
            "sym:app.py::run",
            "sym:util.py::Util.remove",
        ),
        # Java static call
        (
            {
                "Util.java": "class Util { static int remove(int x){return x;} }\n",
                "App.java": "class App { int run(){ return Util.remove(1); } }\n",
            },
            "sym:App.java::App.run",
            "sym:Util.java::Util.remove",
        ),
        # `::` static scope
        (
            {
                "lib.rs": "struct Config;\nimpl Config { fn get(k: &str) -> i32 { 0 } }\n"
                'fn run() -> i32 { Config::get("x") }\n'
            },
            "sym:lib.rs::run",
            "sym:lib.rs::Config.get",
        ),
        # Go method receiver is the calling object
        (
            {
                "c.go": "package c\ntype Cache struct{}\n"
                "func (c *Cache) find(k string) int { return 0 }\n"
                "func (c *Cache) Lookup(k string) int { return c.find(k) }\n"
            },
            "sym:c.go::Cache.Lookup",
            "sym:c.go::Cache.find",
        ),
    ],
)
def test_qualified_receiver_is_not_demoted(tmp_path: Path, files, caller, callee):
    g = build(_write(tmp_path, files))
    edge = _call_edges(g, caller)[callee]
    assert edge["confidence"] == 1.0
    assert "untyped_receiver" not in edge
    assert "ambiguous" not in edge


def test_from_imported_value_receiver_is_still_demoted(tmp_path: Path):
    """Flask's `_cv_request.get(None)`: the head is from-imported, but it is a
    value, not the module `ctx` the only `get` lives in."""
    g = build(
        _write(
            tmp_path,
            {
                "ctx.py": "class Globals:\n    def get(self, k):\n        return k\n\ncurrent = {}\n",
                "use.py": "from ctx import current\n\ndef read():\n    return current.get('x')\n",
            },
        )
    )
    edge = _call_edges(g, "sym:use.py::read")["sym:ctx.py::Globals.get"]
    assert edge["confidence"] == graph_mod.UNTYPED_RECEIVER_CONFIDENCE
    assert edge["untyped_receiver"] is True
    assert edge["ambiguous"] is True
    assert edge["candidate_count"] == 1


def test_go_receiver_classified_as_self():
    pf = parse_source(
        b"package c\nfunc (c *Cache) Lookup(k string) int { return c.find(k) + m.find(k) }\n",
        "go",
    )
    (sym,) = [s for s in pf.symbols if s.qualname == "Cache.Lookup"]
    assert [(d["receiver"], d.get("receiver_head")) for d in sym.call_details] == [
        ("self", "c"),
        ("other", "m"),
    ]


def test_receiver_head_and_static_scope_recorded():
    pf = parse_source(b"fn run() { Config::get(1); v.push(2); get(3); }\n", "rust")
    (sym,) = pf.symbols
    got = [
        (d["name"], d["receiver"], d.get("receiver_head"), d.get("receiver_static"))
        for d in sym.call_details
    ]
    assert got == [
        ("get", "other", "Config", True),
        ("push", "other", "v", None),
        ("get", "none", None, None),
    ]


def test_decorator_does_not_rescue_untyped_call(tmp_path: Path):
    """`@router.get(...)` is a call on `router`: it used to count as a typed
    call of `get` and kept `d.get()` bound at 1.0."""
    g = build(
        _write(
            tmp_path,
            {
                "store.py": "class Store:\n    def get(self, k):\n        return k\n",
                "api.py": "from fastapi import APIRouter\nrouter = APIRouter()\n\n"
                "@router.get('/items')\ndef list_items(d):\n    return d.get('x')\n",
            },
        )
    )
    edge = _call_edges(g, "sym:api.py::list_items")["sym:store.py::Store.get"]
    assert edge["confidence"] == graph_mod.UNTYPED_RECEIVER_CONFIDENCE
    assert edge["untyped_receiver"] is True
    pf = parse_source(b"@router.get('/x')\ndef h():\n    pass\n", "python")
    (dec,) = pf.symbols[0].call_details
    assert (dec["kind"], dec["receiver"], dec["receiver_head"]) == ("decorator", "other", "router")


@pytest.mark.parametrize(
    ("lang", "src", "caller", "self_head", "tail", "head"),
    [
        ("kotlin", b"class A { fun f(){ this.get(); super.get(); obj?.get(); get(); list.add(1) } }\n", "A.f", "this", "add", "list"),
        ("swift", b"class A { func f(){ self.get(); super.get(); obj?.get(); get(); arr.append(1) } }\n", "A.f", "self", "append", "arr"),
    ],
)  # fmt: skip
def test_kotlin_swift_receivers(lang, src, caller, self_head, tail, head):
    pf = parse_source(src, lang)
    sym = next(s for s in pf.symbols if s.qualname == caller)
    got = [(d["name"], d["receiver"], d.get("receiver_head")) for d in sym.call_details]
    assert got == [
        ("get", "self", self_head),
        ("get", "self", "super"),
        ("get", "other", "obj"),
        ("get", "none", None),
        (tail, "other", head),
    ]


@pytest.mark.parametrize(
    ("files", "caller", "callee"),
    [
        (
            {
                "A.cs": "class Bag { public void Add(int x){} }\n"
                # `var`: the receiver's type is unknown, so the guess is kept and demoted
                "class A { void F(){ var l = Make(); l.Add(1); } }\n"
            },
            "sym:A.cs::A.F",
            "sym:A.cs::Bag.Add",
        ),
        (
            {
                "A.swift": "class Bag { func append(_ x: Int) {} }\n"
                "class A { func f() { var arr = [1]; arr.append(1) } }\n"
            },
            "sym:A.swift::A.f",
            "sym:A.swift::Bag.append",
        ),
    ],
)
def test_csharp_and_swift_builtins_on_untyped_receiver_are_demoted(
    tmp_path: Path, files, caller, callee
):
    g = build(_write(tmp_path, files))
    edge = _call_edges(g, caller)[callee]
    assert edge["confidence"] == graph_mod.UNTYPED_RECEIVER_CONFIDENCE
    assert edge["untyped_receiver"] is True


def test_low_confidence_calls_do_not_count_for_hotspots_or_entrypoints(tmp_path: Path):
    from repo2graph.graphdiff import _indegree

    g = build(
        _write(
            tmp_path,
            {
                "views.py": "class View:\n    def get(self, request):\n        return 1\n",
                "util.py": "".join(f"def f{i}(d):\n    return d.get({i})\n\n" for i in range(4)),
            },
        )
    )
    assert set(_call_edges(g, "sym:util.py::f0")) == {"sym:views.py::View.get"}  # guess kept
    assert "sym:views.py::View.get" not in _indegree(g.edges)
    assert g.nodes["sym:views.py::View.get"].get("entrypoint") is True


def test_untyped_receiver_count_in_stats_text_and_manifest(tmp_path: Path):
    from repo2graph.cli_query import format_stats_summary

    assert "Untyped Receiver:      7" in format_stats_summary({"calls_untyped_receiver": 7})
    _write(
        tmp_path / "repo",
        {
            "ctx.py": "class Globals:\n    def get(self, k):\n        return k\n",
            "use.py": "def f(d):\n    return d.get(1)\n",
        },
    )
    out = tmp_path / "out"
    assert main(["build", str(tmp_path / "repo"), "-o", str(out)]) == 0
    manifest = json.loads((out / "agent" / "manifest.json").read_text(encoding="utf8"))
    assert manifest["quality_metrics"]["calls_untyped_receiver"] == 1


def test_super_call_binds_base_method_never_itself(tmp_path: Path):
    g = build(
        _write(
            tmp_path,
            {
                "base.py": "class Base:\n    def __init__(self):\n        self.x = 1\n",
                "child.py": "from base import Base\n\n"
                "class Child(Base):\n    def __init__(self):\n        super().__init__()\n",
                "other.py": "class Other:\n    def get(self, k):\n        return k\n",
                "store.py": "class Store(dict):\n"
                "    def get(self, k, default=None):\n"
                "        return super().get(k, default)\n",
            },
        )
    )
    child = _call_edges(g, "sym:child.py::Child.__init__")
    assert set(child) == {"sym:base.py::Base.__init__"}
    assert child["sym:base.py::Base.__init__"]["resolution_kind"] == "base_class"
    assert child["sym:base.py::Base.__init__"]["confidence"] == 1.0
    # `dict.get` is not in the repo: no self-loop, no bind to Other.get.
    assert _call_edges(g, "sym:store.py::Store.get") == {}
    ext = [
        e["dst"]
        for e in g.edges
        if e["type"] == "CALLS_EXTERNAL" and e["src"] == "sym:store.py::Store.get"
    ]
    assert "external:get" in ext
    assert not [e for e in g.edges if e["type"] == "CALLS" and e["src"] == e["dst"]]


# ---------------------------------------------------------------------------
# Audit round 2: tier 0 needs a bare/self call; base/parent are per-language
# ---------------------------------------------------------------------------


def _calls_from(g, src: str) -> set[tuple[str, str]]:
    return {
        (e["dst"], e.get("resolution_kind", ""))
        for e in g.edges
        if e["type"] in ("CALLS", "CALLS_EXTERNAL") and e["src"] == src
    }


def test_a_call_with_an_explicit_receiver_is_never_self_recursion(tmp_path: Path):
    """The Flask shapes: `current_app.url_for()` in `url_for`, `cli.main()` in
    `main`, `dict.__repr__(self)` in `Config.__repr__`, `Base.__init__(self)`."""
    (tmp_path / "h.py").write_text(
        "def url_for(endpoint):\n"
        "    return current_app.url_for(endpoint)\n"
        "\n"
        "\n"
        "def main():\n"
        "    cli.main()\n"
        "\n"
        "\n"
        "class Config(dict):\n"
        "    def __repr__(self):\n"
        "        return dict.__repr__(self)\n"
        "\n"
        "\n"
        "class Base:\n"
        "    def __init__(self):\n"
        "        self.x = 1\n"
        "\n"
        "\n"
        "class Env(Base):\n"
        "    def __init__(self):\n"
        "        Base.__init__(self)\n"
        "\n"
        "\n"
        "def fact(n):\n"
        "    return fact(n - 1)\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    self_loops = {e["src"] for e in g.edges if e["type"] == "CALLS" and e["src"] == e["dst"]}
    assert self_loops == {"sym:h.py::fact"}
    assert _calls_from(g, "sym:h.py::Env.__init__") == {("sym:h.py::Base.__init__", "base_class")}
    assert _calls_from(g, "sym:h.py::Config.__repr__") == {
        ("external:__repr__", "unresolved_external")
    }


def test_implicit_this_bare_call_recurses_in_java_but_not_python(tmp_path: Path):
    (tmp_path / "A.java").write_text(
        "class A {\n  int f(int n) { return f(n - 1); }\n}\n", encoding="utf8"
    )
    (tmp_path / "m.py").write_text(
        "def g():\n    return 1\n\n\nclass K:\n    def g(self):\n        return g()\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    assert _calls_from(g, "sym:A.java::A.f") == {("sym:A.java::A.f", "self_recursive")}
    # a bare `g()` inside a Python method is the module function, never the method
    assert _calls_from(g, "sym:m.py::K.g") == {("sym:m.py::g", "same_file")}


def test_a_local_named_parent_or_base_is_not_a_super_call(tmp_path: Path):
    """Reviewer repro p1/tree.py: `parent.add(self)` in Python resolves in-repo."""
    (tmp_path / "tree.py").write_text(
        "class Node:\n"
        "    def add(self, child):\n"
        "        self.children.append(child)\n"
        "\n"
        "    def attach(self, parent, base):\n"
        "        parent.add(self)\n"
        "        base.add(self)\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    assert _calls_from(g, "sym:tree.py::Node.attach") == {("sym:tree.py::Node.add", "same_class")}


@pytest.mark.parametrize(
    ("lang", "head", "static", "want"),
    [
        ("python", "parent", False, "other"),
        ("python", "base", False, "other"),
        ("javascript", "parent", False, "other"),
        ("go", "parent", False, "other"),
        ("csharp", "base", False, "self"),
        ("csharp", "parent", False, "other"),
        ("php", "parent", True, "self"),
        ("php", "parent", False, "other"),
        ("python", "super()", False, "self"),
        ("java", "super", False, "self"),
    ],
)
def test_super_like_receivers_are_language_specific(lang, head, static, want):
    from repo2graph.parse import _classify_receiver

    assert _classify_receiver(head, frozenset(), lang, static) == want


def test_php_parent_static_call_is_recorded_as_a_super_call():
    from repo2graph.parse import parse_source

    pf = parse_source(b"<?php\nclass A extends B { function f() { parent::f(); } }\n", "php")
    (m,) = [s for s in pf.symbols if s.qualname == "A.f"]
    assert [(d["name"], d["receiver"], d.get("receiver_head")) for d in m.call_details] == [
        ("f", "self", "parent")
    ]


def test_overload_fan_out_still_counts_as_called(tmp_path: Path):
    """Reviewer repro p6/L.java: three overloads split 1/3 each, but they are
    the caller's own class -- none is an entrypoint or absent from hotspots.
    A repo-wide guess (`d.get()` on an untyped receiver) still does not count."""
    from repo2graph.graphdiff import _indegree

    g = build(
        _write(
            tmp_path,
            {
                "L.java": "public class L {\n"
                "    private void log(String a) { }\n"
                "    private void log(String a, Object b) { }\n"
                "    private void log(String a, Object b, Object c) { }\n"
                '    public void run() { log("x"); }\n'
                "}\n",
                "views.py": "def get(request):\n    return 1\n",
                "util.py": "def f(d):\n    return d.get(1)\n",
            },
        )
    )
    logs = {"sym:L.java::L.log", "sym:L.java::L.log@L3", "sym:L.java::L.log@L4"}
    assert set(_call_edges(g, "sym:L.java::L.run")) == logs
    deg = _indegree(g.edges)
    for nid in logs:
        assert not g.nodes[nid].get("entrypoint"), nid
        assert deg.get(nid) == 1, nid
    assert g.nodes["sym:L.java::L.run"].get("entrypoint") is True
    assert "sym:views.py::get" not in deg
    assert g.nodes["sym:views.py::get"].get("entrypoint") is True


def test_repo_map_labels_overloads_by_node_key(tmp_path: Path):
    """Reviewer repro p5/O.java: `O.f` twice in Most called -- use `O.f@L3`."""
    from repo2graph.export import write_overview

    g = build(
        _write(
            tmp_path,
            {
                "O.java": "class O {\n"
                "    int f(int x) { return x; }\n"
                "    int f(String s) { return g(s.length()); }\n"
                "    int g(int y) { return f(y); }\n"
                "}\n",
            },
        )
    )
    out = tmp_path / "overview.md"
    write_overview(g, out)
    lines = out.read_text(encoding="utf8").split("\n")
    called = lines[lines.index("## Most called symbols") + 1 :]
    assert "- O.java::O.f (method, in=1)" in called
    assert "- O.java::O.f@L3 (method, in=1)" in called
    assert len(called) == len(set(called))


# ==============================================================================
# Bare calls to builtin *free* functions
# ==============================================================================


def test_bare_builtin_call_is_not_bound_confidently_across_files(tmp_path: Path):
    """Django regression: `super()` bound to a method named `super` in another file.

    `template/loader_tags.py::BlockNode.super` -- the helper behind
    `{{ block.super }}` -- collected 1,805 incoming `CALLS` edges at confidence
    1.0, sourced from `db/models/fields/`, `forms/fields.py` and
    `db/models/expressions.py`, none of which touch block inheritance. It ranked
    second in the repo map's most-called list. The untyped-receiver rule could
    not reach it: that gate requires `receiver == "other"` and a bare `super()`
    has no receiver at all.
    """
    (tmp_path / "loader_tags.py").write_text(
        "class BlockNode:\n    def super(self):\n        return 'rendered'\n",
        encoding="utf8",
    )
    (tmp_path / "fields.py").write_text(
        "class CharField:\n    def __init__(self):\n        super().__init__()\n",
        encoding="utf8",
    )
    # A method is never what a bare Python call names; a function might be.
    assert not _calls_to(build(tmp_path), "BlockNode.super")
    (tmp_path / "helpers.py").write_text("def super():\n    return 1\n", encoding="utf8")
    g = build(tmp_path)
    assert not _calls_to(g, "BlockNode.super")
    edges = _calls_to(g, "helpers.py::super")
    assert edges, "the in-repo candidate is kept, not dropped"
    for e in edges:
        assert e["confidence"] <= graph_mod.UNTYPED_RECEIVER_CONFIDENCE, e
        assert e["ambiguous"] is True
        assert e["shadowed_builtin"] is True
        # It is a bare call, so the receiver-based flag must *not* be set.
        assert "untyped_receiver" not in e
    assert g.stats["calls_shadowed_builtin"] == len(edges)


def test_a_shadowed_builtin_is_kept_out_of_the_repo_map(tmp_path: Path):
    """The ranking is the surface the Django defect was visible on."""
    from repo2graph.edgemeta import counts_as_call

    (tmp_path / "loader_tags.py").write_text("def super():\n    return 1\n", encoding="utf8")
    (tmp_path / "fields.py").write_text(
        "class F:\n    def __init__(self):\n        super().__init__()\n", encoding="utf8"
    )
    g = build(tmp_path)
    edges = _calls_to(g, "loader_tags.py::super")
    assert edges
    assert not any(counts_as_call(e) for e in edges)


def test_a_definition_this_file_owns_still_wins_a_bare_builtin_name(tmp_path: Path):
    """Shadowing is only a guess *across* files.

    A `filter()` defined in the calling file, or imported into it by name, is
    what a bare `filter()` there means -- `SCOPED_CALL_KINDS` is exactly that
    set, which is why the gate reads it rather than the name alone.
    """
    (tmp_path / "same_file.py").write_text(
        "def filter(xs):\n    return xs\n\ndef run():\n    return filter([1])\n",
        encoding="utf8",
    )
    (tmp_path / "util.py").write_text("def sorted(xs):\n    return xs\n", encoding="utf8")
    (tmp_path / "importer.py").write_text(
        "from util import sorted\n\ndef go():\n    return sorted([2])\n", encoding="utf8"
    )
    g = build(tmp_path)
    for dst in ("same_file.py::filter", "util.py::sorted"):
        edges = _calls_to(g, dst)
        assert edges, dst
        for e in edges:
            assert "shadowed_builtin" not in e, (dst, e)
            assert e["confidence"] == 1.0, (dst, e)


def test_a_non_builtin_name_is_unaffected_across_files(tmp_path: Path):
    """Only names the language defines are demoted; domain names are not."""
    (tmp_path / "svc.py").write_text("def create_order():\n    return 1\n", encoding="utf8")
    (tmp_path / "caller.py").write_text("def go():\n    return create_order()\n", encoding="utf8")
    g = build(tmp_path)
    edges = _calls_to(g, "svc.py::create_order")
    assert edges
    for e in edges:
        assert "shadowed_builtin" not in e
        assert e["confidence"] == 1.0


def test_a_builtin_name_called_as_a_method_keeps_the_receiver_rule(tmp_path: Path):
    """`x.copy()` is a method call: the receiver rule owns it, not this one."""
    (tmp_path / "box.py").write_text(
        "class Box:\n    def copy(self):\n        return self\n", encoding="utf8"
    )
    (tmp_path / "use.py").write_text("def go(d):\n    return d.copy()\n", encoding="utf8")
    g = build(tmp_path)
    edges = _calls_to(g, "Box.copy")
    assert edges
    for e in edges:
        assert e["untyped_receiver"] is True
        assert "shadowed_builtin" not in e
