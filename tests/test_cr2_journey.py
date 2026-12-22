"""First-time-user journey findings JR-1..JR-5."""

import errno
import json
import subprocess
import sys

import pytest

from repo2graph.cli import main
from repo2graph.cli_common import _emit
from repo2graph.events import shell_arg
from repo2graph.explain import format_explain_edge, format_explain_node


def _repo(root):
    for name in ("a", "b", "c"):
        (root / name).mkdir(parents=True)
        (root / name / f"{name}.py").write_text(f"def f_{name}():\n    return 1\n")
    return root


def _files(out):
    lines = (out / "agent" / "nodes.jsonl").read_text(encoding="utf8").splitlines()
    return sorted(n["path"] for n in map(json.loads, lines) if n["id"].startswith("file:"))


@pytest.mark.parametrize(
    "flags, kept",
    [
        (["--include", "a/**", "--include", "b/**"], ["a/a.py", "b/b.py"]),
        (["--exclude", "a/**", "--exclude", "b/**"], ["c/c.py"]),
    ],
)
def test_repeated_list_flags_accumulate(tmp_path, flags, kept):
    repo, out = _repo(tmp_path / "repo"), tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out), *flags]) == 0
    assert _files(out) == kept


@pytest.mark.parametrize("code", [errno.EPIPE, errno.EINVAL])
def test_emit_treats_closed_pipe_as_success(monkeypatch, code):
    class Closed:
        encoding = "utf-8"

        def write(self, text):
            raise OSError(code, "closed")

        def close(self):
            pass

    monkeypatch.setattr(sys, "stdout", Closed())
    with pytest.raises(SystemExit) as exc:
        _emit("x")
    assert exc.value.code == 0


@pytest.mark.parametrize("extra", [[], ["--full"]])
def test_demo_into_closed_pipe_is_quiet(extra):
    proc = subprocess.Popen(
        [sys.executable, "-m", "repo2graph", "demo", *extra],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    proc.stdout.readline()
    proc.stdout.close()
    err = proc.stderr.read().decode("utf8", "replace")
    assert proc.wait(timeout=120) == 0, err
    assert "Traceback" not in err and "Errno" not in err and "could not write" not in err


def test_follow_up_commands_quote_paths_with_spaces(tmp_path):
    missing = tmp_path / "sp dir" / "idx"
    with pytest.raises(SystemExit) as exc:
        main(["query", "x", "-o", str(missing)])
    assert f"-o {shell_arg(missing)}`" in str(exc.value)
    assert shell_arg(missing) != str(missing)


@pytest.mark.parametrize(
    "argv",
    [
        ["query", "f_a", "-o", "{out}"],
        ["map", "-o", "{out}"],
        ["explain", "node", "f_a", "-o", "{out}"],
        ["diff", "{out}", "{out}"],
    ],
)
def test_corrupt_index_names_the_rebuild_command(tmp_path, argv):
    repo, out = _repo(tmp_path / "repo"), tmp_path / "out"
    assert main(["build", str(repo), "-o", str(out)]) == 0
    (out / "agent" / "nodes.jsonl").write_text("garbage\n")
    with pytest.raises(SystemExit) as exc:
        main([a.format(out=out) for a in argv])
    assert f"repo2graph build <repo> -o {shell_arg(out)}`" in str(exc.value)


def test_explain_file_nodes_print_the_path_alone():
    node = {"path": "a/a.py", "type": "File", "name": "a.py"}
    edge = format_explain_edge(
        {"found": True, "src": "s", "dst": "d", "edges": [], "src_node": node, "dst_node": node}
    )
    assert "?" not in edge and "Source location:      a/a.py\n" in edge
    text = format_explain_node(
        {
            "found": True,
            "node_id": "file:a/a.py",
            "node": node,
            "in_degree": 0,
            "out_degree": 0,
            "in_edges": [],
            "out_edges": [],
            "chunks": [],
        }
    )
    assert "  Location:   a/a.py\n" in text
