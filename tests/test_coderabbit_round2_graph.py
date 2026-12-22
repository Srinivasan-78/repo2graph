"""Regression tests for CodeRabbit round-2 fixes in graph.py and derived.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph.graph import GraphLimitExceeded, _CallResolver, build
from repo2graph.parse import BuildConfig


def _edges_from(g, src: str, etype: str = "CALLS") -> dict[str, dict]:
    return {e["dst"]: e for e in g.edges if e["src"] == src and e["type"] == etype}


# ---------------------------------------------------------------------------
# 1. Python base resolution does not cross enclosing class namespaces
# ---------------------------------------------------------------------------


def test_python_base_resolution_skips_enclosing_class_namespace(tmp_path: Path):
    (tmp_path / "mod.py").write_text(
        "class Base:\n"
        "    pass\n"
        "\n"
        "\n"
        "class Outer:\n"
        "    class Base:\n"
        "        pass\n"
        "\n"
        "    class Direct(Base):\n"
        "        pass\n"
        "\n"
        "    class Inner:\n"
        "        class Child(Base):\n"
        "            pass\n",
        encoding="utf8",
    )
    g = build(tmp_path)
    direct_bases = set(_edges_from(g, "sym:mod.py::Outer.Direct", "INHERITS"))
    child_bases = set(_edges_from(g, "sym:mod.py::Outer.Inner.Child", "INHERITS"))
    assert direct_bases == {"sym:mod.py::Outer.Base"}
    assert child_bases == {"sym:mod.py::Base"}


# ---------------------------------------------------------------------------
# 2. Earlier external base keeps inherited calls uncertain
# ---------------------------------------------------------------------------


def test_earlier_external_base_keeps_inherited_call_uncertain(tmp_path: Path):
    (tmp_path / "mod.py").write_text(
        "from collections import UserDict\n"
        "\n"
        "\n"
        "class Local:\n"
        "    def __getitem__(self, key):\n"
        "        return key\n"
        "\n"
        "\n"
        "class Shadowed(UserDict, Local):\n"
        "    def read(self, key):\n"
        "        return self.__getitem__(key)\n"
        "\n"
        "\n"
        "class KnownFirst(Local, UserDict):\n"
        "    def read(self, key):\n"
        "        return self.__getitem__(key)\n",
        encoding="utf8",
    )
    g = build(tmp_path)

    shadowed = _edges_from(g, "sym:mod.py::Shadowed.read")
    assert "sym:mod.py::Local.__getitem__" in shadowed
    edge = shadowed["sym:mod.py::Local.__getitem__"]
    assert edge["resolution_kind"] == "base_class"
    assert edge["ambiguous"] is True
    assert edge["confidence"] < 1.0

    known_first = _edges_from(g, "sym:mod.py::KnownFirst.read")
    assert set(known_first) == {"sym:mod.py::Local.__getitem__"}
    assert known_first["sym:mod.py::Local.__getitem__"]["resolution_kind"] == "base_class"
    assert known_first["sym:mod.py::Local.__getitem__"]["confidence"] == 1.0
    assert not known_first["sym:mod.py::Local.__getitem__"].get("ambiguous")


# ---------------------------------------------------------------------------
# 3. Explicit B.handle(self) resolves against B; super().handle() uses C3
# ---------------------------------------------------------------------------


def test_explicit_base_call_resolves_to_named_base_not_first_mro_base(tmp_path: Path):
    (tmp_path / "mod.py").write_text(
        "class A:\n"
        "    def handle(self):\n"
        "        return 'a'\n"
        "\n"
        "\n"
        "class B:\n"
        "    def handle(self):\n"
        "        return 'b'\n"
        "\n"
        "\n"
        "class C(A, B):\n"
        "    def via_explicit(self):\n"
        "        return B.handle(self)\n"
        "\n"
        "    def via_super(self):\n"
        "        return super().handle()\n",
        encoding="utf8",
    )
    g = build(tmp_path)

    explicit = _edges_from(g, "sym:mod.py::C.via_explicit")
    assert set(explicit) == {"sym:mod.py::B.handle"}
    assert explicit["sym:mod.py::B.handle"]["resolution_kind"] == "base_class"
    assert explicit["sym:mod.py::B.handle"]["confidence"] == 1.0

    via_super = _edges_from(g, "sym:mod.py::C.via_super")
    assert set(via_super) == {"sym:mod.py::A.handle"}
    assert via_super["sym:mod.py::A.handle"]["resolution_kind"] == "base_class"
    assert via_super["sym:mod.py::A.handle"]["confidence"] == 1.0


# ---------------------------------------------------------------------------
# 4. Receiver-home check memoized per receiver and evaluated before fan-out cap
# ---------------------------------------------------------------------------


def test_receiver_home_memoized_and_uses_full_candidates_before_cap(monkeypatch, tmp_path: Path):
    (tmp_path / "a.py").write_text(
        "class A:\n    def get(self, k):\n        return k\n", encoding="utf8"
    )
    (tmp_path / "b.py").write_text(
        "class B:\n    def get(self, k):\n        return k\n", encoding="utf8"
    )
    (tmp_path / "store.py").write_text(
        "class S:\n    def get(self, k):\n        return k\n", encoding="utf8"
    )
    (tmp_path / "caller.py").write_text(
        "def f(d):\n"
        "    d.get('a')\n"
        "    d.get('b')\n"
        "    d.get('c')\n"
        "    d.get('d')\n"
        "    d.get('e')\n",
        encoding="utf8",
    )

    calls: list[tuple[str, str]] = []
    orig_names_home = _CallResolver.names_home

    def spy_names_home(self, rel, cd, cand):
        calls.append((cd.get("receiver_head", ""), cand))
        return orig_names_home(self, rel, cd, cand)

    monkeypatch.setattr(_CallResolver, "names_home", spy_names_home)

    g = build(tmp_path, max_call_candidates=2)
    edges = _edges_from(g, "sym:caller.py::f")
    # Capped at 2, untyped receiver because `d` matches none of the 3 `get` homes.
    assert len(edges) == 2
    assert all(e.get("untyped_receiver") is True for e in edges.values())
    assert all(e.get("capped_candidates") is True for e in edges.values())
    # 5 identical `d.get(...)` calls -> `names_home` checked once per candidate (3), not 5 * 3 = 15.
    assert len(calls) == 3

    # Now verify full candidate set is checked before capping: `Zebra.get(...)` matches `Zebra.get`
    # even when `max_call_candidates=1` and `Zebra.get` is beyond the cap.
    (tmp_path / "z_mod.py").write_text(
        "class Zebra:\n    def get(self, k):\n        return k\n",
        encoding="utf8",
    )
    (tmp_path / "caller_typed.py").write_text(
        "def g(x):\n    Zebra.get('a')\n",
        encoding="utf8",
    )
    g2 = build(tmp_path, max_call_candidates=1)
    typed_edges = _edges_from(g2, "sym:caller_typed.py::g")
    assert len(typed_edges) == 1
    assert not any(e.get("untyped_receiver") for e in typed_edges.values())


# ---------------------------------------------------------------------------
# 5. Django URL traversal stops when graph budget is exhausted
# ---------------------------------------------------------------------------


def _write_django_tree(tmp_path: Path) -> None:
    (tmp_path / "views.py").write_text(
        "def v1(request):\n    return None\n\n"
        "def v2(request):\n    return None\n\n"
        "def v3(request):\n    return None\n\n"
        "def v4(request):\n    return None\n",
        encoding="utf8",
    )
    (tmp_path / "sub_a.py").write_text(
        "from django.urls import path\n"
        "from views import v1, v2\n"
        "urlpatterns = [\n"
        "    path('one/', v1),\n"
        "    path('two/', v2),\n"
        "]\n",
        encoding="utf8",
    )
    (tmp_path / "sub_b.py").write_text(
        "from django.urls import path\n"
        "from views import v3, v4\n"
        "urlpatterns = [\n"
        "    path('three/', v3),\n"
        "    path('four/', v4),\n"
        "]\n",
        encoding="utf8",
    )
    (tmp_path / "urls.py").write_text(
        "from django.urls import include, path\n"
        "urlpatterns = [\n"
        "    path('a/', include('sub_a')),\n"
        "    path('b/', include('sub_b')),\n"
        "]\n",
        encoding="utf8",
    )


def test_django_url_traversal_respects_budget_and_fail_policy(tmp_path: Path):
    _write_django_tree(tmp_path)

    # Within budget: all 4 routes are emitted.
    full = build(tmp_path, config=BuildConfig(framework_edges=True))
    full_routes = [n for n in full.nodes.values() if n.get("type") == "route"]
    assert len(full_routes) == 4
    assert full.limits_hit == {}

    # Tight node budget under warn/truncate: stops expanding routes and preserves partial status.
    base_nodes = len(full.nodes) - len(full_routes)
    for policy in ("warn", "truncate"):
        partial = build(
            tmp_path,
            limit_policy=policy,
            config=BuildConfig(framework_edges=True, max_nodes=base_nodes + 1),
        )
        partial_routes = [n for n in partial.nodes.values() if n.get("type") == "route"]
        assert len(partial_routes) == 1
        assert partial.limits_hit.get("nodes_dropped", 0) >= 1

    # Under fail policy, exceeding max_nodes raises GraphLimitExceeded.
    with pytest.raises(GraphLimitExceeded):
        build(
            tmp_path,
            limit_policy="fail",
            config=BuildConfig(framework_edges=True, max_nodes=base_nodes + 1),
        )


def test_rust_option_as_ref_is_not_a_call_of_a_repo_as_ref(tmp_path):
    """`self.root.as_ref()` (Option::as_ref) was bound to a test helper's `as_ref` at 1.0."""
    (tmp_path / "util.rs").write_text(
        'pub struct TempDir;\nimpl TempDir {\n    pub fn as_ref(&self) -> &str { "" }\n}\n',
        encoding="utf8",
    )
    (tmp_path / "walk.rs").write_text(
        "pub struct W { root: Option<String> }\n"
        "impl W {\n    pub fn go(&self) -> bool { self.root.as_ref().is_some() }\n}\n",
        encoding="utf8",
    )
    edges = _edges_from(build(tmp_path), "sym:walk.rs::W.go")
    assert edges and all(e.get("untyped_receiver") for e in edges.values()), edges


def test_go_error_on_an_error_value_is_not_a_repo_error_method(tmp_path):
    """`err.Error()` on a plain `error` bound to the repo's one `Error` method at 1.0."""
    (tmp_path / "errs.go").write_text(
        'package p\n\ntype flagErr struct{}\n\nfunc (e *flagErr) Error() string { return "" }\n',
        encoding="utf8",
    )
    (tmp_path / "cmd.go").write_text(
        "package p\n\nfunc run(err error) string {\n\treturn err.Error()\n}\n", encoding="utf8"
    )
    edges = _edges_from(build(tmp_path), "sym:cmd.go::run")
    assert edges and all(e.get("untyped_receiver") for e in edges.values()), edges
