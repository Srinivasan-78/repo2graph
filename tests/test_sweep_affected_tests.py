"""`find_affected_tests` must never return a short list as complete.

CI runs only `affected_tests` when `truncated` is false, so each case here
either selects the test that covers the change or reports `truncated`.
"""

from __future__ import annotations

import shutil

from repo2graph.cli import main
from repo2graph.graphdiff import find_affected_tests
from repo2graph.query import Index


def _write(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8")


def _build(tmp_path, name, files, *extra):
    src = tmp_path / f"{name}-src"
    _write(src, files)
    # Same root name for every build, so node ids line up across builds.
    work = tmp_path / name / "repo"
    shutil.copytree(src, work)
    out = tmp_path / f"{name}-idx"
    main(["build", str(work), "-o", str(out), "--formats", "jsonl", *extra])
    return out


CALC = {
    "pkg/__init__.py": "",
    "pkg/calc.py": "def bump(x):\n    return x + 1\n",
    "tests/test_calc.py": (
        "from pkg.calc import bump\n\n\ndef test_bump():\n    assert bump(1) == 2\n"
    ),
}


def test_no_diff_source_is_not_a_complete_empty_selection(tmp_path):
    idx = _build(tmp_path, "v1", CALC)
    res = find_affected_tests(Index(idx))
    assert res["affected_tests"] == []
    assert res["truncated"] is True
    assert "no diff source" in res["incomplete_reason"]


def test_cli_affected_tests_without_a_diff_source_warns(tmp_path, capsys):
    idx = _build(tmp_path, "v1", CALC)
    capsys.readouterr()
    main(["diff", "--affected-tests", "--out", str(idx)])
    assert "incomplete" in capsys.readouterr().err


def test_index_pair_body_only_edit_selects_the_test(tmp_path):
    old = _build(tmp_path, "v1", CALC)
    new = _build(tmp_path, "v2", {**CALC, "pkg/calc.py": "def bump(x):\n    return x + 2\n"})
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert res["affected_tests"] == ["tests/test_calc.py"]
    assert res["truncated"] is False


def test_index_pair_unchanged_selects_nothing_and_is_complete(tmp_path):
    old = _build(tmp_path, "v1", CALC)
    new = _build(tmp_path, "v2", CALC)
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert res["affected_tests"] == []
    assert res["truncated"] is False


def test_index_pair_without_file_hashes_is_incomplete(tmp_path):
    from repo2graph.export import path as artifact_path

    old = _build(tmp_path, "v1", CALC)
    new = _build(tmp_path, "v2", {**CALC, "pkg/calc.py": "def bump(x):\n    return x + 2\n"})
    artifact_path(old, "index.state.json").unlink()
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert res["truncated"] is True
    assert "index.state.json" in res["incomplete_reason"]


def test_index_pair_symbol_moved_between_kept_files_touches_both(tmp_path):
    from repo2graph.graphdiff import _spans_to_check

    files = {
        **CALC,
        "pkg/other.py": "def keep():\n    return 0\n",
    }
    moved = {
        **files,
        "pkg/calc.py": "def stay():\n    return 1\n",
        "pkg/other.py": "def keep():\n    return 0\n\n\ndef bump(x):\n    return x + 1\n",
    }
    old = _build(tmp_path, "v1", files)
    new = _build(tmp_path, "v2", moved)
    spans = _spans_to_check(Index(new), None, None, None, None, old)
    assert {"pkg/calc.py", "pkg/other.py"} <= set(spans)


def test_build_limits_recorded_in_the_index_mark_the_selection_incomplete(tmp_path):
    idx = _build(tmp_path, "v1", CALC, "--max-files", "1")
    assert Index(idx).manifest.get("limits_hit")
    res = find_affected_tests(Index(idx), modified_files=["pkg/calc.py"])
    assert res["truncated"] is True
    assert "files_dropped_over_max_files" in res["incomplete_reason"]


def test_parse_skips_recorded_in_stats_mark_the_selection_incomplete(tmp_path):
    import json

    from repo2graph.export import path as artifact_path

    idx = _build(tmp_path, "v1", CALC)
    stats_p = artifact_path(idx, "stats.json")
    stats = json.loads(stats_p.read_text(encoding="utf8"))
    stats["skipped_parse_timeout"] = 1
    stats_p.write_text(json.dumps(stats), encoding="utf8")
    res = find_affected_tests(Index(idx), modified_files=["pkg/calc.py"])
    assert res["truncated"] is True
    assert "skipped_parse_timeout" in res["incomplete_reason"]


CAPPED = {
    "pkg/__init__.py": "",
    "pkg/impls.py": "".join(
        f"class C{i}:\n    def process(self):\n        return {i}\n\n\n" for i in range(8)
    ),
    "pkg/run.py": "def go(o):\n    return o.process()\n",
    "pkg/make.py": "from pkg.impls import C6\n\n\ndef make():\n    return C6()\n",
    # Imports neither impls.py nor C6: only the capped call links it to the edit.
    "tests/test_run.py": (
        "from pkg.run import go\nfrom pkg.make import make\n\n\n"
        "def test_go():\n    assert go(make()) == 6\n"
    ),
}


def test_edit_to_a_candidate_dropped_by_max_call_candidates_selects_the_caller(tmp_path):
    idx = _build(tmp_path, "v1", CAPPED)
    index = Index(idx)
    capped = [e for e in index.edges if e.get("capped_candidates")]
    assert capped, "fixture must produce a capped call"
    kept = {e["dst"] for e in capped}
    dropped = [
        n
        for n in index.nodes.values()
        if n.get("type") == "symbol" and n.get("name") == "process" and n["id"] not in kept
    ]
    assert dropped, "fixture must drop at least one candidate"
    line = dropped[0]["start_line"]
    res = find_affected_tests(index, modified_spans={"pkg/impls.py": [(line, line)]})
    assert "tests/test_run.py" in res["affected_tests"]


def test_changed_file_outside_the_index_marks_the_selection_incomplete(tmp_path):
    idx = _build(tmp_path, "v1", CALC)
    res = find_affected_tests(Index(idx), modified_files=["pkg/data.unindexedext", "pkg/calc.py"])
    assert res["truncated"] is True
    assert "pkg/data.unindexedext" in res["incomplete_reason"]


def test_changed_indexed_file_with_no_tests_stays_complete(tmp_path):
    files = {**CALC, "pkg/lonely.py": "def alone():\n    return 0\n"}
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_files=["pkg/lonely.py"])
    assert res["affected_tests"] == []
    assert res["truncated"] is False


# Each C{i}.process calls its own helper{i}: an edit to the helper of a dropped
# candidate is one hop below the capped call, not on it.
CAPPED_DEEP = {
    **{k: v for k, v in CAPPED.items() if k != "pkg/impls.py"},
    **{f"pkg/h{i}.py": f"def helper{i}():\n    return {i}\n" for i in range(8)},
    "pkg/impls.py": "".join(f"from pkg.h{i} import helper{i}\n" for i in range(8))
    + "\n\n"
    + "".join(
        f"class C{i}:\n    def process(self):\n        return helper{i}()\n\n\n" for i in range(8)
    ),
}


def test_edit_below_a_candidate_dropped_by_max_call_candidates_selects_the_caller(tmp_path):
    index = Index(_build(tmp_path, "v1", CAPPED_DEEP))
    kept = {e["dst"] for e in index.edges if e.get("capped_candidates")}
    assert kept, "fixture must produce a capped call"
    dropped = [
        n["qualname"].split(".")[0]
        for n in index.nodes.values()
        if n.get("type") == "symbol" and n.get("name") == "process" and n["id"] not in kept
    ]
    assert dropped, "fixture must drop at least one candidate"
    i = dropped[0].removeprefix("C")
    res = find_affected_tests(index, modified_files=[f"pkg/h{i}.py"])
    assert "tests/test_run.py" in res["affected_tests"]


def test_capped_calls_are_crossed_once_not_once_per_same_named_node(tmp_path):
    """Every node is expanded once, so no edge can be counted as pruned twice."""
    import re

    index = Index(_build(tmp_path, "v1", CAPPED))
    calls = sum(1 for e in index.edges if e.get("type") == "CALLS")
    res = find_affected_tests(index, modified_files=["pkg/impls.py"], min_confidence=0.5)
    found = re.search(r"(\d+) ambiguous CALLS edge\(s\) were pruned", res["incomplete_reason"])
    assert found, res["incomplete_reason"]
    # The five capped `process` edges, each 1/8 confident, weighed once each.
    assert int(found.group(1)) == 5 <= calls


def test_a_filename_cannot_forge_markdown_in_the_step_summary(tmp_path):
    """Unindexed filenames reach `incomplete_reason`, which the summary renders."""
    from repo2graph.graphdiff import render_pr_summary_markdown, render_pr_summary_text

    idx = _build(tmp_path, "v1", CALC)
    forged = "pkg/data\n\n## forged heading\n<img src=x>.unindexedext"
    res = find_affected_tests(Index(idx), modified_files=[forged])
    assert res["truncated"] is True
    assert forged in res["incomplete_reason"]  # the JSON keeps the data as it is
    md = render_pr_summary_markdown(res)
    assert not any(line.startswith("## forged") for line in md.splitlines())
    import re

    assert "\\<img" in md and not re.search(r"(?<!\\)<img", md)  # escaped, never raw HTML
    text = render_pr_summary_text(res)
    assert "\n## forged" not in text and "\\u000a" in text.lower()


def test_a_filename_cannot_forge_log_lines_or_links(tmp_path, capsys, monkeypatch):
    """The CI path (`--format text`) warns on stderr; the summary must not autolink."""
    import repo2graph.graphdiff as gd

    idx = _build(tmp_path, "v1", CALC)
    forged = "x\n::error::forged www.evil.example"
    res = find_affected_tests(Index(idx), modified_files=[forged])
    md = gd.render_pr_summary_markdown(res)
    assert "www.evil.example" not in md and "www\\.evil\\.example" in md

    monkeypatch.setattr(gd, "find_affected_tests", lambda *a, **k: res)
    capsys.readouterr()
    main(["diff", "--affected-tests", "--out", str(idx), "--format", "text"])
    err = capsys.readouterr().err
    assert "incomplete" in err and "forged" in err
    assert "\n::error::" not in err
