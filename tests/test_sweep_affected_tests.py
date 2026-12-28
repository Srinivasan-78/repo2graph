"""`find_affected_tests` must never return a short list as complete.

CI runs only `affected_tests` when `truncated` is false, so each case here
either selects the test that covers the change or reports `truncated`.
"""

from __future__ import annotations

import shutil

import pytest

from repo2graph import imports, runner_config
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


def test_a_helper_under_tests_is_walked_through_but_not_selected(tmp_path):
    """`tests/helpers.py` is not collected by pytest; the test that calls it is."""
    files = {
        **CALC,
        "tests/helpers.py": "from pkg.calc import bump\n\n\ndef twice(x):\n    return bump(bump(x))\n",
        "tests/test_twice.py": (
            "from tests.helpers import twice\n\n\ndef test_twice():\n    assert twice(1) == 3\n"
        ),
    }
    old = _build(tmp_path, "v1", files)
    new = _build(tmp_path, "v2", {**files, "pkg/calc.py": "def bump(x):\n    return x + 2\n"})
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert "tests/helpers.py" not in res["affected_tests"]
    assert "tests/test_twice.py" in res["affected_tests"]


def test_a_comment_or_blank_line_hunk_marks_no_symbol_modified():
    """httpx: a trailing `# comment` in `_auth.py` reported all 25 symbols modified."""
    from repo2graph.graphdiff import parse_git_diff_ranges

    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -10,0 +11,2 @@\n+\n+# trailing\n"
        "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -3 +3 @@\n-x = 1\n+x = 2\n"
        "@@ -9,0 +10 @@\n+# note\n"
        "diff --git a/c.c b/c.c\n--- a/c.c\n+++ b/c.c\n@@ -1 +1 @@\n-#include <a.h>\n"
        "+#include <b.h>\n"
    )
    assert dict(parse_git_diff_ranges(diff)) == {"b.py": [(3, 3)], "c.c": [(1, 1)]}


def test_jest_php_and_cargo_test_files_are_selected(tmp_path):
    """`__tests__/pricing.js`, `tests/WalletTest.php` and `tests/integration.rs` were
    walked through as helpers: `affected_tests` came back empty and not truncated."""
    files = {
        "src/pricing.js": "export function applyDiscountRate(x) {\n  return x * 0.9;\n}\n",
        "src/__tests__/pricing.js": (
            "import { applyDiscountRate } from '../pricing';\n"
            "test('d', () => {\n  expect(applyDiscountRate(10)).toBe(9);\n});\n"
        ),
        "lib/Wallet.php": (
            "<?php\nclass Wallet {\n  public function depositFunds($n) {\n    return $n;\n  }\n}\n"
        ),
        "tests/WalletTest.php": (
            "<?php\nclass WalletTest {\n  public function testDeposit() {\n"
            "    $w = new Wallet();\n    $w->depositFunds(1);\n  }\n}\n"
        ),
    }
    changed = {
        **files,
        "src/pricing.js": "export function applyDiscountRate(x) {\n  return x * 0.8;\n}\n",
        "lib/Wallet.php": (
            "<?php\nclass Wallet {\n  public function depositFunds($n) {\n    return $n + 1;\n  }\n}\n"
        ),
    }
    old = _build(tmp_path, "v1", files)
    new = _build(tmp_path, "v2", changed)
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert {"src/__tests__/pricing.js", "tests/WalletTest.php"} <= set(res["affected_tests"]), res


def test_a_test_inside_a_source_file_marks_the_selection_incomplete(tmp_path):
    lib = "pub fn tokenize(s: &str) -> usize {\n    s.len()\n}\n"
    tests = (
        "\n#[cfg(test)]\nmod tests {\n    use super::*;\n    #[test]\n"
        '    fn splits() {\n        assert_eq!(tokenize("a"), 1);\n    }\n}\n'
    )
    old = _build(tmp_path, "v1", {"src/lib.rs": lib + tests})
    new = _build(tmp_path, "v2", {"src/lib.rs": lib.replace("s.len()", "s.len() + 0") + tests})
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert res["truncated"] and "inside source files" in res["incomplete_reason"], res


def test_an_overriding_method_reaches_tests_that_call_the_base_method(tmp_path):
    """`Square.compute_area` overrides `Shape.compute_area`; the test calls only the base
    method's caller, so the override's edit selected nothing and claimed completeness."""
    files = {
        "shapes/__init__.py": "",
        "shapes/base.py": (
            "class Shape:\n    def describe_shape(self):\n"
            "        return self.compute_area()\n\n"
            "    def compute_area(self):\n        return 0\n"
        ),
        "shapes/square.py": (
            "from shapes.base import Shape\n\n\nclass Square(Shape):\n"
            "    def __init__(self, side):\n        self.side = side\n\n"
            "    def compute_area(self):\n        return self.side * self.side\n"
        ),
        "tests/test_square.py": (
            "from shapes.base import Shape\n\n\ndef test_describe():\n"
            "    assert Shape().describe_shape() == 0\n"
        ),
    }
    changed = {
        **files,
        "shapes/square.py": files["shapes/square.py"].replace("side\n", "side + 1\n"),
    }
    old = _build(tmp_path, "v1", files)
    new = _build(tmp_path, "v2", changed)
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert "tests/test_square.py" in res["affected_tests"], res


def test_an_edit_in_a_test_file_is_not_an_inline_test(tmp_path):
    test = "from pkg.calc import bump\n\n\ndef test_bump():\n    assert bump(1) == 2\n"
    old = _build(tmp_path, "v1", CALC)
    new = _build(tmp_path, "v2", {**CALC, "tests/test_calc.py": test.replace("== 2", "== 2, 'x'")})
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert res["affected_tests"] == ["tests/test_calc.py"], res
    assert "inside source files" not in (res.get("incomplete_reason") or ""), res


def test_a_fixture_outside_conftest_marks_the_selection_incomplete(tmp_path):
    """`pytest_plugins` loads fixtures from any module; tests take them by injection,
    which no edge shows, so reaching one must not claim a complete selection."""
    db = "def open_database(url):\n    return {'ok': True}\n"
    files = {
        "app/__init__.py": "",
        "app/db.py": db,
        "conftest.py": 'pytest_plugins = ["tests.fixtures_db"]\n',
        "tests/fixtures_db.py": (
            "import pytest\nfrom app.db import open_database\n\n\n@pytest.fixture\n"
            "def db_conn():\n    return open_database('m')\n"
        ),
        "tests/test_uses.py": "def test_it(db_conn):\n    assert db_conn['ok']\n",
    }
    old = _build(tmp_path, "v1", files)
    new = _build(tmp_path, "v2", {**files, "app/db.py": db.replace("True", "1")})
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert res["truncated"], res
    assert "tests/fixtures_db.py" in res.get("conftests_reached", []), res


CTOR = {
    "pkg/__init__.py": "from pkg.client import Client\n",
    "pkg/util.py": "def default_retries():\n    return 3\n",
    "pkg/client.py": (
        "from pkg.util import default_retries\n\n\nclass Client:\n"
        "    def __init__(self):\n        self.retries = default_retries()\n"
    ),
    "tests/test_client.py": (
        "import pkg\n\n\ndef test_defaults():\n    assert pkg.Client().retries == 3\n"
    ),
}


def test_a_change_reached_through_a_constructor_selects_the_tests_that_build_it(tmp_path):
    """`Client()` is a call edge to `Client`, never to `Client.__init__`: the walk stopped at
    `__init__`, selected nothing and claimed completeness (httpx: every `Client(...)` test)."""
    import json

    from repo2graph.mcp.retrieval import tool_repo_blast_radius

    new = _build(tmp_path, "v1", CTOR)
    res = find_affected_tests(Index(new), modified_spans={"pkg/util.py": [(2, 2)]})
    assert res["affected_tests"] == ["tests/test_client.py"], res
    blast = json.loads(tool_repo_blast_radius(Index(new), "sym:pkg/util.py::default_retries"))
    callers = {r["node_id"] for r in blast["callers"]}
    assert "sym:tests/test_client.py::test_defaults" in callers, blast


def test_a_method_of_a_class_local_to_another_files_function_is_not_a_call_target(tmp_path):
    """`t.convert(v)` bound at confidence 1.0 to `test_custom.Doubling.convert` in a sibling
    file, so the edit to `IntRange.convert` lost its real test (click `test_IntRange.py`)."""
    conv = "class IntRange:\n    def convert(self, value):\n        return int(value)\n"
    files = {
        "pkg/__init__.py": "from .types import IntRange\n",
        "pkg/types.py": conv,
        "tests/sub/test_helper.py": (
            "def test_custom():\n    class Doubling:\n        def convert(self, value):\n"
            "            return value * 2\n\n    assert Doubling().convert(2) == 4\n"
        ),
        "tests/sub/test_range.py": ("def test_range(t):\n    assert t.convert('3') == 3\n"),
    }
    old = _build(tmp_path, "v1", files)
    new = _build(
        tmp_path, "v2", {**files, "pkg/types.py": conv.replace("int(value)", "int(value) + 0")}
    )
    res = find_affected_tests(Index(new), old_index_dir=old)
    assert "tests/sub/test_range.py" in res["affected_tests"], res


def test_ava_test_files_and_python_files_that_define_tests_are_selected(tmp_path):
    """ky names its AVA tests `test/main.ts` and paramiko sets `python_files = *`
    (`tests/auth.py`): both were walked through as helpers, selecting nothing as complete."""
    files = {
        "source/core.ts": "export function normalizeUrl(url) {\n  return url.trim();\n}\n",
        "test/main.ts": (
            "import test from 'ava';\nimport {normalizeUrl} from '../source/core.js';\n"
            "test('n', t => {\n  t.is(normalizeUrl(' a '), 'a');\n});\n"
        ),
        "test/helpers/server.ts": "export function serve() {\n  return 1;\n}\n",
        "pkg/__init__.py": "",
        "pkg/msg.py": "def get_boolean(b):\n    return b != 0\n",
        "tests/auth.py": (
            "from pkg.msg import get_boolean\n\n\ndef test_auth():\n    assert get_boolean(1)\n"
        ),
        # A mypy fixture defines a test function too, but `python_files` never collects it
        # (sqlalchemy `test/typing/plain_files/**`): pytest aborts on a file passed by name.
        "tests/typing/check_msg.py": (
            "from pkg.msg import get_boolean\n\n\ndef test_types():\n    get_boolean(1)\n"
        ),
        "pytest.ini": "[pytest]\npython_files = test_*.py auth.py\n",
    }
    new = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(new),
        modified_spans={"source/core.ts": [(2, 2)], "pkg/msg.py": [(2, 2)]},
        repo_path=tmp_path / "v1" / "repo",
    )
    assert set(res["affected_tests"]) == {"test/main.ts", "tests/auth.py"}, res
    plain = find_affected_tests(
        Index(new), modified_spans={"pkg/msg.py": [(2, 2)]}, repo_path=tmp_path
    )
    assert plain["affected_tests"] == [], plain  # no config: pytest's defaults collect neither


def test_a_test_that_loads_the_library_by_dynamic_import_is_selected(tmp_path):
    files = {
        "source/index.ts": "export function create(o) {\n  return o;\n}\n",
        "test/stream.ts": (
            "import test from 'ava';\ntest('s', async t => {\n"
            "  const {create} = await import('../source/index.js');\n  t.truthy(create(1));\n});\n"
        ),
    }
    new = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(new), modified_spans={"source/index.ts": [(2, 2)]})
    assert res["affected_tests"] == ["test/stream.ts"], res


def test_a_destructured_commonjs_require_is_followed(tmp_path):
    """`const { add } = require('./math')` bound `add` as a local of unknown value, so the
    call stayed external and the test of its caller was missed, called complete."""
    files = {
        "lib/math.js": "function add(a, b) { return a + b; }\nmodule.exports = { add };\n",
        "lib/fmt.js": (
            "const { add: plus } = require('./math');\n"
            "function total(xs) { return xs.reduce((s, x) => plus(s, x), 0); }\n"
            "module.exports = { total };\n"
        ),
        "test/fmt.test.js": (
            "const { total } = require('../lib/fmt');\ntest('t', () => total([1]));\n"
        ),
    }
    new = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(new), modified_spans={"lib/math.js": [(1, 1)]})
    assert res["affected_tests"] == ["test/fmt.test.js"], res


def test_importers_are_followed_through_files_that_define_nothing(tmp_path):
    """A barrel (`export * from`), a config module of constants and Express wiring define
    no symbols, so nothing walked past them: the tests behind them were missed, complete."""
    files = {
        "pkg/__init__.py": "",
        "pkg/settings.py": "TIMEOUT = 5\n",
        "pkg/config.py": 'from pkg.settings import TIMEOUT\n\nCONFIG = {"timeout": TIMEOUT}\n',
        "tests/test_config.py": (
            "from pkg.config import CONFIG\n\n\ndef test_it():\n    assert CONFIG['timeout'] == 5\n"
        ),
        "src/lib/a.ts": "export function alpha() {\n  return 'a';\n}\n",
        "src/lib/index.ts": "export * from './a.js';\n",
        "test/cb.test.ts": "import {alpha} from '../src/lib/index.js';\nit('a', () => alpha());\n",
        "src/service.js": "function getUser(id) { return { id }; }\nmodule.exports = { getUser };\n",
        "routes/users.js": (
            "const service = require('../src/service');\n"
            "router.get('/', (req, res) => res.json(service.getUser(1)));\n"
            "module.exports = router;\n"
        ),
        "app.js": "const users = require('./routes/users');\napp.use('/users', users);\n",
        "test/users.test.js": "const app = require('../app');\nit('u', () => request(app));\n",
    }
    new = _build(tmp_path, "v1", files)
    cases = {
        "pkg/settings.py": "tests/test_config.py",
        "src/lib/a.ts": "test/cb.test.ts",
        "src/service.js": "test/users.test.js",
    }
    for path, test in cases.items():
        res = find_affected_tests(Index(new), modified_spans={path: [(1, 1)]})
        assert res["affected_tests"] == [test], (path, res)


def test_a_trait_object_call_is_not_bound_to_the_one_imported_impl(tmp_path):
    """`pub use shapes::circle::Circle` made `s.area()` on a `dyn Shape` a confidence-1.0 call
    of `Circle.area`: a change to `Rect.area` selected nothing and called that complete."""
    files = {
        "Cargo.toml": '[package]\nname = "geom"\nversion = "0.1.0"\n',
        "src/lib.rs": (
            "pub mod shapes;\n\npub use shapes::Shape;\npub use shapes::circle::Circle;\n\n"
            "pub fn total_area(items: &[Box<dyn Shape>]) -> f64 {\n"
            "    items.iter().map(|s| s.area()).sum()\n}\n\n"
            "pub fn unit_squares(n: usize) -> Vec<Box<dyn Shape>> {\n"
            "    (0..n).map(|_| Box::new(shapes::rect::Rect { w: 1.0, h: 1.0 }) as Box<dyn Shape>)"
            ".collect()\n}\n"
        ),
        "src/shapes/mod.rs": (
            "pub mod circle;\npub mod rect;\n\npub trait Shape {\n    fn area(&self) -> f64;\n}\n"
        ),
        "src/shapes/circle.rs": (
            "use super::Shape;\npub struct Circle { pub r: f64 }\n"
            "impl Shape for Circle {\n    fn area(&self) -> f64 {\n        self.r * self.r\n    }\n}\n"
        ),
        "src/shapes/rect.rs": (
            "use super::Shape;\npub struct Rect { pub w: f64, pub h: f64 }\n"
            "impl Shape for Rect {\n    fn area(&self) -> f64 {\n        self.w * self.h\n    }\n}\n"
        ),
        # Calls inside a macro's arguments are not resolved: keep `total_area` outside `assert_eq!`.
        "tests/totals.rs": (
            "use geom::{total_area, unit_squares};\n\n#[test]\nfn squares_total() {\n"
            "    let v = unit_squares(3);\n    let t = total_area(&v);\n    assert_eq!(t, 3.0);\n}\n"
        ),
    }
    new = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(new), modified_spans={"src/shapes/rect.rs": [(5, 5)]})
    assert "tests/totals.rs" in res["affected_tests"], res


def test_tests_reach_code_through_the_package_name_and_a_barrel_with_its_own_symbols(tmp_path):
    """`import {basename} from 'mylib'` named no file, and a barrel defining `version()`
    stopped the import walk: both tests were missed with `truncated: false`."""
    files = {
        "package.json": '{"name": "mylib", "main": "dist/index.js", "type": "module"}\n',
        "src/index.ts": (
            "export * from './util/path';\nexport function version() {\n  return '1';\n}\n"
        ),
        "src/util/path.ts": "export function basename(p) {\n  return p.split('/').pop();\n}\n",
        "test/name.js": (
            "import test from 'ava';\nimport {basename} from 'mylib';\n"
            "test('b', t => {\n  t.is(basename('a/b'), 'b');\n});\n"
        ),
        "test/barrel.js": (
            "import test from 'ava';\nimport {basename} from '../src/index.js';\n"
            "test('b', t => {\n  t.is(basename('a/b'), 'b');\n});\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={"src/util/path.ts": [(2, 2)]})
    assert set(res["affected_tests"]) == {"test/name.js", "test/barrel.js"}, res


def test_pytest_python_files_outside_a_test_folder_are_selected(tmp_path):
    """pytest-django's `python_files = tests.py test_*.py *_tests.py` collects
    `shop/models_tests.py`; it was never a candidate, so nothing was selected."""
    files = {
        "pytest.ini": "[pytest]\npython_files = tests.py test_*.py *_tests.py\n",
        "shop/__init__.py": "",
        "shop/models.py": "def price(x):\n    return x + x\n",
        "shop/models_tests.py": (
            "from shop.models import price\n\n\ndef test_price():\n    assert price(1) == 2\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={"shop/models.py": [(2, 2)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert res["affected_tests"] == ["shop/models_tests.py"], res


def _affected(tmp_path, files, edited, line=2):
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={edited: [(line, line)]})
    return set(res["affected_tests"])


def _affected_in_checkout(tmp_path, files, edited, line=2):
    """`_affected` with the checkout given, as the CLI does: source reads work."""
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={edited: [(line, line)]}, repo_path=tmp_path / "v1" / "repo"
    )
    return set(res["affected_tests"])


def test_surefire_failsafe_and_jasmine_names_are_test_files(tmp_path):
    files = {
        "src/main/java/com/acme/Repo.java": (
            "package com.acme;\n\npublic class Repo {\n  public int load() {\n    return 5;\n  }\n}\n"
        ),
        "lib/greet.js": "export function greetUser(n) {\n  return 'hi ' + n;\n}\n",
        "spec/greetSpec.js": (
            "import {greetUser} from '../lib/greet.js';\n"
            "describe('g', () => { it('greets', () => { expect(greetUser('a')).toBe('hi a'); }); });\n"
        ),
    }
    for cls in ("TestRepo", "RepoIT", "ITRepo", "RepoTestCase", "RepoITCase"):
        files[f"src/test/java/com/acme/{cls}.java"] = (
            f"package com.acme;\n\npublic class {cls} {{\n"
            f"  public void testLoad() {{\n    new Repo().load();\n  }}\n}}\n"
        )
    got = _affected(tmp_path, files, "src/main/java/com/acme/Repo.java", 5)
    assert {f"src/test/java/com/acme/{c}.java" for c in ("TestRepo", "RepoIT", "ITRepo")} <= got
    assert {
        "src/test/java/com/acme/RepoTestCase.java",
        "src/test/java/com/acme/RepoITCase.java",
    } <= got
    assert _affected(tmp_path / "j", files, "lib/greet.js") == {"spec/greetSpec.js"}


def test_the_real_package_wins_over_a_fixture_copy_with_its_name(tmp_path):
    """A monorepo's `aaa-fixtures/core` sorts before `packages/core` and shares its name."""
    files = {
        "pnpm-workspace.yaml": "packages:\n  - packages/*\n",
        "aaa-fixtures/core/package.json": '{"name": "@acme/core", "main": "src/index.ts"}\n',
        "aaa-fixtures/core/src/index.ts": "export function libFn() {\n  return 2;\n}\n",
        "packages/core/package.json": '{"name": "@acme/core", "main": "dist/index.js"}\n',
        "packages/core/src/index.ts": "export function libFn() {\n  return 1;\n}\n",
        "packages/app/test/lib.test.ts": (
            "import test from 'ava';\nimport {libFn} from '@acme/core';\n"
            "test('l', t => {\n  t.is(libFn(), 1);\n});\n"
        ),
    }
    assert "packages/app/test/lib.test.ts" in _affected(
        tmp_path, files, "packages/core/src/index.ts"
    )


def test_export_patterns_and_the_imports_field_resolve(tmp_path):
    files = {
        "package.json": (
            '{"name": "patlib", "exports": {"./utils/*": "./dist/helpers/*.js"},'
            ' "imports": {"#priv/*": "./src/inner/*.js"}}\n'
        ),
        "src/helpers/str.ts": "export function strHelp(s) {\n  return s.trim();\n}\n",
        "src/inner/deep.js": "export function helperDeep() {\n  return 1;\n}\n",
        "test/str.test.ts": (
            "import test from 'ava';\nimport {strHelp} from 'patlib/utils/str';\n"
            "test('s', t => {\n  t.is(strHelp(' a '), 'a');\n});\n"
        ),
        "test/deep.test.js": (
            "import test from 'ava';\nimport {helperDeep} from '#priv/deep';\n"
            "test('d', t => {\n  t.is(helperDeep(), 1);\n});\n"
        ),
    }
    assert "test/str.test.ts" in _affected(tmp_path, files, "src/helpers/str.ts")
    assert "test/deep.test.js" in _affected(tmp_path / "d", files, "src/inner/deep.js")


def test_commonjs_barrels_with_their_own_functions_are_walked_through(tmp_path):
    files = {
        "lib/impl.js": "function deepCjs(x) {\n  return x * 6;\n}\nmodule.exports = { deepCjs };\n",
        "lib/index.js": "function own() {\n  return 1;\n}\nmodule.exports = { ...require('./impl'), own };\n",
        "lib/index2.js": (
            "function own2() {\n  return 2;\n}\nObject.assign(exports, require('./impl'));\n"
        ),
        "test/a.test.js": (
            "const lib = require('../lib');\ntest('a', () => { expect(lib.deepCjs(1)).toBe(6); });\n"
        ),
        "test/b.test.js": (
            "const lib = require('../lib/index2');\n"
            "test('b', () => { expect(lib.deepCjs(1)).toBe(6); });\n"
        ),
    }
    assert {"test/a.test.js", "test/b.test.js"} <= _affected(tmp_path, files, "lib/impl.js")


def test_a_rust_use_as_alias_keeps_its_callers(tmp_path):
    files = {
        "Cargo.toml": '[package]\nname = "rsone"\nversion = "0.1.0"\n',
        "src/calc.rs": "pub fn double_it(x: i32) -> i32 {\n    x * 2\n}\n",
        "src/lib.rs": "mod calc;\n\npub use calc::double_it as dbl;\n",
        "tests/reexp.rs": "#[test]\nfn t() {\n    let r = rsone::dbl(3);\n    assert!(r == 6);\n}\n",
        "tests/reexp2.rs": "use rsone::dbl;\n\n#[test]\nfn t() {\n    let r = dbl(3);\n    assert!(r == 6);\n}\n",
    }
    assert {"tests/reexp.rs", "tests/reexp2.rs"} <= _affected(tmp_path, files, "src/calc.rs")


def test_more_commonjs_barrel_forms_are_walked_through(tmp_path):
    impl = "function work{n}(x) {{\n  return x * {n};\n}}\nmodule.exports = {{ work{n} }};\n"
    files = {f"lib/impl{n}.js": impl.format(n=n) for n in (5, 7, 8)}
    files |= {
        "lib/b3.js": "function own3() {\n  return 3;\n}\nexports.work5 = require('./impl5');\n",
        "lib/b4.js": (
            "const impl7 = require('./impl7');\nfunction own4() {\n  return 4;\n}\n"
            "module.exports = { ...impl7, own4 };\n"
        ),
        "lib/b5.js": (
            "function own5() {\n  return 5;\n}\n"
            "module.exports = { work8: require('./impl8').work8, own5 };\n"
        ),
    }
    for b in (3, 4, 5):
        files[f"test/b{b}.test.js"] = (
            f"const lib = require('../lib/b{b}');\ntest('b', () => {{ expect(lib).toBeTruthy(); }});\n"
        )
    for n, b in ((5, 3), (7, 4), (8, 5)):
        assert f"test/b{b}.test.js" in _affected(tmp_path / f"i{n}", files, f"lib/impl{n}.js"), n


def test_a_rust_alias_is_per_file_and_beats_a_same_named_function(tmp_path):
    files = {
        "Cargo.toml": '[package]\nname = "ra"\nversion = "0.1.0"\n',
        "src/lib.rs": "pub mod math;\npub mod other;\npub mod user_a;\npub mod user_b;\n",
        "src/math.rs": "pub fn triple_it(x: i32) -> i32 {\n    x * 3\n}\n",
        "src/other.rs": "pub fn tpl(x: i32) -> i32 {\n    x + x + x\n}\n",
        "src/user_a.rs": "use crate::math::{triple_it as tpl};\n\npub fn use_a(v: i32) -> i32 {\n    tpl(v)\n}\n",
        "src/user_b.rs": "use crate::other::tpl as op;\n\npub fn use_b(v: i32) -> i32 {\n    op(v)\n}\n",
        "tests/a.rs": "use ra::user_a::use_a;\n\n#[test]\nfn ta() {\n    assert_eq!(use_a(1), 3);\n}\n",
        "tests/b.rs": "use ra::user_b::use_b;\n\n#[test]\nfn tb() {\n    assert_eq!(use_b(1), 3);\n}\n",
    }
    assert _affected(tmp_path / "m", files, "src/math.rs") == {"tests/a.rs"}
    assert _affected(tmp_path / "o", files, "src/other.rs") == {"tests/b.rs"}


def test_content_collected_test_files_are_selected(tmp_path):
    """XCTest, googletest and cargo's `tests/<dir>/main.rs` collect by content or layout."""
    swift = {
        "Sources/Calc/Calc.swift": "public func addNumbers(_ a: Int, _ b: Int) -> Int {\n    return a + b\n}\n",
        "Tests/CalcTests/CalcTest.swift": (
            "import XCTest\n\nfinal class CalcTest: XCTestCase {\n"
            "    func testAdd() {\n        XCTAssertEqual(addNumbers(1, 2), 3)\n    }\n}\n"
        ),
    }
    cpp = {
        "src/parser.cpp": "int parse_number(int v) {\n    return v * 10;\n}\n",
        "tests/parser_test.cpp": "int parse_number(int v);\nvoid check() {\n    parse_number(1);\n}\n",
    }
    cargo = {
        "Cargo.toml": '[package]\nname = "rs"\nversion = "0.1.0"\n',
        "src/lib.rs": "pub fn add_numbers(a: i32, b: i32) -> i32 {\n    a + b\n}\n",
        "tests/integ/main.rs": (
            "#[test]\nfn t() {\n    let r = rs::add_numbers(1, 2);\n    assert!(r == 3);\n}\n"
        ),
    }
    assert "Tests/CalcTests/CalcTest.swift" in _affected(
        tmp_path / "s", swift, "Sources/Calc/Calc.swift"
    )
    assert "tests/parser_test.cpp" in _affected(tmp_path / "c", cpp, "src/parser.cpp")
    assert "tests/integ/main.rs" in _affected(tmp_path / "r", cargo, "src/lib.rs")


def test_an_uncalled_go_function_value_marks_the_selection_incomplete(tmp_path):
    files = {
        "go.mod": "module example.com/gv\n\ngo 1.21\n",
        "core.go": (
            "package gv\n\nfunc handleAlpha(x int) int {\n\treturn x * 2\n}\n\n"
            'var handlers = map[string]func(int) int{"alpha": handleAlpha}\n\n'
            "func Dispatch(name string, x int) int {\n\treturn handlers[name](x)\n}\n"
        ),
        "core_test.go": (
            'package gv\n\nimport "testing"\n\nfunc TestDispatch(t *testing.T) {\n'
            '\tif Dispatch("alpha", 1) != 2 {\n\t\tt.Fatal("bad")\n\t}\n}\n'
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={"core.go": [(4, 4)]})
    assert res["truncated"] is True and "handleAlpha" in res["incomplete_reason"], res


@pytest.mark.parametrize(
    ("edited", "flagged"),
    [(4, True), (10, True), (15, False)],
    ids=["display", "generic-bound", "inherent"],
)
def test_an_uncalled_rust_trait_method_marks_the_selection_incomplete(tmp_path, edited, flagged):
    files = {
        "Cargo.toml": '[package]\nname = "tm"\nversion = "0.1.0"\n',
        "src/lib.rs": (
            "pub struct Tag;\nimpl std::fmt::Display for Tag {\n"
            "    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {\n"
            '        write!(f, "tag")\n    }\n}\n'
            "impl<F: for<'a> Fn(&'a str)> outside::Visitor<F> for Tag {\n"
            "    type Value = u8;\n"
            "    fn expecting(&self) -> u8 {\n        1\n    }\n}\n"
            "impl Tag {\n    pub fn size(&self) -> u8 {\n        2\n    }\n}\n"
        ),
        "tests/tag.rs": '#[test]\nfn t() {\n    assert_eq!(format!("{}", tm::Tag), "tag");\n}\n',
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={"src/lib.rs": [(edited, edited)]})
    assert ("trait method" in (res.get("incomplete_reason") or "")) is flagged, res
    assert res["truncated"] or res["affected_tests"] or not flagged


def test_every_conditional_export_target_is_a_dependency(tmp_path):
    files = {
        "package.json": (
            '{"name": "@acme/core", "exports": {".": {"import": "./src/index.js",'
            ' "require": "./lib/index.cjs"}}}\n'
        ),
        "src/index.js": "export function f() {\n  return 1;\n}\n",
        "lib/index.cjs": "function f() {\n  return 1;\n}\nmodule.exports = { f };\n",
        "test/cjs.test.js": (
            "const core = require('@acme/core');\ntest('c', () => { expect(core.f()).toBe(1); });\n"
        ),
    }
    assert "test/cjs.test.js" in _affected(tmp_path, files, "lib/index.cjs")


_RSPEC_GEM = {
    "lib/mygem.rb": 'require "mygem/slug"\nmodule Mygem; end\n',
    "lib/mygem/slug.rb": (
        'module Mygem\n  module Slug\n    def self.make(s)\n      s.downcase.tr(" ", "-")\n'
        "    end\n  end\nend\n"
    ),
    "spec/spec_helper.rb": 'require "mygem"\n',
    "spec/slug_spec.rb": (
        'require "spec_helper"\nRSpec.describe Mygem::Slug do\n  it "slugs" do\n'
        '    expect(Mygem::Slug.make("A B")).to eq("a-b")\n  end\nend\n'
    ),
}


@pytest.mark.parametrize(
    ("files", "edited", "line", "want"),
    [
        pytest.param(
            {
                "package.json": '{"name":"v1","main":"index.js"}',
                "index.js": "function top(x) {\n  return x + 1;\n}\nmodule.exports = { top };\n",
                "test/top.test.js": "const { top } = require('..');\ntest('t', () => top(1));\n",
            },
            "index.js",
            2,
            {"test/top.test.js"},
            id="require-parent-dir",
        ),
        pytest.param(
            {
                "src/util/index.ts": "export function slug(s: string) {\n  return s.trim();\n}\n",
                "src/util/test/a.test.ts": "import {slug} from '..';\nit('a', () => slug(' a'));\n",
                "src/util/test/b.test.ts": "import {slug} from '../';\nit('b', () => slug(' b'));\n",
            },
            "src/util/index.ts",
            2,
            {"src/util/test/a.test.ts", "src/util/test/b.test.ts"},
            id="import-parent-dir",
        ),
        pytest.param(
            {
                "apps/web/tsconfig.json": (
                    '{"compilerOptions":{"baseUrl":".","paths":{"@/*":["src/*"]}}}'
                ),
                "apps/web/src/lib/money.ts": (
                    "export function cents(x: number) {\n  return x * 100;\n}\n"
                ),
                "apps/web/test/money.test.ts": (
                    "import { cents } from '@/lib/money';\nit('c', () => cents(1));\n"
                ),
            },
            "apps/web/src/lib/money.ts",
            2,
            {"apps/web/test/money.test.ts"},
            id="package-tsconfig-paths",
        ),
        pytest.param(
            {
                "util/coding.h": "#pragma once\nnamespace db { int EncodeFixed(int v); }\n",
                "util/coding.cc": (
                    '#include "util/coding.h"\nnamespace db { int EncodeFixed(int v) {\n'
                    "  return v & 0xff;\n} }\n"
                ),
                "util/coding_test.cc": (
                    '#include "util/coding.h"\nnamespace db {\nTEST(Coding, Fixed) {\n'
                    "  ASSERT_EQ(EncodeFixed(1), 1);\n}\n}\n"
                ),
            },
            "util/coding.cc",
            3,
            {"util/coding_test.cc"},
            id="colocated-gtest",
        ),
        pytest.param(_RSPEC_GEM, "lib/mygem/slug.rb", 4, {"spec/slug_spec.rb"}, id="spec-helper"),
        pytest.param(
            {
                "src/main/kotlin/a/Util.kt": "package a\n\nfun twice(x: Int): Int = x * 2\n",
                "src/integrationTest/kotlin/a/TwiceFlow.kt": (
                    "package a\n\nimport org.junit.jupiter.api.Test\n\n"
                    "class TwiceFlow {\n  @Test fun t() { twice(1) }\n}\n"
                ),
            },
            "src/main/kotlin/a/Util.kt",
            3,
            {"src/integrationTest/kotlin/a/TwiceFlow.kt"},
            id="gradle-test-source-set",
        ),
    ],
)
def test_parent_imports_package_aliases_colocated_and_helper_loaded_tests(
    tmp_path, files, edited, line, want
):
    assert _affected(tmp_path, files, edited, line) == want


def test_rspec_dotfile_requires_and_rails_autoload_are_honest(tmp_path):
    files = {
        **_RSPEC_GEM,
        ".rspec": "--require spec_helper\n",
        "spec/bare_spec.rb": 'RSpec.describe Mygem::Slug do\n  it "x" do\n    1\n  end\nend\n',
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx),
        modified_spans={"lib/mygem/slug.rb": [(4, 4)]},
        repo_path=tmp_path / "v1" / "repo",
    )
    assert set(res["affected_tests"]) == {"spec/slug_spec.rb", "spec/bare_spec.rb"}
    rails = {
        "app/models/user.rb": 'class User\n  def full_name\n    "a b"\n  end\nend\n',
        "spec/rails_helper.rb": 'require_relative "../config/environment"\n',
        "spec/models/user_spec.rb": (
            'require "rails_helper"\nRSpec.describe User do\n  it "n" do\n'
            "    User.new.full_name\n  end\nend\n"
        ),
    }
    idx = _build(tmp_path / "r", "v1", rails)
    res = find_affected_tests(Index(idx), modified_spans={"app/models/user.rb": [(3, 3)]})
    assert res["affected_tests"] == []
    assert res["truncated"] and "autoloading" in res["incomplete_reason"]


def test_deno_bun_names_and_vitest_in_source_tests_are_selected(tmp_path):
    files = {
        "greet.ts": 'export function greet(n: string): string {\n  return "hi " + n;\n}\n',
        "greet_test.ts": 'import { greet } from "./greet.ts";\nDeno.test("g", () => greet("a"));\n',
        "greet_spec.ts": 'import { greet } from "./greet";\ntest("g", () => greet("a"));\n',
        "greet.test.cts": 'const { greet } = require("./greet");\ntest("g", () => greet("a"));\n',
    }
    assert _affected(tmp_path, files, "greet.ts") == {
        "greet_test.ts",
        "greet_spec.ts",
        "greet.test.cts",
    }
    vitest = "\nif (import.meta.vitest) {\n  import.meta.vitest.it('t', () => {});\n}\n"
    files = {
        "src/math.ts": "export function add(a: number, b: number) {\n  return a + b;\n}\n" + vitest,
        "src/sum.ts": (
            "import { add } from './math';\n\nexport function sum(xs: number[]) {\n"
            "  return xs.reduce(add, 0);\n}\n" + vitest
        ),
        "src/other.ts": "export function other() {\n  return 1;\n}\n" + vitest,
    }
    assert _affected(tmp_path / "v", files, "src/math.ts") == {"src/math.ts", "src/sum.ts"}


def test_a_method_body_edit_does_not_seed_its_whole_class(tmp_path):
    """httpx: one line in `Response.iter_lines` selected 17 test files, not 2."""
    files = {
        "shapes.py": (
            "class Box:\n    def __init__(self, w):\n        self.w = w\n\n"
            "    def area(self):\n        return self.w * self.w\n\n"
            "    def perim(self):\n        return 4 * self.w\n"
        ),
        "app.py": "from shapes import Box\n\n\ndef use_area():\n    return Box(1).area()\n",
        "tests/test_app.py": "from app import use_area\n\n\ndef test_use():\n    assert use_area() == 1\n",
        "tests/test_perim.py": (
            "from shapes import Box\n\n\ndef test_perim():\n    assert Box(2).perim() == 8\n"
        ),
    }
    assert _affected(tmp_path, files, "shapes.py", 9) == {"tests/test_perim.py"}
    # A class-level line still reaches every user of the class.
    assert _affected(tmp_path / "c", files, "shapes.py", 1) == {
        "tests/test_app.py",
        "tests/test_perim.py",
    }


def test_a_name_only_guess_is_no_reason_to_narrow_a_property_edit(tmp_path):
    """flask: `@app.endpoint(...)` guessed onto the `Request.endpoint` property dropped the
    class seed, and with it every test that builds a `Request`."""
    files = {
        "wrappers.py": (
            "class Request:\n    @property\n    def endpoint(self):\n"
            "        return 'x'\n\n    def blueprint(self):\n        return self.endpoint\n"
        ),
        "scaffold.py": "class Scaffold:\n    def endpoint(self, name):\n        return name\n",
        "tests/test_deco.py": ("def test_deco(app):\n    app.endpoint('bar')\n"),
        "helpers.py": "from wrappers import Request\n\n\ndef make():\n    return Request().blueprint()\n",
        "tests/test_req.py": "from helpers import make\n\n\ndef test_bp():\n    assert make()\n",
    }
    assert "tests/test_req.py" in _affected(tmp_path, files, "wrappers.py", 4)


def test_a_go_function_passed_as_a_value_selects_the_tests_naming_it(tmp_path):
    """cobra: `getCommand(NoArgs, false)` in `args_test.go` left `NoArgs` with no edge."""
    files = {
        "go.mod": "module example.com/c\n\ngo 1.21\n",
        "args.go": "package c\n\nfunc NoArgs(a []string) error {\n\treturn nil\n}\n",
        "cmd.go": "package c\n\ntype Cmd struct{ Args func([]string) error }\n",
        "args_test.go": (
            'package c\n\nimport "testing"\n\nfunc TestNoArgs(t *testing.T) {\n'
            "\tc := Cmd{Args: NoArgs}\n\t_ = c\n}\n"
        ),
        "cmd_test.go": (
            'package c\n\nimport "testing"\n\nfunc TestCmd(t *testing.T) {\n\t_ = Cmd{}\n}\n'
        ),
    }
    assert _affected(tmp_path, files, "args.go", 4) == {"args_test.go"}


def test_pytest_relaxed_spec_files_are_tests(tmp_path):
    """paramiko: `python_files = *` plus pytest-relaxed collects `class PKey_:` specs."""
    files = {
        "pytest.ini": "[pytest]\ntestpaths = tests\npython_files = *\n",
        "pyproject.toml": '[project]\nname = "p"\n[dependency-groups]\ndev = ["pytest-relaxed>=2"]\n',
        "lib/pkey.py": "class PKey:\n    def from_path(self, p):\n        return p\n",
        "tests/pkey.py": (
            "from lib.pkey import PKey\n\n\nclass PKey_:\n    def loads_from_str(self):\n"
            "        PKey().from_path('x')\n"
        ),
        "tests/_util.py": "def helper():\n    return 1\n",
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={"lib/pkey.py": [(3, 3)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert "tests/pkey.py" in res["affected_tests"]


def test_a_long_shot_guess_at_a_dict_method_is_not_walked(tmp_path):
    """sqlalchemy: every `kwargs.pop(k)` guessed onto `_AssociationDict.pop` selected 238 of
    334 test files for a one-line edit."""
    files = {
        "assoc.py": (
            "class Bag:\n    def _get(self, k):\n        return k\n\n"
            "    def pop(self, k):\n        return self._get(k)\n"
        ),
        **{
            f"m{i}.py": f"class M{i}:\n    def pop(self, k):\n        return k\n" for i in range(12)
        },
        "engine.py": "def make(**kwargs):\n    return kwargs.pop('x', None)\n",
        "tests/test_engine.py": "from engine import make\n\n\ndef test_make():\n    make()\n",
        "tests/test_assoc.py": ("from assoc import Bag\n\n\ndef test_bag():\n    Bag().pop('k')\n"),
    }
    got = _affected(tmp_path, files, "assoc.py", 3)
    assert "tests/test_assoc.py" in got and "tests/test_engine.py" not in got


def test_a_lib_layout_package_resolves_and_types_its_receivers(tmp_path):
    """sqlalchemy keeps its package in `lib/` (`where = ["lib"]`): `from sqlalchemy.orm import
    Session` went unresolved, so `s = Session(); s.add(x)` lost its receiver type and the
    test calling `Session.add` was dropped."""
    files = {
        "pyproject.toml": '[tool.setuptools.packages.find]\nwhere = ["lib"]\n',
        "lib/pkg/__init__.py": "from .store import Zstore as Zstore\n",
        "lib/pkg/store.py": (
            "class Zstore:\n    def __init__(self, db):\n        self.db = db\n\n"
            "    def add(self, x):\n        y = x\n        return y\n"
        ),
        "lib/pkg/others.py": "".join(
            f"class O{i}:\n    def add(self, x):\n        return x\n\n\n" for i in range(6)
        ),
        # A confident caller, so the edit seeds `Zstore.add` alone, not the class.
        "lib/pkg/runner.py": (
            "from .store import Zstore\n\n\ndef run(s: Zstore):\n    return s.add(1)\n"
        ),
        "tests/test_h.py": (
            "from pkg import Zstore\n\n\ndef test_h():\n    s = Zstore(None)\n    assert s.add(1) == 1\n"
        ),
    }
    assert "tests/test_h.py" in _affected(tmp_path, files, "lib/pkg/store.py", 6)


def test_a_test_imports_the_package_beside_it_not_a_twin_in_another_holder(tmp_path):
    """httplib2 shipped `python2/httplib2` and `python3/httplib2`, each with its test beside it:
    a holder root sorted first made `python3/test_h.py` bind to the `python2` copy."""
    files = {}
    for d in ("python2", "python3"):
        files[f"{d}/hpkg/__init__.py"] = "def request(url):\n    return 'GET ' + url\n"
        files[f"{d}/test_h.py"] = (
            "from hpkg import request\n\n\ndef test_r():\n    assert request('a') == 'GET a'\n"
        )
    assert _affected(tmp_path, files, "python3/hpkg/__init__.py") == {"python3/test_h.py"}
    assert _affected(tmp_path / "b", files, "python2/hpkg/__init__.py") == {"python2/test_h.py"}


def test_a_function_passed_as_a_value_reaches_the_tests_of_its_user(tmp_path):
    """`xs.map(fmt)` and `map(fmt, xs)` leave no CALLS edge: the tests of the function
    that passes `fmt` along were dropped with no incomplete note."""
    ts = {
        "src/fmt.ts": "export function fmt(x: number): string {\n  return String(x);\n}\n",
        "src/report.ts": (
            "import { fmt } from './fmt';\n\n"
            "export function render(xs: number[]): string {\n  return xs.map(fmt).join(',');\n}\n"
        ),
        "test/report.test.ts": (
            "import { render } from '../src/report';\n\n"
            "test('r', () => { expect(render([1])).toBe('1'); });\n"
        ),
    }
    assert _affected(tmp_path, ts, "src/fmt.ts") == {"test/report.test.ts"}
    py = {
        "pkg/__init__.py": "",
        "pkg/helpers.py": "def fmt(x):\n    return str(x)\n",
        "pkg/report.py": (
            "from pkg.helpers import fmt\n\n\ndef render(xs):\n    return ','.join(map(fmt, xs))\n"
        ),
        "tests/test_report.py": (
            "from pkg.report import render\n\n\ndef test_r():\n    assert render([1]) == '1'\n"
        ),
    }
    assert _affected(tmp_path / "py", py, "pkg/helpers.py") == {"tests/test_report.py"}


def test_rust_crate_root_reexports_and_mod_helpers_reach_integration_tests(tmp_path):
    """`pub use geo::shapes::area;` in `lib.rs` and `mod common;` in `tests/area.rs`:
    neither left an edge, so `tests/area.rs` was missed for edits it runs."""
    base = {
        "Cargo.toml": '[package]\nname = "my_geo"\nversion = "0.1.0"\n',
        "src/geo/mod.rs": "pub mod shapes;\n",
        "src/geo/shapes.rs": (
            "pub struct Rect { pub w: f64, pub h: f64 }\n\n"
            "impl Rect {\n    pub fn new(w: f64, h: f64) -> Self { Rect { w, h } }\n}\n\n"
            "pub fn area(r: &Rect) -> f64 {\n    r.w * r.h\n}\n"
        ),
    }
    reexport = {
        **base,
        "src/lib.rs": "pub mod geo;\npub use geo::shapes::area;\n\npub fn version() -> u32 {\n    1\n}\n",
        "tests/area.rs": (
            "use my_geo::area;\n\n#[test]\nfn unit_area() {\n"
            "    assert_eq!(area(&my_geo::geo::shapes::Rect { w: 1.0, h: 1.0 }), 1.0);\n}\n"
        ),
    }
    assert _affected(tmp_path, reexport, "src/geo/shapes.rs", 9) == {"tests/area.rs"}
    helper = {
        **base,
        "src/lib.rs": "pub mod geo;\n",
        "tests/common/mod.rs": (
            "use my_geo::geo::shapes::Rect;\npub fn unit() -> Rect { Rect::new(1.0, 1.0) }\n"
        ),
        "tests/area.rs": (
            "mod common;\n\n#[test]\nfn unit_w() {\n    assert_eq!(common::unit().w, 1.0);\n}\n"
        ),
    }
    assert "tests/area.rs" in _affected(tmp_path / "b", helper, "src/geo/shapes.rs", 4)


_DELETE_B = """diff --git a/pkg/more.py b/pkg/more.py
--- a/pkg/more.py
+++ b/pkg/more.py
@@ -4,6 +4,0 @@ def a():
-def b():
-    x = 1
-    return x
-
-
-
"""


def test_deleting_a_whole_function_marks_no_neighbour_and_names_the_deletion():
    """A pure deletion's gap span fell on the blank line between two functions, read as
    module code, and marked every symbol of the file (and its importers) modified."""
    from repo2graph.graphdiff import parse_git_diff_ranges

    spans = parse_git_diff_ranges(_DELETE_B)
    assert spans.get("pkg/more.py", []) == []
    assert spans.removed_defs == {"pkg/more.py": {"b"}}
    # A deleted constant is module code: its span stays.
    const = _DELETE_B.replace("-def b():\n-    x = 1\n-    return x\n", "-LIMIT = 3\n-\n-\n")
    assert parse_git_diff_ranges(const.replace("-4,6", "-4,5"))["pkg/more.py"]


def test_a_deleted_function_the_index_lost_selects_the_tests_naming_it(tmp_path):
    """Built after the edit, the index has no `fmt` and no edge to it: the test calling
    `helpers.fmt` was dropped with an empty incomplete note."""
    from repo2graph.graphdiff import DiffSpans

    files = {
        "pkg/__init__.py": "",
        "pkg/helpers.py": "def parse(x):\n    return int(x)\n",
        "tests/test_fmt.py": (
            "from pkg import helpers\n\n\ndef test_f():\n    assert helpers.fmt(1) == '1'\n"
        ),
        "tests/test_parse.py": (
            "from pkg.helpers import parse\n\n\ndef test_p():\n    assert parse('1') == 1\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    spans = DiffSpans()
    spans["pkg/helpers.py"] = []
    spans.removed_defs = {"pkg/helpers.py": {"fmt"}}
    spans["pkg/helpers.py"] = [(1, 1)]
    res = find_affected_tests(Index(idx), modified_spans=spans)
    assert "tests/test_fmt.py" in res["affected_tests"]
    assert "pkg/helpers.py::fmt" in res["incomplete_reason"]


_DELETE_REQUEST_SUMMARY = """diff --git a/pkg/models.py b/pkg/models.py
--- a/pkg/models.py
+++ b/pkg/models.py
@@ -5,3 +4,0 @@ class Request:
-    def summary(self):
-        return "req:" + self.body
-
"""


def test_a_deleted_method_seeds_its_own_class_not_a_namesake(tmp_path):
    """`Request.summary` and `Response.summary` share a file: the deletion seeded the
    last one by name, so the tests of `Request.summary`'s users were dropped."""
    from repo2graph.graphdiff import parse_git_diff_ranges

    files = {
        "pkg/__init__.py": "",
        "pkg/models.py": (
            "class Request:\n    def __init__(self, body):\n        self.body = body\n\n"
            "    def summary(self):\n        return 'req:' + self.body\n\n\n"
            "class Response:\n    def __init__(self, code):\n        self.code = code\n\n"
            "    def summary(self):\n        return 'res:' + str(self.code)\n"
        ),
        "pkg/service.py": (
            "from pkg.models import Request\n\n\n"
            "def describe(body):\n    r: Request = Request(body)\n    return r.summary()\n"
        ),
        "tests/test_service.py": (
            "from pkg.service import describe\n\n\n"
            "def test_d():\n    assert describe('a') == 'req:a'\n"
        ),
        "tests/test_other.py": (
            "from pkg.models import Response\n\n\n"
            "def test_o():\n    assert Response(1).summary() == 'res:1'\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    spans = parse_git_diff_ranges(_DELETE_REQUEST_SUMMARY)
    assert spans.removed_at == {"pkg/models.py": {("summary", 5)}}
    res = find_affected_tests(Index(idx), modified_spans=spans)
    assert "tests/test_service.py" in res["affected_tests"]
    assert [m for m in res["modified_symbols"] if "summary" in m] == [
        "pkg/models.py::Request.summary"
    ]


def test_registries_qualified_refs_and_reexports_are_value_uses(tmp_path):
    """`HANDLERS = {"up": fmt_upper}` at module level, `key=fmt.fmt_lower`, and
    `map(shout, xs)` with `shout` re-exported by `__init__.py`: none reached its tests."""
    files = {
        "pkg/__init__.py": "from .fmt import shout as shout\n",
        "pkg/fmt.py": (
            "def fmt_upper(t):\n    return t.upper()\n\n\n"
            "def fmt_lower(t):\n    return t.lower()\n\n\n"
            "def shout(t):\n    return t.upper() + '!'\n"
        ),
        "pkg/handlers.py": "from pkg.fmt import fmt_upper\n\nHANDLERS = {'up': fmt_upper}\n",
        "pkg/dispatch.py": (
            "from pkg.handlers import HANDLERS\n\n\n"
            "def run(kind, t):\n    return HANDLERS[kind](t)\n"
        ),
        "pkg/batch.py": (
            "from pkg import fmt\n\n\ndef order(xs):\n    return sorted(xs, key=fmt.fmt_lower)\n"
        ),
        "app/loud.py": "from pkg import shout\n\n\ndef all_loud(xs):\n    return list(map(shout, xs))\n",
        "tests/test_dispatch.py": (
            "from pkg.dispatch import run\n\n\ndef test_r():\n    assert run('up', 'a') == 'A'\n"
        ),
        "tests/test_batch.py": (
            "from pkg.batch import order\n\n\ndef test_o():\n    assert order(['b', 'A'])\n"
        ),
        "tests/test_loud.py": (
            "from app.loud import all_loud\n\n\ndef test_l():\n    assert all_loud(['a'])\n"
        ),
    }
    assert "tests/test_dispatch.py" in _affected(tmp_path, files, "pkg/fmt.py", 2)
    assert "tests/test_batch.py" in _affected(tmp_path / "b", files, "pkg/fmt.py", 6)
    assert "tests/test_loud.py" in _affected(tmp_path / "c", files, "pkg/fmt.py", 10)


def test_a_java_method_reference_is_a_value_use(tmp_path):
    files = {
        "src/main/java/com/ex/Fmt.java": (
            "package com.ex;\n\npublic class Fmt {\n  public static String shout(String s) {\n"
            "    return s.toUpperCase();\n  }\n}\n"
        ),
        "src/main/java/com/ex/Shouter.java": (
            "package com.ex;\n\nimport java.util.List;\nimport java.util.stream.Collectors;\n\n"
            "public class Shouter {\n  public static List<String> all(List<String> xs) {\n"
            "    return xs.stream().map(Fmt::shout).collect(Collectors.toList());\n  }\n}\n"
        ),
        "src/test/java/com/ex/ShouterTest.java": (
            "package com.ex;\n\nimport java.util.List;\n\npublic class ShouterTest {\n"
            '  public void testAll() {\n    Shouter.all(List.of("a"));\n  }\n}\n'
        ),
    }
    got = _affected(tmp_path, files, "src/main/java/com/ex/Fmt.java", 5)
    assert "src/test/java/com/ex/ShouterTest.java" in got


def test_cargo_workspace_members_and_multi_file_test_targets_resolve(tmp_path):
    """`use my_core::shout` in a workspace member, and `tests/integration/main.rs` loading
    `mod helpers;`: the import stayed unresolved and the target was never selected."""
    files = {
        "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
        "crates/my-core/Cargo.toml": '[package]\nname = "my-core"\nversion = "0.1.0"\n',
        "crates/my-core/src/lib.rs": "pub mod text;\npub use text::shout;\n\npub fn v() -> u32 {\n    1\n}\n",
        "crates/my-core/src/text.rs": (
            "pub fn shout(s: &str) -> String {\n    s.to_uppercase()\n}\n"
        ),
        "crates/my-core/tests/shouts.rs": (
            'use my_core::shout;\n\n#[test]\nfn shouts() {\n    assert_eq!(shout("a"), "A");\n}\n'
        ),
        "crates/my-core/tests/integration/main.rs": (
            'mod helpers;\n\n#[test]\nfn twice() {\n    assert_eq!(helpers::twice("a"), "AA");\n}\n'
        ),
        "crates/my-core/tests/integration/helpers/mod.rs": (
            "use my_core::text::shout;\n\npub fn twice(s: &str) -> String {\n"
            "    shout(s).repeat(2)\n}\n"
        ),
    }
    got = _affected(tmp_path, files, "crates/my-core/src/text.rs", 2)
    assert "crates/my-core/tests/shouts.rs" in got
    assert "crates/my-core/tests/integration/main.rs" in got


def test_a_test_using_a_reexported_function_as_a_value_is_selected(tmp_path):
    """`CliRunner().invoke(cli)` with `cli` imported through `mycli/__init__.py`: the test
    was found as a user of `cli` but never recorded as a test to run."""
    files = {
        "mycli/__init__.py": "from .main import cli as cli\n",
        "mycli/main.py": "def cli(name):\n    return 'hello ' + name\n",
        "tests/test_cli.py": (
            "from mycli import cli\n\n\ndef invoke(f, arg):\n    return f(arg)\n\n\n"
            "def test_hello():\n    assert invoke(cli, 'bob')\n"
        ),
    }
    assert _affected(tmp_path, files, "mycli/main.py") == {"tests/test_cli.py"}


def test_a_module_registry_is_not_credited_to_the_next_function(tmp_path):
    """`HANDLERS = {"up": shout}` then `def unrelated()`: the registry went to `unrelated`,
    and the tests reading `HANDLERS` through its importers were dropped silently."""
    files = {
        "app/__init__.py": "",
        "app/fmt.py": (
            "def shout(t):\n    return t.upper()\n\n\nHANDLERS = {'up': shout}\n\n\n"
            "def unrelated():\n    return 1\n"
        ),
        "app/dispatch.py": (
            "from app.fmt import HANDLERS\n\n\ndef run(kind, t):\n    return HANDLERS[kind](t)\n"
        ),
        "app/cmd.py": "from app import dispatch\n\n\ndef main():\n    return dispatch.run('up', 'a')\n",
        "tests/test_cmd.py": (
            "from app.cmd import main\n\n\ndef test_main():\n    assert main() == 'A'\n"
        ),
        "tests/test_far.py": "def test_far(m):\n    __import__(m)\n",  # left out, may load it
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={"app/fmt.py": [(2, 2)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert "tests/test_cmd.py" in res["affected_tests"]
    assert "app/fmt.py::unrelated" not in res["impacted_callers"]
    assert "tests/test_far.py" in res["affected_tests"] and not res["truncated"]


def test_a_constructor_does_not_walk_up_to_every_sibling_of_its_base(tmp_path):
    """`Sub.__init__` reached made `Base.__init__` a seed, and every sibling's
    `super().__init__()` then pulled its own tests in."""
    files = {
        "app/__init__.py": "",
        "app/util.py": "def plain(name):\n    return name.lower()\n",
        "app/errors.py": (
            "from app.util import plain\n\n\nclass Base(Exception):\n"
            "    def __init__(self, msg):\n        super().__init__(msg)\n        self.msg = msg\n\n\n"
            "class Sub(Base):\n    def __init__(self, kind):\n        super().__init__(plain(kind))\n"
        ),
        "app/other.py": (
            "from app.errors import Base\n\n\nclass Other(Base):\n"
            "    def __init__(self, code):\n        super().__init__(str(code))\n"
        ),
        "tests/test_sub.py": (
            "from app.errors import Sub\n\n\ndef test_sub():\n    assert Sub('X').msg == 'x'\n"
        ),
        "tests/test_other.py": (
            "from app.other import Other\n\n\ndef test_other():\n    assert Other(3).msg == '3'\n"
        ),
    }
    assert _affected(tmp_path, files, "app/util.py") == {"tests/test_sub.py"}


def test_only_a_decorator_argument_is_credited_to_the_function_below(tmp_path):
    from types import SimpleNamespace

    from repo2graph.graphdiff import _decorated

    (tmp_path / "m.py").write_text(
        "HANDLERS = dict(\n    up=shout,\n)\n\n\ndef unrelated():\n    return 1\n\n\n"
        "@click.option(\n    '--x',\n    callback=shout,\n)\ndef main(x):\n    return x\n",
        encoding="utf8",
    )
    ids = ("sym:m.py::main", "sym:m.py::unrelated")
    index = SimpleNamespace(nodes={i: {"id": i} for i in ids})
    assert _decorated(index, tmp_path, "m.py", "    callback=shout,") == "sym:m.py::main"
    assert _decorated(index, tmp_path, "m.py", "    up=shout,") is None


def test_a_helper_reached_through_a_property_or_protocol_dunder_seeds_its_class(tmp_path):
    """A `@property`, a TS getter or `__exit__` / `__iter__` is read, never called: the
    walk stopped at it and the tests of the class's users were silently missed."""
    prop = {
        "app/__init__.py": "",
        "app/cart.py": (
            "class Cart:\n    def __init__(self, items):\n        self.items = items\n\n"
            "    def _sum(self):\n        return sum(self.items)\n\n"
            "    @property\n    def total(self):\n        return self._sum() * 1.2\n"
        ),
        "app/checkout.py": (
            "from app.cart import Cart\n\n\ndef checkout(items):\n"
            "    return round(Cart(items).total, 2)\n"
        ),
        "tests/test_checkout.py": (
            "from app.checkout import checkout\n\n\ndef test_c():\n    assert checkout([10])\n"
        ),
        "tests/test_misc.py": "def test_misc():\n    assert True\n",
    }
    assert _affected(tmp_path / "p", prop, "app/cart.py", 6) == {"tests/test_checkout.py"}
    getter = {
        "package.json": '{"name":"t","devDependencies":{"jest":"29"}}',
        "src/cart.ts": (
            "export class Cart {\n  constructor(private items: number[]) {}\n\n"
            "  private sum(): number {\n    return this.items.reduce((a, b) => a + b, 0);\n  }\n\n"
            "  get total(): number {\n    return this.sum() * 1.2;\n  }\n}\n"
        ),
        "src/checkout.ts": (
            "import { Cart } from './cart';\n\nexport function checkout(items: number[]): number {\n"
            "  return new Cart(items).total;\n}\n"
        ),
        "test/checkout.test.ts": (
            "import { checkout } from '../src/checkout';\n\n"
            "test('c', () => {\n  expect(checkout([10])).toBe(12);\n});\n"
        ),
        "test/x.test.ts": "test('x', () => expect(1).toBe(1));\n",
    }
    assert _affected(tmp_path / "g", getter, "src/cart.ts", 5) == {"test/checkout.test.ts"}
    dunder = {
        "app/__init__.py": "",
        "app/lock.py": (
            "class FileLock:\n    def __init__(self, path):\n        self.fd = None\n\n"
            "    def _release(self):\n        self.fd = None\n\n"
            "    def __enter__(self):\n        return self\n\n"
            "    def __exit__(self, *exc):\n        self._release()\n"
        ),
        "app/jobs.py": (
            "from app.lock import FileLock\n\n\ndef run_job(path):\n"
            "    with FileLock(path):\n        return 'done'\n"
        ),
        "tests/test_jobs.py": (
            "from app.jobs import run_job\n\n\ndef test_job():\n    assert run_job('x')\n"
        ),
        "tests/test_misc.py": "def test_misc():\n    assert True\n",
    }
    assert _affected(tmp_path / "d", dunder, "app/lock.py", 6) == {"tests/test_jobs.py"}


def test_a_method_passed_as_a_value_reaches_the_tests_of_its_users(tmp_path):
    """`map(self._norm, xs)`, a Go `mux.HandleFunc("/x", h.List)` and a class-level
    dispatch table use a method without a call edge."""
    pyself = {
        "app/__init__.py": "",
        "app/clean.py": (
            "class Cleaner:\n    def _norm(self, s):\n        return s.strip().lower()\n\n"
            "    def run(self, text):\n        return list(map(self._norm, text.split(',')))\n\n"
            "    def one(self, s):\n        return self._norm(s)\n"
        ),
        "app/service.py": (
            "from app.clean import Cleaner\n\n\ndef process(text):\n    return Cleaner().run(text)\n"
        ),
        "tests/test_service.py": (
            "from app.service import process\n\n\ndef test_p():\n    assert process('a')\n"
        ),
        # A typed call to `one` keeps the class from being seeded: only `self._norm` leads on.
        "tests/test_one.py": (
            "from app.clean import Cleaner\n\n\ndef test_one():\n    assert Cleaner().one('a')\n"
        ),
        "tests/test_misc.py": "def test_misc():\n    assert True\n",
    }
    assert "tests/test_service.py" in _affected(tmp_path / "s", pyself, "app/clean.py", 3)
    tsself = {
        "package.json": '{"name":"t","devDependencies":{"jest":"29"}}',
        "src/cleaner.ts": (
            "export class Cleaner {\n  private norm(s: string): string {\n"
            "    return s.trim().toLowerCase();\n  }\n\n"
            "  run(text: string): string[] {\n    return text.split(',').map(this.norm);\n  }\n\n"
            "  one(s: string): string {\n    return this.norm(s);\n  }\n}\n"
        ),
        "src/service.ts": (
            "import { Cleaner } from './cleaner';\n\n"
            "export function processText(text: string): string[] {\n"
            "  return new Cleaner().run(text);\n}\n"
        ),
        "test/service.test.ts": (
            "import { processText } from '../src/service';\n\n"
            "test('p', () => {\n  expect(processText('a')).toEqual(['a']);\n});\n"
        ),
        "test/x.test.ts": "test('x', () => expect(1).toBe(1));\n",
    }
    assert "test/service.test.ts" in _affected(tmp_path / "ts", tsself, "src/cleaner.ts", 3)
    go = {
        "go.mod": "module example.com/svc\n\ngo 1.21\n",
        "api/handlers.go": (
            'package api\n\nimport "net/http"\n\ntype Handler struct {\n\tnames []string\n}\n\n'
            "func (h *Handler) List(w http.ResponseWriter, r *http.Request) {\n"
            "\tw.WriteHeader(200)\n}\n\n"
            "func NewRouter() http.Handler {\n\th := &Handler{}\n\tmux := http.NewServeMux()\n"
            '\tmux.HandleFunc("/names", h.List)\n\treturn mux\n}\n'
        ),
        "api/handlers_test.go": (
            'package api\n\nimport "testing"\n\nfunc TestNames(t *testing.T) {\n'
            "\t_ = NewRouter()\n}\n"
        ),
    }
    assert _affected(tmp_path / "go", go, "api/handlers.go", 10) == {"api/handlers_test.go"}
    table = {
        "app/__init__.py": "",
        "app/handlers.py": (
            "class Channel:\n    def _on_open(self, msg):\n        return validate(msg)\n\n\n"
            "def validate(msg):\n    return msg.strip()\n"
        ),
        "app/proto.py": (
            "from app.handlers import Channel\n\n\nclass Protocol:\n"
            "    _table = {'open': Channel._on_open}\n\n"
            "    def __init__(self):\n        self.chan = Channel()\n"
        ),
        "tests/test_proto.py": (
            "from app.proto import Protocol\n\n\ndef test_p():\n    assert Protocol()\n"
        ),
        "tests/test_misc.py": "def test_misc():\n    assert True\n",
    }
    assert _affected(tmp_path / "t", table, "app/handlers.py", 7) == {"tests/test_proto.py"}


def test_closures_factories_jsx_and_nested_decorated_defs_reach_their_tests(tmp_path):
    """A decorator factory's closure, a class built only by `cls(...)` in a classmethod,
    a React component rendered as `<Button />`, and `@app.before_request` over a nested
    `def before_request` in two tests (each guessed onto the other, not `Scaffold`)."""
    closure = {
        "app/__init__.py": "",
        "app/core.py": (
            "class App:\n    def __init__(self):\n        self.rules = {}\n\n"
            "    def route(self, rule):\n        def decorator(f):\n"
            "            self.add(rule, f)\n            return f\n\n        return decorator\n\n"
            "    def add(self, rule, f):\n        self.rules[rule] = f\n"
        ),
        "app/feat.py": (
            "from app.core import App\n\n\ndef build():\n    app = App()\n\n"
            "    @app.route('/')\n    def index():\n        return 'hi'\n\n    return app\n"
        ),
        "tests/test_feat.py": (
            "from app.feat import build\n\n\ndef test_build():\n    assert build().rules\n"
        ),
        "tests/test_misc.py": "def test_misc():\n    assert True\n",
    }
    assert _affected(tmp_path / "c", closure, "app/core.py", 13) == {"tests/test_feat.py"}
    factory = {
        "app/__init__.py": "",
        "app/core.py": (
            "class Bag:\n    def __init__(self, items):\n        self.items = items\n\n"
            "    @classmethod\n    def of(cls, *xs):\n        return cls(list(xs))\n\n"
            "    def __len__(self):\n        return len(self.items)\n"
        ),
        "app/feat.py": "from app.core import Bag\n\n\ndef size():\n    return len(Bag.of(1, 2))\n",
        "tests/test_feat.py": (
            "from app.feat import size\n\n\ndef test_size():\n    assert size() == 2\n"
        ),
        "tests/test_misc.py": "def test_misc():\n    assert True\n",
    }
    assert _affected(tmp_path / "f", factory, "app/core.py", 10) == {"tests/test_feat.py"}
    jsx = {
        "package.json": '{"name":"t","devDependencies":{"jest":"29"}}',
        "src/core/Button.tsx": (
            "export function Button(props: { label: string }) {\n"
            "  return <button>{props.label}</button>;\n}\n\n"
            "export function useCounter(start: number) {\n  return start + 1;\n}\n"
        ),
        "src/feat/Page.tsx": (
            'import { Button, useCounter } from "../core/Button";\n'
            "export function Page() {\n  const n = useCounter(1);\n"
            "  return <div><Button label={String(n)} /></div>;\n}\n"
        ),
        "tests/page.test.tsx": (
            'import { Page } from "../src/feat/Page";\n'
            'test("page", () => { expect(Page()).toBeTruthy(); });\n'
        ),
        "tests/x.test.ts": "test('x', () => expect(1).toBe(1));\n",
    }
    assert _affected(tmp_path / "j", jsx, "src/core/Button.tsx", 2) == {"tests/page.test.tsx"}
    nested = {
        "fw/__init__.py": "from fw.scaffold import Scaffold\n",
        "fw/scaffold.py": (
            "class Scaffold:\n    def __init__(self):\n        self.hooks = []\n\n"
            "    def before_request(self, f):\n        self.hooks.append(f)\n        return f\n"
        ),
        "tests/conftest.py": (
            "import pytest\nimport fw\n\n\n@pytest.fixture\ndef app():\n    return fw.Scaffold()\n"
        ),
        "tests/test_basic.py": (
            "def test_one(app):\n    @app.before_request\n    def before_request():\n"
            "        return 1\n\n    assert app.hooks\n\n\n"
            "def test_two(app):\n    @app.before_request\n    def before_request():\n"
            "        return 2\n\n    assert app.hooks\n"
        ),
    }
    assert "tests/test_basic.py" in _affected(tmp_path / "n", nested, "fw/scaffold.py", 6)


def test_a_change_outside_every_symbol_is_reported(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/m.py": "LIMIT = 3\n\n\ndef f():\n    return LIMIT\n",
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={"pkg/m.py": [(1, 1)]})
    assert res["module_level_changes"] == ["pkg/m.py"]
    res = find_affected_tests(Index(idx), modified_spans={"pkg/m.py": [(5, 5)]})
    assert res["module_level_changes"] == []


def test_jsx_render_chains_and_calls_inside_rust_macros_are_edges(tmp_path):
    """`<Home/>` renders `<Card/>` renders `<Button/>`; `assert_eq!(rcalc::eval::render("1"),
    ...)` calls `render` inside a macro's token tree."""
    jsx = {
        "package.json": '{"name":"rx"}',
        "src/components/Button.tsx": (
            "export function Button({ label }: { label: string }) {\n"
            "  return <button>{label}</button>;\n}\n"
        ),
        "src/components/Card.tsx": (
            "import { Button } from './Button';\nexport function Card() {\n"
            '  return <div><Button label="ok" /></div>;\n}\n'
        ),
        "src/pages/Home.tsx": (
            "import { Card } from '../components/Card';\n"
            "export default function Home() {\n  return <main><Card /></main>;\n}\n"
        ),
        "src/__tests__/Home.test.tsx": (
            "import { render } from '@testing-library/react';\n"
            "import Home from '../pages/Home';\nit('r', () => { render(<Home />); });\n"
        ),
        "src/__tests__/Other.test.tsx": "it('x', () => {});\n",
    }
    got = _affected(tmp_path / "j", jsx, "src/components/Button.tsx", 2)
    assert got == {"src/__tests__/Home.test.tsx"}
    rust = {
        "Cargo.toml": '[package]\nname = "rcalc"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/lib.rs": "pub mod eval;\n",
        "src/eval.rs": "pub fn render(s: &str) -> String {\n    s.to_string()\n}\n",
        "tests/full_path.rs": (
            '#[test]\nfn full() {\n    assert_eq!(rcalc::eval::render("1"), "1");\n}\n'
        ),
        "tests/other_test.rs": "#[test]\nfn nothing() {}\n",
    }
    assert _affected(tmp_path / "r", rust, "src/eval.rs", 2) == {"tests/full_path.rs"}


def test_a_class_call_cycle_and_framework_entry_points_do_not_end_the_walk(tmp_path):
    """`__len__` <-> `_count` calling only each other; a Flask blueprint handler that the
    app factory imports; a Django class view no code builds is reported."""
    cycle = {
        "app/__init__.py": "",
        "app/nodes.py": (
            "class Node:\n    def __init__(self, children=()):\n"
            "        self.children = list(children)\n\n"
            "    def __len__(self):\n        return self._count()\n\n"
            "    def _count(self):\n        return 1 + sum(c.__len__() for c in self.children)\n\n\n"
            "def build():\n    return Node([Node()])\n"
        ),
        "app/api.py": "from app.nodes import build\n\n\ndef size():\n    return len(build())\n",
        "tests/test_api.py": "from app.api import size\n\n\ndef test_s():\n    assert size()\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected(tmp_path / "c", cycle, "app/nodes.py", 9) == {"tests/test_api.py"}
    blueprint = {
        "app/helpers.py": "def greet(n):\n    return 'hi ' + n\n",
        "app/views.py": (
            "from flask import Blueprint\nfrom .helpers import greet\n\n"
            "bp = Blueprint('main', __name__)\n\n\n@bp.route('/hello/<n>')\n"
            "def hello(n):\n    return greet(n)\n"
        ),
        "app/__init__.py": (
            "from flask import Flask\n\n\ndef create_app():\n    app = Flask(__name__)\n"
            "    from . import views\n    app.register_blueprint(views.bp)\n    return app\n"
        ),
        "tests/test_direct.py": (
            "from app import create_app\n\n\ndef test_d():\n"
            "    assert create_app().test_client().get('/hello/x')\n"
        ),
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    idx = _build(tmp_path / "b", "v1", blueprint)
    res = find_affected_tests(Index(idx), modified_spans={"app/helpers.py": [(2, 2)]})
    assert res["affected_tests"] == ["tests/test_direct.py"]
    assert "app/views.py::hello" in res["incomplete_reason"]
    django = {
        "blog/__init__.py": "",
        "blog/services.py": "def summarize(text):\n    return text[:10]\n",
        "blog/views.py": (
            "from django.views.generic import DetailView\nfrom .services import summarize\n\n\n"
            "class PostDetail(DetailView):\n    def get_context_data(self, **kw):\n"
            "        return {'s': summarize(self.object.title)}\n"
        ),
        "blog/urls.py": (
            "from django.urls import path\nfrom . import views\n\n"
            "urlpatterns = [path('p/', views.PostDetail.as_view())]\n"
        ),
        "tests/test_views.py": "def test_v(client):\n    assert client.get('/p/')\n",
    }
    idx = _build(tmp_path / "d", "v1", django)
    res = find_affected_tests(Index(idx), modified_spans={"blog/services.py": [(2, 2)]})
    assert "blog/views.py::PostDetail" in res["incomplete_reason"]


def test_defaults_depends_rust_paths_and_blueprint_packages_reach_their_tests(tmp_path):
    """`def run(x, cb=helper)` and `Depends(helper)` name a function in a signature; axum
    `get(routes::index::handler)` names one by a crate path; a blueprint's routes are
    imported by a package `__init__` that defines nothing."""
    defaults = {
        "pkg/__init__.py": "",
        "pkg/h.py": "def helper(x):\n    return x + 1\n",
        "pkg/use.py": (
            "from fastapi import Depends\nfrom pkg.h import helper\n\n\n"
            "def run(x, cb=helper):\n    return cb(x)\n\n\n"
            "def run2(x: int = Depends(helper)):\n    return x\n"
        ),
        "tests/test_run.py": "from pkg.use import run\n\n\ndef test_r():\n    assert run(1)\n",
        "tests/test_run2.py": "from pkg.use import run2\n\n\ndef test_r():\n    assert run2(1)\n",
        "tests/test_x.py": "def test_x():\n    pass\n",
    }
    assert _affected(tmp_path / "d", defaults, "pkg/h.py", 2) == {
        "tests/test_run.py",
        "tests/test_run2.py",
    }
    axum = {
        "Cargo.toml": '[package]\nname = "ax"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/lib.rs": (
            "pub mod routes;\npub mod util;\nuse axum::{Router, routing::get};\n\n"
            "pub fn app() -> Router {\n"
            '    Router::new().route("/", get(routes::index::handler))\n}\n'
        ),
        "src/routes/mod.rs": "pub mod index;\n",
        "src/routes/index.rs": (
            'use crate::util::greet;\n\npub async fn handler() -> String {\n    greet("x")\n}\n'
        ),
        "src/util.rs": 'pub fn greet(n: &str) -> String {\n    format!("hi {}", n)\n}\n',
        "tests/api.rs": "use ax::app;\n\n#[test]\nfn t() {\n    let _a = app();\n}\n",
        "tests/other.rs": "#[test]\nfn o() {}\n",
    }
    assert _affected(tmp_path / "a", axum, "src/util.rs", 2) == {"tests/api.rs"}
    blueprint = {
        "app/helpers.py": "def title(s):\n    return s.title()\n",
        "app/main/__init__.py": (
            "from flask import Blueprint\n\nbp = Blueprint('main', __name__)\n\n"
            "from app.main import routes\n"
        ),
        "app/main/routes.py": (
            "from app.main import bp\nfrom app.helpers import title\n\n\n"
            "@bp.route('/')\ndef index():\n    return title('hello')\n"
        ),
        "app/__init__.py": (
            "from flask import Flask\n\n\ndef create_app():\n    app = Flask(__name__)\n"
            "    from app.main import bp\n    app.register_blueprint(bp)\n    return app\n"
        ),
        "tests/test_app.py": (
            "from app import create_app\n\n\ndef test_i():\n"
            "    assert create_app().test_client().get('/')\n"
        ),
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected(tmp_path / "b", blueprint, "app/helpers.py", 2) == {"tests/test_app.py"}


def test_a_unit_tested_handler_still_reaches_its_framework_path_tests(tmp_path):
    """A test calling the task directly is no caller that hides `.delay()` users."""
    celery = {
        "app/__init__.py": "",
        "app/celery.py": "from celery import Celery\n\ncelery_app = Celery('a')\n",
        "app/tasks.py": (
            "from app.celery import celery_app\n\n\n@celery_app.task\n"
            "def send_email(to):\n    body = 'hi'\n    return to + body\n"
        ),
        "app/services.py": (
            "from app.tasks import send_email\n\n\ndef signup(u):\n    send_email.delay(u)\n"
        ),
        "tests/test_email.py": "from app.tasks import send_email\n\n\ndef test_e():\n    send_email('a')\n",
        "tests/test_signup.py": "from app.services import signup\n\n\ndef test_s():\n    signup('a')\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected(tmp_path / "c", celery, "app/tasks.py", 6) == {
        "tests/test_email.py",
        "tests/test_signup.py",
    }


def test_a_class_given_to_fastapi_depends_reaches_the_app_tests(tmp_path):
    fastapi = {
        "app/__init__.py": "",
        "app/deps.py": "class Pager:\n    def __init__(self, n: int = 10):\n        self.n = n\n",
        "app/items.py": (
            "from fastapi import APIRouter, Depends\nfrom app.deps import Pager\n\n"
            "router = APIRouter()\n\n\n@router.get('/pages')\n"
            "def pages(p: Pager = Depends()):\n    return p.n\n"
        ),
        "app/main.py": (
            "from fastapi import FastAPI\nfrom app.items import router\n\n"
            "app = FastAPI()\napp.include_router(router)\n"
        ),
        "tests/test_items.py": ("from app.main import app\n\n\ndef test_p():\n    assert app\n"),
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected(tmp_path / "f", fastapi, "app/deps.py", 3) == {"tests/test_items.py"}


def test_a_same_named_rust_function_in_another_module_is_no_use(tmp_path):
    route = (
        "use axum::{{Router, routing::get}};\n\npub fn routes() -> Router {{\n"
        '    Router::new().route("/", get(list))\n}}\n\nasync fn list() -> &\'static str {{\n'
        '    "{0}"\n}}\n'
    )
    axum = {
        "Cargo.toml": '[package]\nname = "ax"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/lib.rs": "pub mod routes;\n",
        "src/routes/mod.rs": "pub mod users;\npub mod items;\n",
        "src/routes/users.rs": route.format("users"),
        "src/routes/items.rs": route.format("items"),
        "tests/users_test.rs": "use ax::routes::users;\n\n#[test]\nfn t() {\n    let _a = users::routes();\n}\n",
        "tests/items_test.rs": "use ax::routes::items;\n\n#[test]\nfn t() {\n    let _a = items::routes();\n}\n",
    }
    assert _affected(tmp_path / "a", axum, "src/routes/users.rs", 8) == {"tests/users_test.rs"}


def test_a_module_level_call_or_instance_reaches_the_importers_tests(tmp_path):
    """`FLAGS = load_flags()` and `client = Client()` at module level leave no edge."""
    files = {
        "app/__init__.py": "",
        "app/config.py": "def load_flags():\n    return {'A': '1'}\n",
        "app/client.py": "class Client:\n    def __init__(self):\n        self.base = 'x'\n",
        "app/db.py": (
            "from app.config import load_flags\nfrom app.client import Client\n\n"
            "FLAGS = load_flags()\nclient = Client()\n\n\ndef flag(n):\n    return FLAGS[n]\n"
        ),
        "app/svc.py": "from app.db import flag\n\n\ndef on(n):\n    return flag(n)\n",
        "tests/test_svc.py": "from app.svc import on\n\n\ndef test_on():\n    assert on('A')\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected_in_checkout(tmp_path / "f", files, "app/config.py", 2) == {"tests/test_svc.py"}
    assert _affected_in_checkout(tmp_path / "c", files, "app/client.py", 3) == {"tests/test_svc.py"}


def test_a_fastapi_annotated_alias_of_a_class_dependency_is_followed(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/deps.py": (
            "from typing import Annotated\nfrom fastapi import Depends\n\n\nclass Pager:\n"
            "    def __init__(self, size: int = 10):\n        self.size = size\n\n\n"
            "PagerDep = Annotated[Pager, Depends()]\n"
        ),
        "app/main.py": (
            "from fastapi import FastAPI\nfrom app.deps import PagerDep\n\napp = FastAPI()\n\n\n"
            "@app.get('/items')\ndef items(p: PagerDep):\n    return p.size\n"
        ),
        "tests/test_items.py": "from app.main import app\n\n\ndef test_i():\n    assert app\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected_in_checkout(tmp_path, files, "app/deps.py", 7) == {"tests/test_items.py"}


def test_a_handler_with_code_callers_still_reaches_its_framework_tests(tmp_path):
    """A Celery task a CLI also calls is still queued by a view, and by whatever else loads it."""
    files = {
        "proj/__init__.py": "",
        "proj/celery.py": "from celery import Celery\n\ncelery = Celery('p')\n",
        "proj/tasks.py": (
            "from proj.celery import celery\n\n\n@celery.task\ndef send_welcome(body):\n"
            "    return body.upper()\n\n\ndef slugify(s):\n    return s.lower()\n"
        ),
        "proj/cli.py": "from proj.tasks import send_welcome\n\n\ndef main():\n    send_welcome('x')\n",
        "proj/views.py": (
            "from proj.tasks import send_welcome\n\n\ndef signup(uid):\n    send_welcome.delay(uid)\n"
        ),
        "proj/m1.py": "from proj.tasks import slugify\n\n\ndef f1(s):\n    return slugify(s)\n",
        "tests/test_cli.py": "from proj.cli import main\n\n\ndef test_c():\n    main()\n",
        "tests/test_api.py": "from proj.views import signup\n\n\ndef test_a():\n    signup(1)\n",
        "tests/test_m1.py": "from proj.m1 import f1\n\n\ndef test_m():\n    f1('A')\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_apart.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected_in_checkout(tmp_path, files, "proj/tasks.py", 6) == {
        "tests/test_cli.py",
        "tests/test_api.py",
        "tests/test_m1.py",
    }


def test_value_uses_through_an_import_alias_are_followed(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/util.py": "def normalize(s):\n    return s.strip()\n",
        "app/svc.py": (
            "from app.util import normalize as norm\n\n\ndef clean(xs):\n"
            "    return list(map(norm, xs))\n"
        ),
        "tests/test_svc.py": "from app.svc import clean\n\n\ndef test_c():\n    assert clean([' a'])\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected_in_checkout(tmp_path, files, "app/util.py", 2) == {"tests/test_svc.py"}


def test_a_registrar_imported_under_an_alias_or_through_a_barrel_still_registers(tmp_path):
    """`from app.items import router as items_router`, and an `api.py` with no defs that
    includes the router into `api_router`: the app factory reads neither original name."""
    items = (
        "from fastapi import APIRouter\n\nrouter = APIRouter()\n\n\n"
        "@router.get('/items')\ndef list_items():\n    return [1]\n"
    )
    test = "from app.main import get_app\n\n\ndef test_i():\n    assert get_app()\n"
    alias = {
        "app/__init__.py": "",
        "app/items.py": items,
        "app/main.py": (
            "from fastapi import FastAPI\nfrom app.items import router as items_router\n\n\n"
            "def get_app():\n    app = FastAPI()\n    app.include_router(items_router)\n    return app\n"
        ),
        "tests/test_api.py": test,
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected_in_checkout(tmp_path / "a", alias, "app/items.py", 8) == {"tests/test_api.py"}
    barrel = dict(alias)
    barrel["app/api.py"] = (
        "from fastapi import APIRouter\nfrom app import items\n\n"
        "api_router = APIRouter()\napi_router.include_router(items.router)\n"
    )
    barrel["app/main.py"] = (
        "from fastapi import FastAPI\nfrom app.api import api_router\n\n\n"
        "def get_app():\n    app = FastAPI()\n    app.include_router(api_router)\n    return app\n"
    )
    assert _affected_in_checkout(tmp_path / "b", barrel, "app/items.py", 8) == {"tests/test_api.py"}


def test_readers_of_a_module_level_value_reach_their_callers_through_a_package(tmp_path):
    """`CONFIG = load()` read by `port()`, which tests reach through `pkg/__init__.py`."""
    files = {
        "pkg/__init__.py": "from .config import port\n",
        "pkg/loader.py": "def load():\n    return {'port': 1}\n",
        "pkg/config.py": (
            "from .loader import load\n\nCONFIG = load()\n\n\ndef port():\n    return CONFIG['port']\n"
        ),
        "tests/test_p.py": "from pkg import port\n\n\ndef test_p():\n    assert port()\n",
        "other.py": "def f():\n    return 1\n",
        "tests/test_other.py": "import other\n\n\ndef test_x():\n    other.f()\n",
    }
    assert _affected_in_checkout(tmp_path, files, "pkg/loader.py", 2) == {"tests/test_p.py"}


def test_a_go_package_var_built_by_the_edited_function_reaches_its_readers_tests(tmp_path):
    files = {
        "go.mod": "module ex\n\ngo 1.21\n",
        "server/client.go": (
            "package server\n\ntype Client struct{ n int }\n\nfunc newClient() *Client {\n"
            "\treturn &Client{n: 1}\n}\n\nvar defaultClient = newClient()\n\n"
            "func Get() int {\n\treturn defaultClient.n\n}\n"
        ),
        "server/client_test.go": (
            'package server\n\nimport "testing"\n\nfunc TestGet(t *testing.T) {\n'
            "\tif Get() != 1 {\n\t\tt.Fatal()\n\t}\n}\n"
        ),
        "other/o.go": "package other\n",
        "other/o_test.go": 'package other\n\nimport "testing"\n\nfunc TestO(t *testing.T) {}\n',
    }
    assert _affected_in_checkout(tmp_path, files, "server/client.go", 6) == {
        "server/client_test.go"
    }


def test_a_class_in_a_dispatch_table_or_a_default_reaches_its_users_tests(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/decoders.py": (
            "class GzipDecoder:\n    def __init__(self):\n        self.level = 6\n\n"
            "    def decode(self, data):\n        return data.upper()\n\n\n"
            'DECODERS = {"gzip": GzipDecoder}\n'
        ),
        "pkg/models.py": (
            "from pkg.decoders import DECODERS\n\n\nclass Response:\n"
            "    def __init__(self, body, enc):\n        self.body = body\n        self.enc = enc\n\n"
            "    def text(self):\n        return DECODERS[self.enc]().decode(self.body)\n"
        ),
        "pkg/retry.py": "class Retry:\n    def __init__(self):\n        self.n = 3\n",
        "pkg/client.py": (
            "from pkg.retry import Retry\n\n\nclass Client:\n"
            "    def __init__(self, retry_cls=Retry):\n        self.retry = retry_cls()\n"
        ),
        "tests/test_models.py": (
            "from pkg.models import Response\n\n\ndef test_t():\n"
            '    assert Response("a", "gzip").text() == "A"\n'
        ),
        "tests/test_client.py": (
            "from pkg.client import Client\n\n\ndef test_c():\n    assert Client().retry.n == 3\n"
        ),
    }
    assert _affected_in_checkout(tmp_path / "a", files, "pkg/decoders.py", 3) == {
        "tests/test_models.py"
    }
    assert _affected_in_checkout(tmp_path / "b", files, "pkg/retry.py", 3) == {
        "tests/test_client.py"
    }


def test_a_method_edit_in_java_or_csharp_is_no_module_level_value(tmp_path):
    util = (
        "namespace Ex.Util;\n\npublic static class Util\n{\n    public static int Foo()\n    {\n"
        "        return 1;\n    }\n\n    public static int Bar()\n    {\n        return 2;\n    }\n}\n"
    )
    files = {"Src/Util.cs": util}
    for cls, fn in (("A", "Foo"), ("B", "Bar")):
        files[f"Src/{cls}.cs"] = (
            f"using Ex.Util;\nnamespace Ex.{cls};\n\npublic class {cls}\n{{\n"
            f"    public int {cls}M()\n    {{\n        return Util.{fn}() + 1;\n    }}\n}}\n"
        )
        files[f"Tests/{cls}Tests.cs"] = (
            f"using Ex.{cls};\nusing Xunit;\nnamespace Tests;\n\npublic class {cls}Tests\n{{\n"
            f"    [Fact]\n    public void T{cls}()\n    {{\n        new {cls}().{cls}M();\n    }}\n}}\n"
        )
    assert _affected_in_checkout(tmp_path, files, "Src/Util.cs", 7) == {"Tests/ATests.cs"}


def test_a_value_held_in_a_class_body_reaches_the_class_and_its_readers(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/fmt.py": "def lower(s):\n    return s.lower()\n",
        "app/reg.py": (
            "from app.fmt import lower\n\n\nclass Registry:\n"
            '    fmts = {"lower": lower}\n\n'
            "    def apply(self, k, s):\n        return self.fmts[k](s)\n"
        ),
        "app/ser.py": (
            'class UserSerializer:\n    def __init__(self, obj):\n        self.data = {"id": obj}\n'
        ),
        "app/views.py": (
            "from app.ser import UserSerializer\n\n\nclass UserView:\n"
            "    serializer_class = UserSerializer\n\n"
            "    def get(self, obj):\n        return self.serializer_class(obj).data\n"
        ),
        "tests/test_reg.py": (
            "from app.reg import Registry\n\n\ndef test_r():\n"
            '    assert Registry().apply("lower", "A") == "a"\n'
        ),
        "tests/test_view.py": (
            "from app.views import UserView\n\n\ndef test_v():\n"
            '    assert UserView().get(1) == {"id": 1}\n'
        ),
    }
    assert _affected_in_checkout(tmp_path / "a", files, "app/fmt.py", 2) == {"tests/test_reg.py"}
    assert _affected_in_checkout(tmp_path / "b", files, "app/ser.py", 3) == {"tests/test_view.py"}


def test_a_java_static_table_reaches_the_static_methods_that_read_it(tmp_path):
    files = {
        "src/main/java/app/Fmt.java": (
            "package app;\n\npublic class Fmt {\n    public static String lower(String s) {\n"
            "        return s.toLowerCase();\n    }\n}\n"
        ),
        "src/main/java/app/Registry.java": (
            "package app;\n\nimport java.util.Map;\nimport java.util.function.Function;\n\n"
            "public class Registry {\n"
            "    private static final Map<String, Function<String, String>> FMTS = Map.of(\n"
            '        "lower", Fmt::lower\n    );\n\n'
            "    public static String apply(String k, String s) {\n"
            "        return FMTS.get(k).apply(s);\n    }\n}\n"
        ),
        "src/test/java/app/RegistryTest.java": (
            "package app;\n\nimport org.junit.jupiter.api.Test;\n\nclass RegistryTest {\n"
            '    @Test\n    void applies() {\n        Registry.apply("lower", "A");\n    }\n}\n'
        ),
    }
    got = _affected_in_checkout(tmp_path, files, "src/main/java/app/Fmt.java", 5)
    assert got == {"src/test/java/app/RegistryTest.java"}


def test_kotlin_function_references_are_value_uses(tmp_path):
    files = {
        "src/main/kotlin/app/Util.kt": (
            "package app\n\nfun transform(x: Int): Int {\n    return x * 2\n}\n"
        ),
        "src/main/kotlin/app/Svc.kt": (
            "package app\n\nclass Svc {\n    fun doubled(xs: List<Int>): List<Int> {\n"
            "        return xs.map(::transform)\n    }\n}\n"
        ),
        "src/test/kotlin/app/SvcTest.kt": (
            "package app\n\nimport kotlin.test.Test\n\nclass SvcTest {\n    @Test\n"
            "    fun d() {\n        Svc().doubled(listOf(1))\n    }\n}\n"
        ),
    }
    got = _affected_in_checkout(tmp_path, files, "src/main/kotlin/app/Util.kt", 4)
    assert got == {"src/test/kotlin/app/SvcTest.kt"}


def test_a_docstring_example_is_no_module_level_use(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/client.py": 'class Client:\n    def __init__(self, base=""):\n        self.base = base\n',
        "app/headers.py": (
            '"""Header helpers.\n\nUsage:\n\nclient = Client(base="x")\n"""\n'
            "from app.client import Client  # noqa: F401\n\n\n"
            "def norm(h):\n    return h.lower()\n"
        ),
        "tests/test_headers.py": (
            'from app.headers import norm\n\n\ndef test_n():\n    assert norm("A") == "a"\n'
        ),
    }
    assert _affected_in_checkout(tmp_path, files, "app/client.py", 3) == set()


def test_kotlin_functions_and_docstrings_are_no_module_code(tmp_path):
    from repo2graph.graphdiff import _module_code, _source

    (tmp_path / "Util.kt").write_text(
        "package app\n\nprivate fun transform(x: Int): Int {\n    return x * 2\n}\n\n"
        "val limit = load()\n",
        encoding="utf8",
    )
    (tmp_path / "doc.py").write_text(
        '"""Usage:\n\nclient = Client()\n"""\nLIMIT = load()\n', encoding="utf8"
    )
    _source.cache_clear()
    kotlin = _module_code(tmp_path, "Util.kt")
    assert "transform" not in kotlin
    assert "val limit = load()" in kotlin
    python = _module_code(tmp_path, "doc.py")
    assert "Client()" not in python
    assert "LIMIT = load()" in python


def test_a_class_window_that_starts_at_a_method_has_no_class_level_code():
    from repo2graph.graphdiff import _class_level_code

    window = "\n    def handle(\n        self,\n        request,\n    ):\n        return request.stream\n"
    assert _class_level_code(window, "a.py") == ("", ())
    head = 'class Registry:\n    fmts = {\n        "lower": lower,\n    }\n\n    def apply(self, k):\n        return self.fmts[k]\n'
    code, _ = _class_level_code(head, "a.py")
    assert '"lower": lower,' in code
    assert "return self.fmts[k]" not in code


def test_a_function_given_to_a_method_decorator_reaches_the_method_tests(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/utils.py": (
            "def cache_key(x):\n    return str(x)\n\n\ndef is_transient(e):\n"
            "    return isinstance(e, OSError)\n\n\ndef cached(key):\n    return lambda f: f\n\n\n"
            "def retry(**kw):\n    return lambda f: f\n"
        ),
        "app/service.py": (
            "from app.utils import cache_key, cached, is_transient, retry\n\n\nclass Service:\n"
            "    @cached(key=cache_key)\n    def fetch(self, x):\n        return x\n\n"
            "    @retry(\n        retry=is_transient,\n        tries=5,\n    )\n"
            "    def call(self):\n        return 1\n"
        ),
        "tests/test_service.py": (
            "from app.service import Service\n\n\ndef test_f():\n    assert Service().fetch(1) == 1\n"
        ),
    }
    for line in (2, 6):
        got = _affected_in_checkout(tmp_path / str(line), files, "app/utils.py", line)
        assert got == {"tests/test_service.py"}


def test_a_typed_ts_field_and_a_multiline_java_signature_are_told_apart():
    from repo2graph.graphdiff import _brace_method

    assert _brace_method("private fmts: Record<string, (s: string) => string> = {") is None
    assert _brace_method("private val typed: Map<String, (String) -> String> = mapOf(") is None
    assert _brace_method("public static List<String> process(") == "process"
    assert _brace_method("public int Foo() {") == "Foo"
    assert _brace_method("static int add(int a, int b = 2) {") == "add"
    assert _brace_method("private static final Map<String, Fn> FMTS = Map.of(") is None


def test_a_kotlin_function_used_from_another_package_folder_is_followed(tmp_path):
    files = {
        "src/main/kotlin/util/Fmt.kt": (
            "package util\n\nfun logIt(s: String): String {\n    return s\n}\n"
        ),
        "src/main/kotlin/app/Service.kt": (
            "package app\n\nimport util.logIt\n\nclass Service {\n"
            "    fun mapAll(items: List<String>): List<String> {\n"
            "        return items.map(::logIt)\n    }\n}\n"
        ),
        "src/test/kotlin/app/MapAllTest.kt": (
            "package app\n\nimport kotlin.test.Test\n\nclass MapAllTest {\n    @Test\n"
            '    fun m() {\n        Service().mapAll(listOf("a"))\n    }\n}\n'
        ),
    }
    got = _affected_in_checkout(tmp_path, files, "src/main/kotlin/util/Fmt.kt", 4)
    assert got == {"src/test/kotlin/app/MapAllTest.kt"}


def test_a_fastapi_router_imported_relatively_reaches_the_app_client_tests(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/deps.py": "def slugify(s):\n    return s.lower()\n",
        "app/routers/__init__.py": "",
        "app/routers/users.py": (
            "from fastapi import APIRouter\n\nfrom ..deps import slugify\n\n"
            'router = APIRouter()\n\n\n@router.get("/u/{name}")\n'
            "def get_user(name):\n    return slugify(name)\n"
        ),
        "app/main.py": (
            "from fastapi import FastAPI\n\nfrom .routers import users\n\napp = FastAPI()\n"
            "app.include_router(users.router)\n"
        ),
        "tests/test_users.py": (
            "from fastapi.testclient import TestClient\n\nfrom app.main import app\n\n"
            "client = TestClient(app)\n\n\ndef test_u():\n"
            '    assert client.get("/u/A").json() == "a"\n'
        ),
    }
    assert "tests/test_users.py" in _affected_in_checkout(tmp_path, files, "app/deps.py", 2)


def test_a_kotlin_function_named_like_a_property_used_elsewhere_stays_precise(tmp_path):
    files = {
        "app/src/main/java/com/acme/util/Format.kt": (
            'package com.acme.util\n\nfun price(x: Int): String {\n    return "$" + x\n}\n'
        ),
        "app/src/main/java/com/acme/cart/Checkout.kt": (
            "package com.acme.cart\n\nimport com.acme.util.price\n\nclass Checkout {\n"
            "    fun labels(xs: List<Int>): List<String> {\n        return xs.map(::price)\n"
            "    }\n}\n"
        ),
        "app/src/test/java/com/acme/cart/CheckoutTest.kt": (
            "package com.acme.cart\n\nimport kotlin.test.Test\n\nclass CheckoutTest {\n"
            "    @Test\n    fun t() {\n        Checkout().labels(listOf(1))\n    }\n}\n"
        ),
    }
    for i in range(3):
        files[f"app/src/main/java/com/acme/feat{i}/Screen{i}.kt"] = (
            f"package com.acme.feat{i}\n\nimport com.acme.BuildConfig\n\nclass Screen{i} {{\n"
            "    fun render(item: Item): String {\n        return show(1, item.price)\n    }\n}\n"
        )
        files[f"app/src/test/java/com/acme/feat{i}/Screen{i}Test.kt"] = (
            f"package com.acme.feat{i}\n\nimport kotlin.test.Test\n\nclass Screen{i}Test {{\n"
            f"    @Test\n    fun t() {{\n        Screen{i}().render(Item())\n    }}\n}}\n"
        )
    got = _affected_in_checkout(tmp_path, files, "app/src/main/java/com/acme/util/Format.kt", 4)
    assert got == {"app/src/test/java/com/acme/cart/CheckoutTest.kt"}


@pytest.mark.parametrize(
    ("util", "svc", "test", "edited"),
    [
        (  # Kotlin expression body: `fun squares(xs) = xs.map(::square)`
            (
                "src/main/kotlin/app/Box.kt",
                "package app\n\nfun square(x: Int): Int {\n    return x * x\n}\n\n"
                "fun squares(xs: List<Int>): List<Int> = xs.map(::square)\n",
            ),
            None,
            (
                "src/test/kotlin/app/SqTest.kt",
                "package app\n\nimport kotlin.test.Test\n\nclass SqTest {\n    @Test\n"
                "    fun s() {\n        squares(listOf(2))\n    }\n}\n",
            ),
            "src/main/kotlin/app/Box.kt",
        ),
        (  # Swift one-line body: `{ return xs.map(inc) }`
            ("Sources/Lib/Util.swift", "public func inc(_ x: Int) -> Int {\n    return x + 1\n}\n"),
            (
                "Sources/Lib/Svc.swift",
                "public struct Svc {\n    public init() {}\n"
                "    public func a(_ xs: [Int]) -> [Int] { return xs.map(inc) }\n}\n",
            ),
            (
                "Tests/LibTests/SvcTests.swift",
                "import XCTest\n@testable import Lib\n\nfinal class SvcTests: XCTestCase {\n"
                "    func testA() { XCTAssertEqual(Svc().a([1]), [2]) }\n}\n",
            ),
            "Sources/Lib/Util.swift",
        ),
    ],
)
def test_a_function_reference_in_a_one_line_body_is_a_value_use(tmp_path, util, svc, test, edited):
    files = dict([util, test] + ([svc] if svc else []))
    line = 4 if edited.endswith(".kt") else 2
    assert test[0] in _affected_in_checkout(tmp_path, files, edited, line)


@pytest.mark.parametrize(
    ("lang_files", "edited", "line", "want"),
    [
        (  # Rust turbofish: `util::ident::<i32>(x)`
            {
                "Cargo.toml": '[package]\nname = "rs3"\nversion = "0.1.0"\n',
                "src/lib.rs": "pub mod util;\npub mod api;\n",
                "src/util.rs": "pub fn ident<T>(x: T) -> T {\n    x\n}\n",
                "src/api.rs": (
                    "use crate::util;\n\npub fn handle(x: i32) -> i32 {\n"
                    "    util::ident::<i32>(x)\n}\n"
                ),
                "tests/api_it.rs": (
                    "use rs3::api::handle;\n\n#[test]\nfn t1() {\n    assert_eq!(handle(1), 1);\n}\n"
                ),
            },
            "src/util.rs",
            2,
            "tests/api_it.rs",
        ),
        (  # Go explicit instantiation: `util.Generic[int](x)`
            {
                "go.mod": "module example.com/g\n\ngo 1.21\n",
                "util/util.go": "package util\n\nfunc Generic[T any](x T) T {\n\treturn x\n}\n",
                "svc/svc.go": (
                    'package svc\n\nimport "example.com/g/util"\n\n'
                    "func Run(x int) int {\n\treturn util.Generic[int](x)\n}\n"
                ),
                "svc/svc_test.go": (
                    'package svc\n\nimport "testing"\n\n'
                    "func TestRun(t *testing.T) {\n\tif Run(1) != 1 {\n\t\tt.Fatal()\n\t}\n}\n"
                ),
            },
            "util/util.go",
            4,
            "svc/svc_test.go",
        ),
    ],
)
def test_a_call_with_explicit_type_arguments_is_a_call(tmp_path, lang_files, edited, line, want):
    assert want in _affected_in_checkout(tmp_path, lang_files, edited, line)


_RUST_CRATE = {"Cargo.toml": '[package]\nname = "geo"\nversion = "0.1.0"\n'}


@pytest.mark.parametrize(
    ("files", "edited", "line", "want"),
    [
        (  # a test named like the method: `.scaled(2)` is never the free fn `scaled`
            {
                **_RUST_CRATE,
                "src/lib.rs": "pub mod rect;\npub mod rect_impl;\n",
                "src/rect.rs": "pub struct Rect {\n    pub w: i32,\n}\n",
                "src/rect_impl.rs": (
                    "use crate::rect::Rect;\n\nimpl Rect {\n"
                    "    pub fn square(w: i32) -> Rect {\n        Rect { w }\n    }\n"
                    "    pub fn scaled(&self, k: i32) -> Rect {\n        let r = Self::square(self.w * k);\n"
                    "        r\n    }\n}\n"
                ),
                "tests/scale.rs": (
                    "use geo::rect::Rect;\n\n#[test]\nfn scaled() {\n"
                    "    assert_eq!(Rect::square(1).scaled(2).w, 2);\n}\n"
                ),
            },
            "src/rect_impl.rs",
            9,
            "tests/scale.rs",
        ),
        (  # `super::fm(x)`: the parent module, not a base class
            {
                **_RUST_CRATE,
                "src/lib.rs": "pub mod m;\n",
                "src/m/mod.rs": "pub mod inner;\n\npub fn fm(x: i32) -> i32 {\n    x + 9\n}\n",
                "src/m/inner.rs": "pub fn use_all(x: i32) -> i32 {\n    super::fm(x)\n}\n",
                "tests/t.rs": "#[test]\nfn t() {\n    assert!(geo::m::inner::use_all(1) > 0);\n}\n",
            },
            "src/m/mod.rs",
            4,
            "tests/t.rs",
        ),
        (  # `impl Add for Point` in another file: `a + b` leaves no call edge
            {
                **_RUST_CRATE,
                "src/lib.rs": "pub mod point;\npub mod ops;\n",
                "src/point.rs": (
                    "pub struct Point {\n    pub x: i32,\n}\n\nimpl Point {\n"
                    "    pub fn new(x: i32) -> Point {\n        Point { x }\n    }\n}\n"
                ),
                "src/ops.rs": (
                    "use crate::point::Point;\nuse std::ops::Add;\n\nimpl Add for Point {\n"
                    "    type Output = Point;\n    fn add(self, o: Point) -> Point {\n"
                    "        Point::new(self.x + o.x)\n    }\n}\n"
                ),
                "tests/integ.rs": (
                    "use geo::point::Point;\n\n#[test]\nfn sums() {\n"
                    "    assert_eq!((Point::new(1) + Point::new(2)).x, 3);\n}\n"
                ),
            },
            "src/ops.rs",
            7,
            "tests/integ.rs",
        ),
        (  # a jest manual mock stands in for its sibling module
            {
                "package.json": '{"name": "app", "devDependencies": {"jest": "^29"}}\n',
                "src/api.js": "export function load() {\n  return fetch('/x');\n}\n",
                "src/__mocks__/api.js": "export function load() {\n  return {fake: 1};\n}\n",
                "src/profile.js": (
                    "import { load } from './api';\n\nexport function profile() {\n  return load();\n}\n"
                ),
                "src/__tests__/profile.test.js": (
                    "import { profile } from '../profile';\njest.mock('../api');\n\n"
                    "test('p', () => { expect(profile()).toEqual({fake: 1}); });\n"
                ),
            },
            "src/__mocks__/api.js",
            2,
            "src/__tests__/profile.test.js",
        ),
        (  # a one-letter Kotlin function reference
            {
                "src/main/kotlin/app/Box.kt": (
                    "package app\n\nfun g(x: Int): Int {\n    return x * x\n}\n\n"
                    "fun f(xs: List<Int>): List<Int> = xs.map(::g)\n"
                ),
                "src/test/kotlin/app/FTest.kt": (
                    "package app\n\nimport kotlin.test.Test\n\nclass FTest {\n    @Test\n"
                    "    fun s() {\n        f(listOf(2))\n    }\n}\n"
                ),
            },
            "src/main/kotlin/app/Box.kt",
            4,
            "src/test/kotlin/app/FTest.kt",
        ),
    ],
)
def test_rust_paths_trait_impls_jest_mocks_and_short_kotlin_refs_reach_tests(
    tmp_path, files, edited, line, want
):
    assert want in _affected_in_checkout(tmp_path, files, edited, line)


@pytest.mark.parametrize(
    ("files", "edited", "line", "want"),
    [
        (  # a module-level instance runs its constructor at import
            {
                "app/__init__.py": "",
                "app/conf.py": (
                    "class Conf:\n    def __init__(self):\n        self.port = 80 + offset()\n\n"
                    "    def get_port(self):\n        return self.port\n\n\n"
                    "def offset():\n    return 0\n\n\nCONF = Conf()\n"
                ),
                "app/server.py": (
                    "from app.conf import CONF\n\n\ndef server_port():\n    return CONF.get_port()\n"
                ),
                "tests/test_server.py": (
                    "from app.server import server_port\n\n\ndef test_p():\n    assert server_port()\n"
                ),
            },
            "app/conf.py",
            10,
            "tests/test_server.py",
        ),
        (  # a Java singleton held in a static field
            {
                "src/main/java/com/ex/Conf.java": (
                    "package com.ex;\n\npublic class Conf {\n"
                    "    public static final Conf INSTANCE = new Conf();\n    private final int port;\n\n"
                    "    private Conf() {\n        this.port = 80 + offset();\n    }\n\n"
                    "    private static int offset() {\n        return 0;\n    }\n\n"
                    "    public int port() {\n        return port;\n    }\n}\n"
                ),
                "src/test/java/com/ex/ConfTest.java": (
                    "package com.ex;\n\nimport org.junit.jupiter.api.Test;\n\nclass ConfTest {\n"
                    "    @Test void p() { Conf.INSTANCE.port(); }\n}\n"
                ),
            },
            "src/main/java/com/ex/Conf.java",
            12,
            "src/test/java/com/ex/ConfTest.java",
        ),
        (  # a Java record's compact constructor
            {
                "src/main/java/com/ex/Temp.java": (
                    "package com.ex;\n\npublic record Temp(double c) {\n    public Temp {\n"
                    "        if (c < -273.15) {\n            throw new IllegalArgumentException();\n"
                    "        }\n    }\n}\n"
                ),
                "src/main/java/com/ex/Thermo.java": (
                    "package com.ex;\n\npublic class Thermo {\n"
                    "    public static Temp read(double v) {\n        return new Temp(v);\n    }\n}\n"
                ),
                "src/test/java/com/ex/ThermoTest.java": (
                    "package com.ex;\n\nimport org.junit.jupiter.api.Test;\n\nclass ThermoTest {\n"
                    "    @Test void r() { Thermo.read(1); }\n}\n"
                ),
            },
            "src/main/java/com/ex/Temp.java",
            5,
            "src/test/java/com/ex/ThermoTest.java",
        ),
        (  # a TS interface edit reaches a component typed by it
            {
                "package.json": '{"name": "app", "devDependencies": {"jest": "^29"}}\n',
                "src/types.ts": "export interface User {\n  id: number;\n  name: string;\n}\n",
                "src/Card.tsx": (
                    "import { User } from './types';\n\n"
                    "export function Card(props: { user: User }) {\n  return props.user.name;\n}\n"
                ),
                "src/__tests__/Card.test.tsx": (
                    "import { Card } from '../Card';\n\n"
                    "test('c', () => { expect(Card({ user: { id: 1, name: 'a' } })).toBe('a'); });\n"
                ),
            },
            "src/types.ts",
            3,
            "src/__tests__/Card.test.tsx",
        ),
        (  # a jest snapshot belongs to its test file
            {
                "package.json": '{"name": "app", "devDependencies": {"jest": "^29"}}\n',
                "src/a.js": "export const a = () => 1;\n",
                "src/__tests__/a.test.js": "import { a } from '../a';\ntest('a', () => { expect(a()).toMatchSnapshot(); });\n",
                "src/__tests__/__snapshots__/a.test.js.snap": "// Jest Snapshot v1\n\nexports[`a 1`] = `1`;\n",
            },
            "src/__tests__/__snapshots__/a.test.js.snap",
            3,
            "src/__tests__/a.test.js",
        ),
    ],
)
def test_load_time_instances_records_type_edits_and_snapshots_reach_tests(
    tmp_path, files, edited, line, want
):
    assert want in _affected_in_checkout(tmp_path, files, edited, line)


def test_a_java_call_on_a_library_type_is_no_call_of_a_repo_method(tmp_path):
    files = {
        "src/main/java/com/ex/Rec2.java": (
            "package com.ex;\n\npublic record Rec2(int a) {\n    public static Rec2 of(int a) {\n"
            "        return new Rec2(a);\n    }\n}\n"
        ),
        "src/test/java/com/ex/ListTest.java": (
            "package com.ex;\n\nimport java.util.List;\nimport org.junit.jupiter.api.Test;\n\n"
            "class ListTest {\n    @Test void l() { List.of(1, 2); }\n}\n"
        ),
    }
    assert "src/test/java/com/ex/ListTest.java" not in _affected_in_checkout(
        tmp_path, files, "src/main/java/com/ex/Rec2.java", 5
    )


@pytest.mark.parametrize(
    ("files", "edited", "line", "want"),
    [
        (  # Java `X.class` in a test: a mock or a Spring bean lookup of the edited class
            {
                "src/main/java/com/ex/Repo.java": (
                    "package com.ex;\n\npublic class Repo {\n  public int load() {\n"
                    "    return 5;\n  }\n}\n"
                ),
                "src/test/java/com/ex/RepoMockTest.java": (
                    "package com.ex;\n\nimport static org.mockito.Mockito.mock;\n\n"
                    "class RepoMockTest {\n  void t() {\n    Object r = mock(Repo.class);\n  }\n}\n"
                ),
            },
            "src/main/java/com/ex/Repo.java",
            5,
            "src/test/java/com/ex/RepoMockTest.java",
        ),
        (  # Kotlin `X::class`
            {
                "src/main/kotlin/com/ex/Greeter.kt": (
                    "package com.ex\n\nclass Greeter {\n    fun greet(n: String): String {\n"
                    '        return "hi $n"\n    }\n}\n'
                ),
                "src/test/kotlin/com/ex/GreeterTest.kt": (
                    "package com.ex\n\nimport org.mockito.Mockito.mock\n\nclass GreeterTest {\n"
                    "    fun greets() {\n        val g = mock(Greeter::class.java)\n    }\n}\n"
                ),
            },
            "src/main/kotlin/com/ex/Greeter.kt",
            5,
            "src/test/kotlin/com/ex/GreeterTest.kt",
        ),
        (  # C# `typeof(X)`
            {
                "App/Greeter.cs": (
                    "namespace App\n{\n    public class Greeter\n    {\n"
                    "        public string Greet(string n)\n        {\n"
                    '            return "hi " + n;\n        }\n    }\n}\n'
                ),
                "App.Tests/GreeterTests.cs": (
                    "using Xunit;\nusing App;\n\nnamespace App.Tests\n{\n    public class TypeofTests\n"
                    "    {\n        [Fact]\n        public void Resolves()\n        {\n"
                    "            var t = typeof(Greeter);\n        }\n    }\n}\n"
                ),
            },
            "App/Greeter.cs",
            7,
            "App.Tests/GreeterTests.cs",
        ),
        (  # an RSpec spec that names the Ruby class (`create(:author)` builds it)
            {
                "Gemfile": "source 'https://rubygems.org'\n",
                "app/models/author.rb": (
                    "class Author < ApplicationRecord\n  has_many :posts\n\n  def display\n"
                    '    "by #{name}"\n  end\nend\n'
                ),
                "spec/models/author_spec.rb": (
                    'require "rails_helper"\n\nRSpec.describe Author do\n  it "posts" do\n'
                    "    a = create(:author)\n    expect(a.posts.first).to be_nil\n  end\nend\n"
                ),
            },
            "app/models/author.rb",
            5,
            "spec/models/author_spec.rb",
        ),
    ],
)
def test_a_test_naming_the_edited_class_is_selected(tmp_path, files, edited, line, want):
    assert want in _affected_in_checkout(tmp_path, files, edited, line)


DJANGO = {
    "manage.py": 'import os\nos.environ.setdefault("DJANGO_SETTINGS_MODULE", "site_cfg.settings")\n',
    "site_cfg/__init__.py": "",
    "site_cfg/urls.py": (
        "from django.urls import include, path\n\n"
        'urlpatterns = [path("shop/", include("shop.urls"))]\n'
    ),
    "shop/__init__.py": "",
    "shop/views.py": (
        "from django.http import HttpResponse\nfrom django.views import View\n\n\n"
        'def item_list(request):\n    return HttpResponse("list")\n\n\n'
        'class ItemDetail(View):\n    def get(self, request, pk):\n        return HttpResponse("d")\n'
    ),
    "shop/urls.py": (
        "from django.urls import path\nfrom . import views\n\nurlpatterns = [\n"
        '    path("", views.item_list, name="item-list"),\n'
        '    path("<int:pk>/", views.ItemDetail.as_view(), name="item-detail"),\n]\n'
    ),
    "shop/management/__init__.py": "",
    "shop/management/commands/__init__.py": "",
    "shop/management/commands/restock.py": (
        "from django.core.management.base import BaseCommand\n\n\nclass Command(BaseCommand):\n"
        '    def handle(self, *a, **k):\n        self.stdout.write("ok")\n'
    ),
    "shop/tests/__init__.py": "",
    "shop/tests/test_list.py": (
        "from django.test import TestCase\nfrom django.urls import reverse\n\n\nclass L(TestCase):\n"
        '    def test_list(self):\n        self.client.get(reverse("item-list"))\n'
    ),
    "shop/tests/test_views.py": (
        "from django.test import TestCase\n\n\nclass V(TestCase):\n"
        '    def test_list(self):\n        self.client.get("/shop/")\n'
    ),
    "shop/tests/test_cmd.py": (
        "from django.core.management import call_command\nfrom django.test import TestCase\n\n\n"
        'class C(TestCase):\n    def test_restock(self):\n        call_command("restock")\n'
    ),
}


@pytest.mark.parametrize(
    ("edited", "line", "want"),
    [
        ("shop/views.py", 6, "shop/tests/test_list.py"),  # reverse("item-list")
        ("shop/management/commands/restock.py", 6, "shop/tests/test_cmd.py"),  # call_command
    ],
)
def test_django_reverse_and_call_command_reach_their_tests(tmp_path, edited, line, want):
    assert want in _affected_in_checkout(tmp_path, DJANGO, edited, line)


def test_a_django_url_prefix_reaches_a_test_client_path_with_framework_edges(tmp_path):
    idx = _build(tmp_path, "v1", DJANGO, "--framework-edges")
    res = find_affected_tests(
        Index(idx), modified_spans={"shop/views.py": [(6, 6)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert "shop/tests/test_views.py" in res["affected_tests"]


def test_an_ambiguous_jvm_call_keeps_only_candidates_its_package_can_see(tmp_path):
    files = {
        f"src/main/kotlin/{p}/{c}.kt": (
            f"package {p}\n\nclass {c} {{\n    fun run(x: Int): Int {{\n        return x\n    }}\n}}\n"
        )
        for p, c in (("a", "A"), ("b", "B"))
    }
    files["src/test/kotlin/a/ATest.kt"] = (
        "package a\n\nimport org.junit.jupiter.api.Test\n\nclass ATest {\n    @Test\n"
        "    fun t() {\n        val a = A()\n        a.run(1)\n    }\n}\n"
    )
    assert "src/test/kotlin/a/ATest.kt" not in _affected_in_checkout(
        tmp_path, files, "src/main/kotlin/b/B.kt", 5
    )
    assert "src/test/kotlin/a/ATest.kt" in _affected_in_checkout(
        tmp_path / "a", files, "src/main/kotlin/a/A.kt", 5
    )


def test_the_jvm_package_filter_keeps_a_base_class_method_a_subclass_inherits(tmp_path):
    fun = "    fun run(x: Int): Int {\n        return x\n    }\n"
    files = {
        "src/main/kotlin/c/Base.kt": "package c\n\nopen class Base {\n" + fun + "}\n",
        "src/main/kotlin/a/A.kt": "package a\n\nimport c.Base\n\nclass A : Base()\n",
        "src/main/kotlin/a/Other.kt": "package a\n\nclass Other {\n" + fun + "}\n",
        "src/test/kotlin/a/ATest.kt": (
            "package a\n\nclass ATest {\n    fun t(a: A) {\n        a.run(1)\n    }\n}\n"
        ),
    }
    assert "src/test/kotlin/a/ATest.kt" in _affected_in_checkout(
        tmp_path, files, "src/main/kotlin/c/Base.kt", 5
    )


def test_a_python_test_prefixed_method_in_source_is_no_inline_test(tmp_path):
    # Flask's `Flask.test_client`: pytest collects nothing outside its `python_files`.
    files = {
        "pkg/__init__.py": "",
        "pkg/app.py": "class App:\n    def test_client(self):\n        return 1\n",
        "tests/test_app.py": (
            "from pkg.app import App\n\n\ndef test_c():\n    assert App().test_client() == 1\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={"pkg/app.py": [(3, 3)]})
    assert res["affected_tests"] == ["tests/test_app.py"]
    assert not res["truncated"], res["incomplete_reason"]


@pytest.mark.parametrize(
    ("files", "edited", "line", "want"),
    [
        (  # Spring: the class `@RequestMapping` prefix joined to the method's `@GetMapping`
            {
                "src/main/java/com/ex/web/PayController.java": (
                    'package com.ex.web;\n\n@RestController\n@RequestMapping("/api")\n'
                    'public class PayController {\n    @GetMapping("/pay/{id}")\n'
                    '    public String pay() {\n        return "ok";\n    }\n}\n'
                ),
                "src/test/java/com/ex/web/PayControllerIT.java": (
                    "package com.ex.web;\n\nclass PayControllerIT {\n    void pays() {\n"
                    '        rest.getForObject("/api/pay/1", String.class);\n    }\n}\n'
                ),
            },
            "src/main/java/com/ex/web/PayController.java",
            8,
            "src/test/java/com/ex/web/PayControllerIT.java",
        ),
        (  # Laravel: `routes/web.php` names the controller method
            {
                "composer.json": "{}\n",
                "app/Http/Controllers/CartController.php": (
                    "<?php\n\nnamespace App\\Http\\Controllers;\n\nclass CartController\n{\n"
                    "    public function show(int $id)\n    {\n        return $id;\n    }\n}\n"
                ),
                "routes/web.php": (
                    "<?php\n\nuse App\\Http\\Controllers\\CartController;\n\n"
                    "Route::get('/cart/{id}', [CartController::class, 'show']);\n"
                ),
                "tests/Feature/CartTest.php": (
                    "<?php\n\nclass CartTest extends TestCase\n{\n"
                    "    public function test_show(): void\n    {\n"
                    "        $this->get('/cart/1')->assertOk();\n    }\n}\n"
                ),
            },
            "app/Http/Controllers/CartController.php",
            9,
            "tests/Feature/CartTest.php",
        ),
    ],
)
def test_a_spring_or_laravel_route_reaches_the_tests_requesting_it(
    tmp_path, files, edited, line, want
):
    assert want in _affected_in_checkout(tmp_path, files, edited, line)


_SLUG = {
    "src/utils/fmt.ts": "export function slug(s: string) {\n  return s.toLowerCase();\n}\n",
    "src/__tests__/slug.test.ts": (
        "import { slug } from '@/utils/fmt';\nit('s', () => { expect(slug('A')).toBe('a'); });\n"
    ),
}
_AT_SRC = '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}}\n'


@pytest.mark.parametrize(
    "configs",
    [
        {  # Vite's template: a solution tsconfig whose references hold the paths
            "tsconfig.json": '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}\n',
            "tsconfig.app.json": _AT_SRC,
        },
        {"tsconfig.json": '{"extends": "./tsconfig.base.json"}\n', "tsconfig.base.json": _AT_SRC},
        {"tsconfig.base.json": _AT_SRC},  # Nx: no root tsconfig.json at all
    ],
)
def test_tsconfig_paths_are_read_through_references_extends_and_a_base_config(tmp_path, configs):
    idx = _build(tmp_path, "v1", {**_SLUG, **configs})
    res = find_affected_tests(Index(idx), modified_spans={"src/utils/fmt.ts": [(2, 2)]})
    assert res["affected_tests"] == ["src/__tests__/slug.test.ts"]
    assert not res["truncated"], res["incomplete_reason"]  # resolved, not guessed by suffix


def test_an_import_through_an_unresolved_bundler_alias_is_matched_and_flagged(tmp_path):
    files = {
        "src/utils/fmt.ts": _SLUG["src/utils/fmt.ts"],
        "vite.config.ts": "export default { resolve: { alias: { '~': '/src' } } };\n",
        "tests/slug.test.ts": (
            "import { slug } from '~/utils/fmt';\nit('s', () => { expect(slug('A')).toBe('a'); });\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx),
        modified_spans={"src/utils/fmt.ts": [(2, 2)]},
        repo_path=tmp_path / "v1" / "repo",
    )
    assert "tests/slug.test.ts" in res["affected_tests"]
    assert res["truncated"] and "~/utils/fmt" in res["incomplete_reason"]


_CALC = {
    "src/main/java/com/acme/calc/Calc.java": (
        "package com.acme.calc;\n\npublic class Calc {\n  public int add(int a, int b) {\n"
        "    return a + b;\n  }\n}\n"
    ),
    "src/test/java/com/acme/calc/CalcTest.java": (
        "package com.acme.calc;\n\nclass CalcTest {\n  void t() {\n    new Calc().add(1, 2);\n  }\n}\n"
    ),
}


@pytest.mark.parametrize(
    ("decl", "selected"),
    [
        ("List<String> xs", False),  # a JDK collection's `add` is no call of `Calc.add`
        ("Object xs", True),  # every class extends Object: it may be anything
    ],
)
def test_a_call_on_a_receiver_declared_with_a_library_type_binds_no_repo_method(
    tmp_path, decl, selected
):
    files = {
        **_CALC,
        "src/main/java/com/acme/repo/MemRepo.java": (
            f"package com.acme.repo;\n\nimport java.util.List;\n\npublic class MemRepo {{\n"
            f"  private final {decl} = null;\n  public void save(String s) {{\n    xs.add(s);\n  }}\n}}\n"
        ),
        "src/test/java/com/acme/repo/MemRepoTest.java": (
            "package com.acme.repo;\n\nclass MemRepoTest {\n  void t() {\n"
            '    new MemRepo().save("a");\n  }\n}\n'
        ),
    }
    got = _affected(tmp_path, files, "src/main/java/com/acme/calc/Calc.java", 5)
    assert "src/test/java/com/acme/calc/CalcTest.java" in got
    assert ("src/test/java/com/acme/repo/MemRepoTest.java" in got) is selected


def test_a_go_interface_declaration_is_no_module_level_use_of_its_implementation(tmp_path):
    files = {
        "go.mod": "module ex.com/y\n\ngo 1.21\n",
        "shape/shape.go": "package shape\n\ntype Shape interface{ Area() float64 }\n",
        "shape/sq.go": (
            "package shape\n\ntype Sq struct{ S float64 }\n\nfunc (q Sq) Area() float64 {\n"
            "\treturn q.S * q.S\n}\n"
        ),
        "shape/total.go": (
            "package shape\n\nfunc Total(ss []Shape) float64 {\n\tt := 0.0\n"
            "\tfor _, s := range ss {\n\t\tt += s.Area()\n\t}\n\treturn t\n}\n"
        ),
        "shape/sq_test.go": (
            'package shape\n\nimport "testing"\n\nfunc TestSq(t *testing.T) {\n'
            "\tif Total([]Shape{Sq{2}}) != 4 {\n\t\tt.Fatal()\n\t}\n}\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={"shape/sq.go": [(6, 6)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert res["affected_tests"] == ["shape/sq_test.go"]
    assert not res["truncated"], res["incomplete_reason"]


def test_a_rust_doc_test_marks_the_selection_incomplete(tmp_path):
    files = {
        "Cargo.toml": '[package]\nname = "mylib"\nversion = "0.1.0"\n',
        "src/lib.rs": (
            "/// Adds.\n///\n/// ```\n/// assert_eq!(mylib::add(1, 2), 3);\n/// ```\n"
            "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(Index(idx), modified_spans={"src/lib.rs": [(7, 7)]})
    assert res["truncated"] and "src/lib.rs::add" in res["incomplete_reason"]


_ATTR_CASES = {
    "py": (
        {
            "pkg/__init__.py": "",
            "pkg/cfg.py": "class Cfg:\n    MAX = 3\n",
            "pkg/use.py": "from pkg.cfg import Cfg\n\n\ndef cap():\n    return Cfg.MAX * 2\n",
            "tests/test_use.py": "from pkg.use import cap\n\n\ndef test_cap():\n    cap()\n",
        },
        "pkg/cfg.py",
        2,
        "tests/test_use.py",
    ),
    "java": (
        {
            "src/main/java/com/acme/c/Cfg.java": (
                "package com.acme.c;\n\npublic class Cfg {\n  public static final int MAX = 3;\n}\n"
            ),
            "src/main/java/com/acme/u/Use.java": (
                "package com.acme.u;\n\nimport com.acme.c.Cfg;\n\npublic class Use {\n"
                "  public static int cap() {\n    return Cfg.MAX * 2;\n  }\n}\n"
            ),
            "src/test/java/com/acme/u/UseTest.java": (
                "package com.acme.u;\n\nclass UseTest {\n  void t() {\n    Use.cap();\n  }\n}\n"
            ),
        },
        "src/main/java/com/acme/c/Cfg.java",
        4,
        "UseTest",
    ),
    "tsenum": (
        {
            "src/color.ts": "export enum Color {\n  Red = 1,\n}\n",
            "src/use.ts": (
                "import { Color } from './color';\nexport function red() {\n  return Color.Red;\n}\n"
            ),
            "src/use.test.ts": "import { red } from './use';\ntest('c', () => { red(); });\n",
        },
        "src/color.ts",
        2,
        "use.test",
    ),
}


@pytest.mark.parametrize("case", sorted(_ATTR_CASES))
def test_an_edited_class_attribute_reaches_the_functions_reading_it(tmp_path, case):
    files, edited, line, want = _ATTR_CASES[case]
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={edited: [(line, line)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert any(want in t for t in res["affected_tests"]), res


_MREF_JAVA = {
    "src/main/java/a/Mapper.java": (
        "package a;\npublic class Mapper {\n    public String toDto(int x) {\n"
        '        return "d" + x;\n    }\n}\n'
    ),
    "src/main/java/a/Svc.java": (
        "package a;\nimport java.util.*;\nimport java.util.stream.*;\npublic class Svc {\n"
        "    private final Mapper mapper;\n    public Svc(Mapper m) {\n        this.mapper = m;\n    }\n"
        "    public List<String> list(List<Integer> xs) {\n"
        "        return xs.stream().map(this.mapper::toDto).collect(Collectors.toList());\n    }\n}\n"
    ),
    "src/test/java/a/SvcTest.java": (
        "package a;\nimport java.util.*;\nclass SvcTest {\n    void t() {\n"
        "        new Svc(null).list(List.of(1));\n    }\n}\n"
    ),
}
_MREF_TS = {
    "package.json": "{}\n",
    "src/m.ts": "export class Mapper {\n  toDto(x: number) {\n    return 'd' + x;\n  }\n}\n",
    "src/svc.ts": (
        "import type { Mapper } from './m';\nexport class Svc {\n"
        "  constructor(private mapper: Mapper) {}\n  list(xs: number[]) {\n"
        "    return xs.map(this.mapper.toDto);\n  }\n}\n"
    ),
    "src/svc.test.ts": (
        "import { Svc } from './svc';\nit('s', () => { new Svc({} as any).list([1]); });\n"
    ),
}


@pytest.mark.parametrize(
    ("files", "edited", "want"),
    [
        (_MREF_JAVA, "src/main/java/a/Mapper.java", "SvcTest"),
        (_MREF_TS, "src/m.ts", "svc.test"),
    ],
)
def test_a_method_passed_through_a_typed_receiver_reaches_its_tests(tmp_path, files, edited, want):
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={edited: [(3, 4)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert any(want in t for t in res["affected_tests"]), res


def test_a_kotlin_primary_constructor_is_no_framework_base(tmp_path):
    files = {
        "src/main/kotlin/a/S.kt": (
            "package a\nclass Plain(val r: Int) {\n    fun g(): Int {\n        return r\n    }\n}\n"
        ),
        "src/test/kotlin/a/STest.kt": (
            "package a\nclass STest {\n    fun t() {\n        Plain(1).g()\n    }\n}\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx),
        modified_spans={"src/main/kotlin/a/S.kt": [(2, 2)]},
        repo_path=tmp_path / "v1" / "repo",
    )
    assert res["affected_tests"] == ["src/test/kotlin/a/STest.kt"]
    assert not res["truncated"], res["incomplete_reason"]


def test_an_alias_import_matches_only_files_of_its_own_monorepo_package(tmp_path):
    files = {"package.json": '{"private": true}\n'}
    for p in ("p0", "p1"):
        files[f"packages/{p}/package.json"] = f'{{"name": "{p}"}}\n'
        files[f"packages/{p}/src/utils.ts"] = f"export function u{p[1]}() {{\n  return 0;\n}}\n"
        files[f"packages/{p}/tests/t.test.ts"] = (
            f"import {{ u{p[1]} }} from '~/utils';\ntest('t', () => {{ u{p[1]}(); }});\n"
        )
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx),
        modified_spans={"packages/p0/src/utils.ts": [(2, 2)]},
        repo_path=tmp_path / "v1" / "repo",
    )
    assert res["affected_tests"] == ["packages/p0/tests/t.test.ts"]


def test_a_go_interface_edit_reaches_the_code_using_the_type(tmp_path):
    files = {
        "go.mod": "module ex.com/gi\n\ngo 1.21\n",
        "st/st.go": (
            "package st\n\ntype Store interface {\n\tGet() int\n\tPut(v int)\n}\n\n"
            "type Mem struct{}\n\nfunc (Mem) Get() int {\n\treturn 1\n}\n"
        ),
        "st/st_test.go": (
            'package st\n\nimport "testing"\n\nfunc TestMem(t *testing.T) {\n'
            "\tvar s Store = Mem{}\n\t_ = s\n}\n"
        ),
        "app/app.go": (
            'package app\n\nimport "ex.com/gi/st"\n\nfunc Use(s st.Store) int {\n\treturn s.Get()\n}\n'
        ),
        "app/app_test.go": (
            'package app\n\nimport (\n\t"testing"\n\n\t"ex.com/gi/st"\n)\n\n'
            "func TestUse(t *testing.T) {\n\tUse(st.Mem{})\n}\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx), modified_spans={"st/st.go": [(5, 5)]}, repo_path=tmp_path / "v1" / "repo"
    )
    assert {"app/app_test.go", "st/st_test.go"} <= set(res["affected_tests"]), res


def test_a_module_loaded_by_name_through_importlib_reaches_the_loader_tests(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/plugins/__init__.py": "",
        "app/plugins/csv_out.py": "def render(rows):\n    return rows\n",
        "app/loader.py": (
            "import importlib\n\n\ndef load_csv():\n"
            '    mod = importlib.import_module("app.plugins.csv_out")\n    return mod.render\n'
        ),
        "tests/test_loader.py": (
            "from app.loader import load_csv\n\n\ndef test_load():\n    load_csv()([])\n"
        ),
    }
    idx = _build(tmp_path, "v1", files)
    res = find_affected_tests(
        Index(idx),
        modified_spans={"app/plugins/csv_out.py": [(2, 2)]},
        repo_path=tmp_path / "v1" / "repo",
    )
    assert "tests/test_loader.py" in res["affected_tests"], res


@pytest.mark.parametrize("depth", [1500, 3000])  # past the walkers' limit, then json's
def test_deeply_nested_config_json_does_not_crash(tmp_path, depth):
    nest = "[" * depth + "]" * depth
    (tmp_path / "package.json").write_text(f'{{"jest": {nest}, "exports": {nest}}}', "utf-8")
    (tmp_path / "tsconfig.json").write_text(nest, "utf-8")

    assert isinstance(imports.repo_context(tmp_path), dict)
    jest = runner_config._load_json(tmp_path, "package.json").get("jest")
    assert list(runner_config._strings(jest)) == []
    config = runner_config._JsConfig("package.json", tmp_path)
    assert config.values("rootDir")[0] == []
    for _, data in imports.package_manifests(tmp_path, ["package.json"]):
        assert imports._entry_targets("", data["exports"]) == []
