"""Regressions from the first-time-user pass: diff renames (#12), doctor's PATH
launcher (#16), affected tests vs a committed index (#18), Ollama answers
(#19) and code mangled by secret redaction (#24)."""

from __future__ import annotations

import json
import subprocess
import sysconfig
from pathlib import Path

import pytest

from repo2graph import answer, doctor
from repo2graph.cli import main
from repo2graph.graphdiff import DiffSpans, body_hashes, diff_graphs, find_affected_tests
from repo2graph.security import redact_content

# --- #12: a plain rename is paired ------------------------------------------

BODY = """def {name}(xs):
    total = 0
    for x in xs:
        total += x
    if total < 0:
        total = 0
    return total"""


def _chunk(name: str, body: str) -> dict:
    return {
        "node_id": f"sym:m.py::{name}",
        "start_line": 1,
        "end_line": 7,
        "text": "# file: m.py\n" + body.format(name=name),
    }


def test_renamed_symbol_with_same_body_hashes_the_same():
    old, new = _chunk("helper", BODY), _chunk("compute_total", BODY)
    assert body_hashes([old])["sym:m.py::helper"] == body_hashes([new])["sym:m.py::compute_total"]
    changed = _chunk(
        "compute_total", BODY.replace("total = 0\n    return", "total = 1\n    return")
    )
    assert (
        body_hashes([old])["sym:m.py::helper"] != body_hashes([changed])["sym:m.py::compute_total"]
    )


def test_diff_reports_a_plain_rename():
    def node(name: str) -> dict:
        return {"id": f"sym:m.py::{name}", "type": "symbol", "kind": "function", "qualname": name}

    d = diff_graphs(
        [node("helper")],
        [],
        [node("compute_total")],
        [],
        old_chunks=[_chunk("helper", BODY)],
        new_chunks=[_chunk("compute_total", BODY)],
    )
    assert [(r["from"], r["to"]) for r in d["renamed"]] == [
        ("sym:m.py::helper", "sym:m.py::compute_total")
    ]


# --- #18: the index's own files are not changed code -------------------------


def test_affected_tests_ignore_a_committed_index(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "m.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf8")
    (repo / "tests" / "test_m.py").write_text(
        "from m import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf8"
    )
    out = repo / ".r2g"
    main(["build", str(repo), "-o", str(out), "--formats", "jsonl"])
    spans = DiffSpans()
    spans.update({"m.py": [(2, 2)], ".r2g/agent/chunks.jsonl": [(1, 1)], ".r2g/human/x.md": []})
    spans["other/.r2g/agent/nodes.jsonl"] = []
    (repo / "other" / ".r2g" / "agent").mkdir(parents=True)
    # A real index, as discovery recognises one: a manifest with the format marker plus nodes.
    (repo / "other" / ".r2g" / "agent" / "manifest.json").write_text(
        '{"format": "repo2graph/1"}', encoding="utf8"
    )
    (repo / "other" / ".r2g" / "agent" / "nodes.jsonl").write_text("", encoding="utf8")
    spans.deleted = {".r2g/agent/stale.jsonl"}
    spans[".r2g/agent/stale.jsonl"] = []
    res = find_affected_tests(out, modified_spans=spans, repo_path=repo)
    assert res["affected_tests"] == ["tests/test_m.py"]
    assert not res["truncated"], res["incomplete_reason"]


# --- #16: doctor checks the launcher on PATH ----------------------------------


def test_doctor_warns_on_a_broken_foreign_launcher(monkeypatch):
    pytest.importorskip("mcp")
    elsewhere = str(Path("/somewhere/else/repo2graph-mcp").resolve())
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: elsewhere)
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        err = b"Traceback ...\nModuleNotFoundError: No module named 'repo2graph'\n"
        return subprocess.CompletedProcess(cmd, 1, b"", err)

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)
    res = doctor.check_mcp_server()
    assert calls == [[elsewhere, "--help"]]
    assert res.status == "warn"
    assert "ModuleNotFoundError" in res.summary
    assert res.remediation is not None and elsewhere in res.remediation


def test_doctor_trusts_this_installs_own_launcher_without_running_it(monkeypatch):
    pytest.importorskip("mcp")
    own = str(Path(sysconfig.get_path("scripts")) / "repo2graph-mcp")
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: own)

    def no_run(*_a, **_kw):
        raise AssertionError("this install's own launcher must not be run")

    monkeypatch.setattr(doctor.subprocess, "run", no_run)
    assert doctor.check_mcp_server().status == "ok"


def test_doctor_accepts_a_working_foreign_launcher(monkeypatch):
    pytest.importorskip("mcp")
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: "/opt/pipx/bin/repo2graph-mcp")
    monkeypatch.setattr(
        doctor.subprocess, "run", lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, b"", b"")
    )
    assert doctor.check_mcp_server().status == "ok"


# --- #19: Ollama thinking models and a missing default model -----------------

OLLAMA = {"name": "ollama", "env": "OLLAMA_HOST", "value": "127.0.0.1:11434"}


def test_ollama_request_turns_thinking_off_and_leaves_room_for_the_answer():
    system, user = "s" * 1000, "u" * 40_000
    _url, _headers, payload = answer._request(OLLAMA, "qwen3:4b", system, user)
    assert payload["think"] is False
    assert payload["options"]["num_ctx"] >= int((len(system) + len(user)) / 2.5) + answer.MAX_TOKENS


def test_empty_answer_names_a_thinking_only_stream():
    tail = [
        json.dumps({"message": {"role": "assistant", "content": "", "thinking": "hm"}}).encode()
    ]
    msg = answer._empty_answer(OLLAMA, tail)
    assert "thinking" in msg and "--model" in msg


class _Resp:
    def __init__(self, body: bytes):
        self.body = body

    def read(self, n: int = -1) -> bytes:
        return self.body if n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, body: bytes):
        self.body, self.urls = body, []

    def open(self, req, *a, **kw):
        self.urls.append(req.full_url)
        return _Resp(self.body)


def test_missing_ollama_model_suggests_model_and_lists_installed(monkeypatch):
    tags = {"models": [{"name": f"m{i}:latest"} for i in range(12)]}
    opener = _Opener(json.dumps(tags).encode())
    monkeypatch.setattr(answer, "_OPENER", opener)

    class Err:
        code = 404

        def read(self, n):
            return b'{"error":"model \'llama3.1\' not found"}'

    msg = answer._http_error(OLLAMA, Err())
    assert opener.urls == ["http://127.0.0.1:11434/api/tags"]
    assert "--model" in msg and "m0:latest" in msg and "m9:latest" in msg
    assert "m10:latest" not in msg and "12 in all" in msg
    # The 200-with-error shape gets the same hint.
    tail = [b'{"error": "model \'llama3.1\' not found"}']
    assert "m0:latest" in answer._empty_answer(OLLAMA, tail)


def test_model_hint_survives_an_unreachable_tags_endpoint(monkeypatch):
    class Down:
        def open(self, *a, **kw):
            raise OSError("refused")

    monkeypatch.setattr(answer, "_OPENER", Down())
    assert answer._ollama_model_hint(OLLAMA) == "; pass --model <name>"


# --- #24: redaction leaves code alone, still catches secrets ------------------


@pytest.mark.parametrize(
    "code",
    [
        "f(budget_tokens=budget, token_margin=margin)",
        "def f(secret: Callable[[str], bool]) -> str:",
        "client_secret: Dict[str,int] = {}",
        "    max_tokens=MAX_TOKENS,",
        "def g(token: str|None = None):",
    ],
)
def test_code_is_not_redacted(code):
    assert redact_content(code) == (code, 0)


@pytest.mark.parametrize(
    "text",
    [
        "PASSWORD=hunter2xyz",
        "password: s3cr3tP4ss",
        "API_KEY=sk_live_abc123def456",
        "Password=hunter2;",
        "{token: abc123xyz, a: 1}",
        "f(password=Zx8kP2qLm9, n=1)",
        "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE",
        "password: CorrectHorse|BatteryStaple",
        "PASSWORD=CorrectHorseBatteryStaple,",
    ],
)
def test_unquoted_secrets_are_still_redacted(text):
    redacted, n = redact_content(text)
    assert n >= 1 and "[REDACTED:" in redacted
    for secret in ("hunter2", "s3cr3t", "sk_live", "abc123", "Zx8kP2", "AKIAIOSF", "CorrectHorse"):
        assert secret not in redacted


def test_rename_mask_leaves_string_literals_alone():
    from repo2graph.graphdiff import body_hashes

    def chunk(nid, body):
        return {"node_id": nid, "start_line": 1, "end_line": 2, "text": body}

    red = chunk("sym:c.py::red", 'def red():\n    return "red"')
    blue = chunk("sym:c.py::blue", 'def blue():\n    return "blue"')
    h = body_hashes([red, blue])
    assert h["sym:c.py::red"] != h["sym:c.py::blue"]
    plain = body_hashes(
        [
            chunk("sym:c.py::a", "def a(x):\n    return a(x - 1)"),
            chunk("sym:c.py::b", "def b(x):\n    return b(x - 1)"),
        ]
    )
    assert plain["sym:c.py::a"] == plain["sym:c.py::b"]


def test_a_planted_manifest_does_not_hide_changed_code(tmp_path):
    from repo2graph.graphdiff import _drop_index_output

    (tmp_path / "src" / "agent").mkdir(parents=True)
    (tmp_path / "src" / "agent" / "manifest.json").write_text("{}", encoding="utf-8")
    spans = {"src/m.py": [(1, 2)]}
    assert _drop_index_output(spans, tmp_path / ".r2g", tmp_path) == spans
