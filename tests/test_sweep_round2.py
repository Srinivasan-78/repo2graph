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
