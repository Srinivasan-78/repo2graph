"""Symbol and import extraction gaps: PHP, Ruby, Bash, Swift."""

from pathlib import Path

from repo2graph.graph import build


def _build(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf8")
    return build(root)


def _symbols(g) -> set[tuple[str, str]]:
    return {(n["qualname"], n["kind"]) for n in g.nodes.values() if n.get("qualname")}


def _edges(g, etype: str, src: str) -> set[str]:
    return {e["dst"] for e in g.edges if e["type"] == etype and e["src"] == src}


def test_php_traits_and_enums_own_their_methods(tmp_path):
    g = _build(
        tmp_path,
        {
            "a.php": "<?php\ntrait T { public function a() {} }\n"
            "enum S: string { case X = 'x'; public function l() {} }\n"
        },
    )
    assert {("T", "trait"), ("T.a", "method"), ("S", "enum"), ("S.l", "method")} <= _symbols(g)


def test_php_grouped_and_listed_use(tmp_path):
    g = _build(
        tmp_path,
        {
            "src/Models/User.php": "<?php class User {}\n",
            "src/Models/Post.php": "<?php class Post {}\n",
            "src/Models/Tag.php": "<?php class Tag {}\n",
            "src/Util/A.php": "<?php class A {}\n",
            "src/Util/B.php": "<?php class B {}\n",
            "m.php": "<?php\nuse App\\Models\\{User, Post as P, Tag};\nuse App\\Util\\A, App\\Util\\B;\n",
        },
    )
    assert _edges(g, "IMPORTS", "file:m.php") == {
        f"file:src/{p}.php"
        for p in ("Models/User", "Models/Post", "Models/Tag", "Util/A", "Util/B")
    }


def test_php_include_and_require(tmp_path):
    g = _build(
        tmp_path,
        {
            "lib/b.php": "<?php\n",
            "lib/c.php": "<?php\n",
            "lib/d.php": "<?php\n",
            "lib/e.php": "<?php\n",
            "lib/m.php": "<?php\nrequire_once __DIR__.'/b.php';\nrequire 'c.php';\n"
            "include './d.php';\ninclude_once(dirname(__FILE__) . '/e.php');\n"
            "require $x;\ninclude __DIR__ . '/' . $name;\n",
        },
    )
    assert _edges(g, "IMPORTS", "file:lib/m.php") == {
        f"file:lib/{n}.php" for n in ("b", "c", "d", "e")
    }


def test_ruby_include_extend_prepend_are_mixins(tmp_path):
    g = _build(
        tmp_path,
        {
            "m.rb": "module M\nend\nmodule N\n  module O\n  end\nend\nmodule P\nend\n",
            "a.rb": "require_relative 'm'\nclass A\n  include M\n  extend N::O\n  prepend P\nend\n",
        },
    )
    mixins = {
        e["dst"].split("::")[-1].split("@")[0]
        for e in g.edges
        if e["type"] == "INHERITS" and e.get("subtype") == "MIXES_IN"
    }
    assert mixins == {"M", "N.O", "P"}


def test_bash_source_relative_to_the_script(tmp_path):
    forms = [
        '"$(dirname "$0")/a.sh"',
        '"${BASH_SOURCE%/*}/b.sh"',
        '"$(dirname "${BASH_SOURCE[0]}")/c.sh"',
        '"$(cd "$(dirname "$0")" && pwd)/d.sh"',
        '"$DIR/e.sh"',
    ]
    files = {f"bin/{n}.sh": "true\n" for n in "abcde"}
    # A same-named file elsewhere must lose to the sibling.
    files["aaa/e.sh"] = "true\n"
    files["bin/main.sh"] = "".join(f"source {f}\n" for f in forms) + (
        'source "$CONFIG"\n. "$(find . -name x.sh)"\nsource "$(dirname "$2")/a.sh"\n'
    )
    g = _build(tmp_path, files)
    assert _edges(g, "IMPORTS", "file:bin/main.sh") == {f"file:bin/{n}.sh" for n in "abcde"}


def test_swift_init_deinit_subscript(tmp_path):
    g = _build(
        tmp_path,
        {
            "a.swift": "func help() {}\nstruct S {\n  init(a: Int) { help() }\n"
            "  subscript(i: Int) -> Int { return 1 }\n}\nclass C { deinit {} }\n"
        },
    )
    assert {("S.init", "method"), ("S.subscript", "method"), ("C.deinit", "method")} <= _symbols(g)
    assert any(e["type"] == "CALLS" and "S.init" in e["src"] for e in g.edges)


def test_swift_protocol_requirements(tmp_path):
    g = _build(tmp_path, {"a.swift": "protocol P {\n  func r()\n  init(x: Int)\n}\n"})
    assert {("P.r", "method"), ("P.init", "method")} <= _symbols(g)


def test_swift_import_links_every_file_of_the_module(tmp_path):
    g = _build(
        tmp_path,
        {
            "Sources/Core/A.swift": "struct A {}\n",
            "Sources/Core/B.swift": "struct B {}\n",
            "Sources/Core/Sub/C.swift": "struct C {}\n",
            "Sources/App/main.swift": "import Core\n",
        },
    )
    assert _edges(g, "IMPORTS", "file:Sources/App/main.swift") == {
        f"file:Sources/Core/{n}.swift" for n in ("A", "B", "Sub/C")
    }
