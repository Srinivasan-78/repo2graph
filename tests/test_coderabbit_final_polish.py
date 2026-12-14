"""Regression tests for final CodeRabbit polish fixes across core modules."""

from __future__ import annotations

import io
import urllib.error
from email.message import Message

import pytest

from repo2graph import answer
from repo2graph.chunks import _Sources
from repo2graph.discovery import explain_path, walk_skip_dirs
from repo2graph.doctor import _doctor_summary, _index_summary
from repo2graph.graph import build


def test_stream_answer_closes_http_error_before_system_exit(monkeypatch, tmp_path):
    closed = False

    class FakeHTTPError(urllib.error.HTTPError):
        def close(self) -> None:
            nonlocal closed
            closed = True
            super().close()

    class FakeOpener:
        def open(self, _req, timeout=0):
            raise FakeHTTPError(
                "https://api.example.test/v1/messages",
                401,
                "Unauthorized",
                Message(),
                io.BytesIO(b'{"error": "bad key"}'),
            )

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456")
    monkeypatch.setattr(answer, "_OPENER", FakeOpener())
    pack = {
        "query": "what does f do?",
        "markdown": "def f(): pass",
        "chunks": [],
        "seeds": [],
        "neighbors": [],
        "truncated": False,
    }
    with pytest.raises(SystemExit):
        answer.stream_answer(pack, provider="anthropic")
    assert closed is True


def test_sources_retain_drops_empty_entries(tmp_path):
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf8")

    class FakeGraph:
        root = tmp_path
        nodes: dict[str, dict[str, str]] = {}
        parsed_texts: dict[str, str] = {}
        file_hashes: dict[str, str] = {}
        stats: dict[str, int] = {"files_changed_during_build": 0}

    sources = _Sources(FakeGraph(), True)
    sources._cache["a.py"] = ""
    sources.retain("a.py")
    assert "a.py" not in sources._cache
    assert "def f():" in sources.get("a.py")


def test_discovery_explain_path_and_walk_skip_dirs(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf8")
    (tmp_path / "skipme").mkdir()
    (tmp_path / "skipme" / "b.py").write_text("y = 2\n", encoding="utf8")

    report = explain_path(tmp_path, "a.py", include_globs=iter(["*.py"]))
    assert report["included"] is True
    assert "build" not in walk_skip_dirs([], ["*/build/**"])


def test_doctor_summaries_omit_raw_exception_details(monkeypatch, tmp_path):
    from repo2graph import doctor as doctor_mod
    from repo2graph import status as status_mod

    def boom_status(*_args, **_kwargs):
        raise PermissionError("/secret/path/leak")

    def boom_doctor(*_args, **_kwargs):
        raise RuntimeError("/secret/doctor/leak")

    monkeypatch.setattr(status_mod, "index_status", boom_status)
    idx = _index_summary(tmp_path, None, False)
    assert "/secret/path/leak" not in str(idx)
    monkeypatch.setattr(doctor_mod, "run_doctor", boom_doctor)
    doc = _doctor_summary()
    assert "/secret/doctor/leak" not in str(doc)


def test_parameter_annotation_not_shadowed_by_body_local_assignment(tmp_path):
    (tmp_path / "app.py").write_text(
        "class Service:\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "def use(client: Service):\n"
        "    Service = None\n"
        "    return client.run()\n",
        encoding="utf8",
    )
    g = build(tmp_path, jobs=1)
    targets = [e["dst"] for e in g.edges if e["src"] == "sym:app.py::use" and e["type"] == "CALLS"]
    assert "sym:app.py::Service.run" in targets


def test_nested_class_same_name_and_method_local_base_resolution(tmp_path):
    (tmp_path / "mod.py").write_text(
        "class Base:\n"
        "    pass\n\n"
        "class Outer:\n"
        "    class Base(Base):\n"
        "        pass\n"
        "    def make(self):\n"
        "        class Child(Base):\n"
        "            pass\n"
        "        return Child\n",
        encoding="utf8",
    )
    g = build(tmp_path, jobs=1)
    inherits = {(e["src"], e["dst"]) for e in g.edges if e["type"] == "INHERITS"}
    assert ("sym:mod.py::Outer.Base", "sym:mod.py::Base") in inherits
    assert ("sym:mod.py::Outer.Base", "sym:mod.py::Outer.Base") not in inherits
    assert ("sym:mod.py::Outer.make.Child", "sym:mod.py::Base") in inherits
    assert ("sym:mod.py::Outer.make.Child", "sym:mod.py::Outer.Base") not in inherits
