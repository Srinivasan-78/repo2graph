"""Java/Kotlin/Scala extraction gaps: import resolution and missing symbols."""

from repo2graph.graph import build

M = "src/main/java/com/x/"
K = "src/main/kotlin/com/x/"
S = "src/main/scala/com/x/"


def _build(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return build(tmp_path)


def _imports(g, src):
    return {e["dst"] for e in g.edges if e["type"] == "IMPORTS" and e["src"] == f"file:{src}"}


def _kinds(g):
    return {n["qualname"]: n["kind"] for n in g.nodes.values() if n["type"] == "symbol"}


def test_java_static_nested_and_wildcard_imports(tmp_path):
    g = _build(
        tmp_path,
        {
            M + "A.java": "package com.x;\nimport static com.x.s.T.help;\n"
            "import com.x.Outer.Nested;\nimport static com.x.w.W.*;\nimport com.x.util.*;\n"
            "import java.util.*;\nimport static org.lib.Truth.assertThat;\nclass A {}\n",
            M + "s/T.java": "package com.x.s;\npublic class T { static void help() {} }\n",
            M + "Outer.java": "package com.x;\npublic class Outer { static class Nested {} }\n",
            M + "w/W.java": "package com.x.w;\npublic class W {}\n",
            M + "util/U.java": "package com.x.util;\npublic class U {}\n",
            M + "util/V.java": "package com.x.util;\npublic class V {}\n",
        },
    )
    assert _imports(g, M + "A.java") == {
        f"file:{M}{f}.java" for f in ("s/T", "Outer", "w/W", "util/U", "util/V")
    } | {"module:java.util.*", "module:org.lib.Truth.assertThat"}


def test_java_annotation_type_is_a_symbol(tmp_path):
    g = _build(tmp_path, {"Ann.java": "public @interface Ann { String value(); }\n"})
    assert _kinds(g)["Ann"] == "interface"


def test_kotlin_package_level_imports(tmp_path):
    g = _build(
        tmp_path,
        {
            K + "A.kt": "package com.x\nimport com.x.util.helper\nimport com.x.w.*\n"
            "import kotlin.math.abs\nclass A\n",
            K + "util/Util.kt": "package com.x.util\nfun helper() {}\n",
            K + "w/One.kt": "package com.x.w\nclass One\n",
            K + "w/Two.kt": "package com.x.w\nclass Two\n",
        },
    )
    assert _imports(g, K + "A.kt") == {
        f"file:{K}{f}.kt" for f in ("util/Util", "w/One", "w/Two")
    } | {"module:kotlin.math.abs"}


def test_scala_selector_imports(tmp_path):
    g = _build(
        tmp_path,
        {
            S + "A.scala": "package com.x\nimport com.x.util.{U, V => R, Gone => _}\n"
            "import scala.collection.mutable.{Map, Set}\n",
            S + "B.scala": "package com.x\nimport com.x.util._\n",
            S + "util/U.scala": "package com.x.util\nclass U\n",
            S + "util/V.scala": "package com.x.util\nclass V\n",
        },
    )
    util = {f"file:{S}util/U.scala", f"file:{S}util/V.scala"}
    assert _imports(g, S + "A.scala") == util | {
        "module:scala.collection.mutable.Map",
        "module:scala.collection.mutable.Set",
    }
    assert _imports(g, S + "B.scala") == util


def test_scala_abstract_def_enum_and_package_object(tmp_path):
    g = _build(
        tmp_path,
        {
            "a.scala": "trait T { def abs: Int }\nenum Color { case R, G }\n"
            "package object po { def g = 1 }\n"
        },
    )
    kinds = _kinds(g)
    assert kinds["T.abs"] == "method"
    assert kinds["Color"] == "enum"
    assert kinds["po"] == "object"
    assert kinds["po.g"] == "method"
