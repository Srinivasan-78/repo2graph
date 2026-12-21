"""Second sweep: each case was reproduced against the previous code and failed.

Affected tests: a short list with `truncated` false makes CI skip a test that
covers the change. Retrieval and MCP: what the docs promise about budgets,
pages and secret rules.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from repo2graph import security
from repo2graph.cli import main
from repo2graph.query import Index

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _write(root: Path, files: dict[str, str | None]) -> None:
    for rel, text in files.items():
        p = root / rel
        if text is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8", newline="\n")


def _affected(
    tmp_path: Path,
    base: dict[str, str | None],
    new: dict[str, str | None],
    *build_args: str,
    sub: str = "",
) -> dict:
    """Commit `base` then `new`, build the index of `sub`, select against HEAD~1."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b")
    _git(repo, "config", "user.name", "a")
    _write(repo, base)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _write(repo, new)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "new")
    root, out = repo / sub if sub else repo, tmp_path / "idx"
    assert main(["build", str(root), "-o", str(out), "--formats", "jsonl", *build_args]) == 0
    json_out = tmp_path / "affected.json"
    argv = ["diff", "--base-commit", "HEAD~1", "--affected-tests", "--format", "json"]
    argv += ["-r", str(root), "-o", str(out)]
    from contextlib import redirect_stdout
    from io import StringIO

    buf = StringIO()
    with redirect_stdout(buf):
        main(argv)
    json_out.write_text(buf.getvalue(), encoding="utf8")
    return json.loads(buf.getvalue())


LIB = {
    "pkg/__init__.py": "",
    "pkg/consts.py": "TIMEOUT = 5\n",
    "pkg/lib.py": "from pkg.consts import TIMEOUT\n\n\ndef f():\n    return TIMEOUT\n",
    "tests/test_lib.py": "from pkg.lib import f\n\n\ndef test_f():\n    assert f() == 5\n",
}


def test_a_changed_constant_selects_the_tests_of_its_importers(tmp_path):
    res = _affected(tmp_path, LIB, {"pkg/consts.py": "TIMEOUT = 6\n"})
    assert "tests/test_lib.py" in res["affected_tests"]


def test_a_constant_beside_a_function_reaches_its_importers(tmp_path):
    """The file has a symbol, so a span outside it used to seed that symbol alone."""
    base = {
        "pkg/__init__.py": "",
        "pkg/cfg.py": "RATE = 2\n\n\ndef unrelated():\n    return 0\n",
        "pkg/calc.py": "from pkg.cfg import RATE\n\n\ndef g(x):\n    return x * RATE\n",
        "tests/test_calc.py": "from pkg.calc import g\n\n\ndef test_g():\n    assert g(1) == 2\n",
    }
    new = {"pkg/cfg.py": base["pkg/cfg.py"].replace("RATE = 2", "RATE = 3")}
    assert "tests/test_calc.py" in _affected(tmp_path, base, new)["affected_tests"]


def test_a_changed_data_file_marks_the_selection_incomplete(tmp_path):
    base = {**LIB, "pkg/data.json": '{"a": 1}\n'}
    res = _affected(tmp_path, base, {"pkg/data.json": '{"a": 2}\n'})
    assert res["truncated"] and "pkg/data.json" in res["incomplete_reason"]


def test_test_data_is_not_handed_to_the_runner_as_a_test(tmp_path):
    base = {**LIB, "tests/data/expected.json": "[1]\n"}
    res = _affected(tmp_path, base, {"tests/data/expected.json": "[2]\n"})
    assert "tests/data/expected.json" not in res["affected_tests"]
    assert res["truncated"]


def test_deleting_the_line_above_a_def_marks_that_def_changed(tmp_path):
    body = (
        "import functools\n\n\nclass C:\n    def f(self):\n        return 1\n"
        "    @functools.lru_cache\n    def g(self):\n        return 2\n"
    )
    base = {
        "pkg/__init__.py": "",
        "pkg/c.py": body,
        "pkg/api.py": "from pkg.c import C\n\n\ndef use():\n    return C().g()\n",
        "tests/test_api.py": "from pkg.api import use\n\n\ndef test_use():\n    assert use() == 2\n",
    }
    new = {"pkg/c.py": body.replace("    @functools.lru_cache\n", "")}
    res = _affected(tmp_path, base, new)
    assert "pkg/c.py::C.g" in res["modified_symbols"]
    assert "tests/test_api.py" in res["affected_tests"]


def test_a_reached_conftest_hook_marks_the_selection_incomplete(tmp_path):
    conftest = (
        "import pytest\n\n\n@pytest.fixture\ndef val():\n    return 1\n\n\n"
        "def pytest_collection_modifyitems(items):\n    return None\n"
    )
    base = {
        "tests/__init__.py": "",
        "tests/conftest.py": conftest,
        "tests/test_v.py": "def test_v(val):\n    assert val == 1\n",
        "tests/test_w.py": "def test_w():\n    assert True\n",
    }
    new = {
        "tests/conftest.py": conftest.replace("return 1", "return 2").replace(
            "return None", "items[:] = items[:1]"
        )
    }
    res = _affected(tmp_path, base, new, "--framework-edges")
    assert res["truncated"] and "pytest_collection_modifyitems" in res["incomplete_reason"]


def test_an_index_of_a_subdirectory_selects_from_git_paths(tmp_path):
    base = {
        "svc/pkg/__init__.py": "",
        "svc/pkg/lib.py": "def f():\n    return 1\n",
        "svc/tests/test_lib.py": "from pkg.lib import f\n\n\ndef test_f():\n    assert f() == 1\n",
    }
    res = _affected(tmp_path, base, {"svc/pkg/lib.py": "def f():\n    return 2\n"}, sub="svc")
    assert res["affected_tests"] == ["tests/test_lib.py"] and not res["truncated"]


def test_a_prefix_with_a_leading_space_is_not_its_trimmed_sibling(tmp_path):
    base = {
        " svc/pkg/__init__.py": "",
        " svc/pkg/lib.py": "def f():\n    return 1\n",
        " svc/tests/test_lib.py": "from pkg.lib import f\n\n\ndef test_f():\n    assert f() == 1\n",
        "svc/pkg/lib.py": "def f():\n    return 1\n",
    }
    res = _affected(tmp_path, base, {"svc/pkg/lib.py": "def f():\n    return 2\n"}, sub=" svc")
    assert res["truncated"], res


def test_an_outside_change_does_not_hide_behind_its_inside_twin(tmp_path):
    base = {
        "pkg/lib.py": "def f():\n    return 1\n",
        "svc/pkg/__init__.py": "",
        "svc/pkg/lib.py": "def f():\n    return 1\n",
        "svc/tests/test_lib.py": "from pkg.lib import f\n\n\ndef test_f():\n    assert f() == 1\n",
    }
    new = {"pkg/lib.py": "def f():\n    return 2\n", "svc/pkg/lib.py": "def f():\n    return 2\n"}
    res = _affected(tmp_path, base, new, sub="svc")
    assert res["truncated"] and "../pkg/lib.py" in res["incomplete_reason"]


def test_the_step_summary_stays_off_a_parsed_stdout(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b")
    _git(repo, "config", "user.name", "a")
    _write(repo, LIB)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _write(repo, {"pkg/lib.py": LIB["pkg/lib.py"].replace("return TIMEOUT", "return TIMEOUT + 0")})
    _git(repo, "commit", "-qam", "new")
    out = tmp_path / "idx"
    assert main(["build", str(repo), "-o", str(out), "--formats", "jsonl"]) == 0
    r = subprocess.run(
        [sys.executable, "-m", "repo2graph", "diff", "--base-commit", "HEAD~1", "--affected-tests",
         "--github-step-summary", "--format", "json", "-r", str(repo), "-o", str(out)],
        capture_output=True, text=True, encoding="utf8", cwd=Path(__file__).parent.parent,
    )  # fmt: skip
    assert json.loads(r.stdout)["affected_tests"] == ["tests/test_lib.py"]
    assert "Semantic PR Blast Radius" in r.stderr


# --- retrieval


def test_both_halves_of_a_key_split_across_chunks_are_redacted():
    begin, end = "-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----"
    body = "\n".join("MIIEowIBAAKCAQEAx" + "A" * 47 for _ in range(5))
    for half in (f"def f():\n    x = 1\n{begin}\n{body}\n", f"{body}\n{end}\n    return 2\n"):
        spans = security._pem_spans(half)
        shown = half
        for a, b in reversed(spans):
            shown = shown[:a] + shown[b:]
        assert "MIIEow" not in shown, half
        assert "x = 1" in shown or "return 2" in shown


def test_a_page_brings_neighbours_only_of_its_own_seeds(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_sweep_query import _index

    files = {
        "pkg/__init__.py": "",
        "pkg/a.py": (
            "from pkg.h import helper_a\n\n\n"
            "def alpha_handler(x):\n    '''handler alpha'''\n    return helper_a(x)\n"
        ),
        # Too long for the page: it opens the next one, and so must its callees.
        "pkg/b.py": "from pkg.h import helper_b\n\n\ndef beta_handler(x):\n    '''handler beta'''\n"
        + "    x = x + 1\n" * 120
        + "    return helper_b(x)\n",
        "pkg/h.py": "def helper_a(x):\n    return x\n\n\ndef helper_b(x):\n    return x\n",
    }
    page = Index(_index(tmp_path, "pg", files)).pack_context(
        "handler", k=2, budget_chars=600, seed_offset=0
    )
    assert [c["name"] for c in page["seeds"]] == ["alpha_handler"]
    assert [c["why"] for c in page["neighbors"]] == ["CALLS out of alpha_handler"]


def test_token_budget_advice_names_the_token_flag(big_index):
    from repo2graph.config import render

    pack = Index(big_index).pack_context("inbound request handler dispatch", budget_tokens=1500)
    text = render(pack)
    assert "--budget-tokens" in text and "larger `--budget`" not in text


# --- MCP


@pytest.fixture
def vault_index(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent))
    from conftest import build_mini_index

    repo = tmp_path / "src"
    (repo / "vault").mkdir(parents=True)
    (repo / "vault" / "tokens.py").write_text(
        "def load_token():\n    return 'internal-signing-material'\n"
    )
    (repo / "app.py").write_text(
        "from vault.tokens import load_token\n\n\ndef main():\n    return load_token()\n"
    )
    out = tmp_path / "idx"
    build_mini_index(repo, out)
    common = importlib.import_module("repo2graph.mcp.common")
    saved = dict(common.SECRET_RULES)
    common.SECRET_RULES["dirs"] = ["vault"]  # what `mcp --secret-dir vault` sets
    yield out
    common.SECRET_RULES.clear()
    common.SECRET_RULES.update(saved)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("repo_read", {"path": "vault/tokens.py", "start_line": 1, "end_line": 2}),
        ("repo_find_symbol", {"name": "load_token"}),
        ("repo_neighbours", {"node_id": "sym:vault/tokens.py::load_token"}),
        ("repo_blast_radius", {"node_id": "sym:vault/tokens.py::load_token"}),
        ("repo_neighbours", {"node_id": "sym:app.py::main"}),
        ("repo_map", {}),
    ],
)
def test_server_secret_rules_reach_every_tool(vault_index, tool, args):
    from repo2graph.mcp.server import run_tool

    reply = str(run_tool(vault_index, None, tool, args))
    assert "internal-signing-material" not in reply
    if tool == "repo_map":
        assert "vault/tokens.py" not in reply
    else:
        assert "sym:vault/tokens.py" not in reply or "refuses" in reply


def test_a_bare_edge_type_string_narrows_the_walk(mini_index):
    from repo2graph.mcp.retrieval import _clean_edge_types

    assert _clean_edge_types("CALLS") == (frozenset({"CALLS"}), "")
    types, note = _clean_edge_types(["CALLS", "BOGUS"])
    assert types == frozenset({"CALLS"}) and "BOGUS" in note


def test_a_commonjs_require_links_a_jest_test_to_its_module(tmp_path):
    base = {
        "src/math.js": "function add(a, b) {\n  return a + b;\n}\nmodule.exports = { add };\n",
        "src/math.test.js": (
            "const { add } = require('./math');\n\n"
            "test('adds', () => {\n  expect(add(1, 2)).toBe(3);\n});\n"
        ),
    }
    new = {"src/math.js": base["src/math.js"].replace("a + b", "b + a")}
    assert "src/math.test.js" in _affected(tmp_path, base, new)["affected_tests"]


def test_only_a_bare_require_is_an_import():
    from repo2graph.parse import parse_source

    src = b"const a = require('./m');\nconst b = registry.require('./x');\n"
    assert parse_source(src, "javascript", "a.js").imports == ["require('./m')"]


# --- review of the sweep's own fixes


_KEY_LINE = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7AAAAAAAAAAAA"


@pytest.mark.parametrize(
    "half",
    [
        # The END half, its last body line short (`AbCd==`, a PGP `=AbCd` checksum).
        f"x = 1\n{_KEY_LINE}\n{_KEY_LINE}\nAbCd==\n-----END RSA PRIVATE KEY-----\n",
        f"x = 1\n{_KEY_LINE}\n=AbCd\n-----END PGP PRIVATE KEY BLOCK-----\n",
        # The BEGIN half, headers and a blank line before the body.
        f"-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2\n\n{_KEY_LINE}\n",
        "-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n"
        f"DEK-Info: AES-128-CBC,ABCDEF\n\n{_KEY_LINE}\n{_KEY_LINE}\n",
    ],
)
def test_a_split_key_half_with_headers_or_a_short_line_is_redacted(half):
    shown = half
    for a, b in reversed(security._pem_spans(half)):
        shown = shown[:a] + shown[b:]
    assert "MIIEvQ" not in shown and "AbCd" not in shown


@pytest.mark.parametrize(
    "unit",
    ["-----END PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----"],
)
def test_many_markers_on_one_line_stay_linear(unit):
    import time

    def cost(n: int) -> float:
        body = ("A" * 64 + "\n") * n
        # ENDs after a body each walk back over it; BEGINs with no body each
        # scanned to the end of their shared line.
        text = body + unit * n if "END" in unit else unit * n + "\nnot a key\n"
        # CPU time, best of 3: wall time under a loaded xdist run is noise.
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            security._pem_spans(text)
            best = min(best, time.process_time() - t0)
        return best

    cost(500)  # warm the regexes
    small, big = cost(4000), cost(32000)
    # 8x the input: linear is about 8x the time, the quadratic regression about 60x.
    assert big < max(small, 0.02) * 24, (small, big)


def test_a_new_test_file_the_index_lacks_is_still_selected(tmp_path):
    from repo2graph.graphdiff import find_affected_tests

    files = {"pkg/__init__.py": "", "pkg/m.py": "def f():\n    return 1\n"}
    repo = tmp_path / "repo"
    _write(repo, files)
    out = tmp_path / "idx"
    assert main(["build", str(repo), "-o", str(out), "--formats", "jsonl"]) == 0
    res = find_affected_tests(out, modified_spans={"tests/test_new.py": [(1, 5)]})
    assert res["affected_tests"] == ["tests/test_new.py"]


def test_deleting_a_functions_last_lines_selects_its_tests(tmp_path):
    base = {
        "pkg/__init__.py": "",
        "pkg/m.py": "def f():\n    x = 1\n    y = 2\n    return x\n\n\ndef g():\n    return 2\n",
        "pkg/user.py": "from pkg.m import g\n\n\ndef use():\n    return g()\n",
        "tests/test_f.py": "from pkg.m import f\n\n\ndef test_f():\n    assert f() == 1\n",
        "tests/test_use.py": "from pkg.user import use\n\n\ndef test_u():\n    assert use() == 2\n",
    }
    # The function's last line: without columns the gap may be module code, so
    # this over-selects; it must never miss f's own tests.
    new = {"pkg/m.py": base["pkg/m.py"].replace("    return x\n", "")}
    res = _affected(tmp_path, base, new)
    assert "tests/test_f.py" in res["affected_tests"]


def test_a_module_line_deleted_between_adjacent_defs_is_module_level(tmp_path):
    base = {
        "pkg/__init__.py": "",
        "pkg/m.py": "X = 0\ndef f():\n    return 0\nX = 2\ndef g():\n    return 0\n",
        "pkg/user.py": "from pkg.m import X\n\n\ndef use():\n    return X\n",
        "tests/test_use.py": "from pkg.user import use\n\n\ndef test_u():\n    assert use() == 2\n",
    }
    new = {"pkg/m.py": base["pkg/m.py"].replace("X = 2\n", "")}
    assert "tests/test_use.py" in _affected(tmp_path, base, new)["affected_tests"]


def test_an_indented_module_line_deleted_before_a_def_is_module_level(tmp_path):
    base = {
        "pkg/__init__.py": "",
        "pkg/m.py": (
            # No blank lines: the gap's far edge is g's def line.
            "X = 0\ndef f():\n    return X\nif True:\n    pass\n    X = 2\ndef g():\n    return 0\n"
        ),
        "pkg/user.py": "from pkg.m import f\n\n\ndef use():\n    return f()\n",
        "tests/test_use.py": "from pkg.user import use\n\n\ndef test_u():\n    assert use() == 2\n",
    }
    new = {"pkg/m.py": base["pkg/m.py"].replace("    X = 2\n", "")}
    assert "tests/test_use.py" in _affected(tmp_path, base, new)["affected_tests"]


def test_deleting_a_column_zero_line_after_a_function_stays_module_level(tmp_path):
    base = {
        "src/m.js": "function f() {\n  return 1;\n}\nconst X = 2;\n\nfunction g() {\n  return X;\n}\n"
        "module.exports = { f, g };\n",
        "src/user.js": "const { g } = require('./m');\nfunction use() {\n  return g();\n}\n"
        "module.exports = { use };\n",
        "src/user.test.js": "const { use } = require('./user');\ntest('u', () => {\n"
        "  expect(use()).toBe(2);\n});\n",
    }
    new = {"src/m.js": base["src/m.js"].replace("const X = 2;\n", "")}
    assert "src/user.test.js" in _affected(tmp_path, base, new)["affected_tests"]


def test_no_budget_keeps_whole_classes_and_a_budget_counts_them(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_sweep_query import _index

    from repo2graph.query import MAX_CONTAINER_CHARS

    methods = "".join(
        f"    def ledger_step_{i}(self):\n        return {i}\n\n"
        for i in range(MAX_CONTAINER_CHARS // 40)
    )
    files = {"pkg/__init__.py": "", "pkg/big.py": f"class Ledger:\n{methods}"}
    idx = Index(_index(tmp_path, "big", files))
    whole = idx.pack_context("ledger step", budget_chars=0)
    assert any(c.get("name") == "Ledger" for c in whole["chunks"])
    cut = idx.pack_context("ledger step", budget_chars=4000)
    if not any(c.get("name") == "Ledger" for c in cut["chunks"]):
        assert cut["omitted_chunk_count"] > 0


def test_a_git_that_cannot_locate_the_repo_raises_value_error(monkeypatch):
    from repo2graph import graphdiff

    class Done:
        returncode = 0
        stdout = b""
        stderr = b""

    def run(argv, **kw):  # type: ignore[no-untyped-def]
        if "rev-parse" in argv:
            raise subprocess.TimeoutExpired(argv, 1)
        return Done()

    monkeypatch.setattr(graphdiff.subprocess, "run", run)
    with pytest.raises(ValueError, match="locate"):
        graphdiff.get_git_diff_spans("HEAD~1", ".")


def test_an_end_marker_with_no_body_keeps_the_code_before_it():
    text = 'keep = 7; marker = "-----END RSA PRIVATE KEY-----"\n'
    # A marker that is a whole string literal names the format and hides no key.
    assert security._pem_spans(text) == []
    body = "keep = 7\nMIIEowIBAAKCAQEA0Z3VS5JJcds3xfn/ygWyF8PbnGy0AHB7MhgHcTz6sE2I2yPB\n"
    text = body + "-----END RSA PRIVATE KEY-----\n"
    assert security._pem_spans(text)[0][0] > 0
