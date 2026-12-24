"""Code run with no visible call: a declaration that constructs, an operator, a function used as a
value, reflection. The one test calls `run`, which reaches the edited body only that way, so
`diff --affected-tests` has to select it."""

from __future__ import annotations

import pytest
from conftest import assert_linear
from test_cr7_tw import _affected

from repo2graph import graphdiff, parse

FOO_H = """\
#pragma once
class Foo {
 public:
  Foo();
  ~Foo();
  int v;
};
"""
FOO_CTOR = """\
#include "foo.h"

Foo::Foo() {
  v = 1; // OLD
}

Foo::~Foo() {
  v = 0;
}
"""
FOO_DTOR = """\
#pragma once
class Foo {
 public:
  static void Work(void* p);
  void Tick();
  int v;
};
"""
WORK_H = """\
#include "foo.h"

void Foo::Work(void* p) {
  *(int*)p = 1; // OLD
}

void Foo::Tick() {
  v = 1;
}
"""

# language -> (file using the code, file defining it, test file, test source, other files)
LAYOUT: dict[str, tuple[str, str, str, str, dict[str, str]]] = {
    "cpp": (
        "src/run.cc",
        "src/foo.cc",
        "tests/run_test.cc",
        """\
#include <gtest/gtest.h>
#include "run.h"

TEST(Run, Works) {
  EXPECT_EQ(Run(), 1);
}
""",
        {"src/run.h": "#pragma once\nint Run();\n", "CMakeLists.txt": "project(a)\n"},
    ),
    "java": (
        "src/main/java/a/Run.java",
        "src/main/java/a/Foo.java",
        "src/test/java/a/RunTest.java",
        """\
package a;

import org.junit.jupiter.api.Test;

class RunTest {
    @Test
    void works() {
        Run.run();
    }
}
""",
        {"pom.xml": "<project/>\n"},
    ),
    "cs": (
        "src/Run.cs",
        "src/Foo.cs",
        "tests/RunTests.cs",
        """\
using Xunit;

namespace A;

public class RunTests {
    [Fact]
    public void Works() {
        Run.Go();
    }
}
""",
        {"A.csproj": '<Project Sdk="Microsoft.NET.Sdk"/>\n'},
    ),
    "kt": (
        "src/main/kotlin/Run.kt",
        "src/main/kotlin/Foo.kt",
        "src/test/kotlin/RunTest.kt",
        """\
package a

import org.junit.jupiter.api.Test

class RunTest {
    @Test
    fun works() {
        run1()
    }
}
""",
        {"build.gradle.kts": 'plugins { kotlin("jvm") }\n'},
    ),
    "php": (
        "src/Run.php",
        "src/Foo.php",
        "tests/RunTest.php",
        """\
<?php
namespace A\\Tests;

use A\\Run;
use PHPUnit\\Framework\\TestCase;

class RunTest extends TestCase {
    public function testWorks(): void {
        $this->assertSame(1, (new Run())->go());
    }
}
""",
        {
            "composer.json": '{"autoload":{"psr-4":{"A\\\\":"src/"}},"require-dev":{"phpunit/phpunit":"^10"}}\n'
        },
    ),
    "scala": (
        "src/main/scala/Run.scala",
        "src/main/scala/Foo.scala",
        "src/test/scala/RunSpec.scala",
        """\
package a

import org.scalatest.funsuite.AnyFunSuite

class RunSpec extends AnyFunSuite {
  test("works") {
    assert(Run.go() == 1)
  }
}
""",
        {"build.sbt": 'name := "a"\n'},
    ),
}

# name -> (language, C++ header, definition with the edited line marked, use)
CASES = {
    "cpp_member_ctor": (
        "cpp",
        FOO_H,
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

class Box {
 public:
  int Get() { return foo_.v; }

 private:
  Foo foo_;
};

int Run() {
  Box b;
  return b.Get();
}
""",
    ),
    "cpp_member_dtor": (
        "cpp",
        FOO_H,
        """\
#include "foo.h"

Foo::Foo() {
  v = 1;
}

Foo::~Foo() {
  v = 0; // OLD
}
""",
        """\
#include "run.h"
#include "foo.h"

class Box {
 public:
  int Get() { return foo_.v; }

 private:
  Foo foo_;
};

int Run() {
  Box b;
  return b.Get();
}
""",
    ),
    "cpp_local_ctor": (
        "cpp",
        FOO_H,
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Foo f;
  return f.v;
}
""",
    ),
    "cpp_global_obj": (
        "cpp",
        FOO_H,
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

static Foo g;

int Run() {
  return g.v;
}
""",
    ),
    "cpp_unique": (
        "cpp",
        FOO_H,
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

#include <memory>

int Run() {
  auto f = std::make_unique<Foo>();
  return f->v;
}
""",
    ),
    "cpp_vector": (
        "cpp",
        FOO_H,
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

#include <vector>

int Run() {
  std::vector<Foo> f(3);
  return f[0].v;
}
""",
    ),
    "cpp_base_ctor": (
        "cpp",
        FOO_H,
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

class Bar : public Foo {
 public:
  int Get() { return v; }
};

int Run() {
  Bar b;
  return b.Get();
}
""",
    ),
    "cpp_addr_static": (
        "cpp",
        FOO_DTOR,
        WORK_H,
        """\
#include "run.h"
#include "foo.h"

void Schedule(void (*f)(void*), void* p);

int Run() {
  int x = 0;
  Schedule(&Foo::Work, &x);
  return x;
}
""",
    ),
    "cpp_bind": (
        "cpp",
        FOO_DTOR,
        """\
#include "foo.h"

void Foo::Work(void* p) {
  *(int*)p = 1;
}

void Foo::Tick() {
  v = 1; // OLD
}
""",
        """\
#include "run.h"
#include "foo.h"

#include <functional>

int Run() {
  Foo f;
  auto g = std::bind(&Foo::Tick, &f);
  g();
  return f.v;
}
""",
    ),
    "cpp_op_member": (
        "cpp",
        """\
#pragma once
class Foo {
 public:
  int operator[](int i) const;
};
""",
        """\
#include "foo.h"

int Foo::operator[](int i) const {
  return i; // OLD
}
""",
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Foo f;
  return f[1];
}
""",
    ),
    "cpp_op_call": (
        "cpp",
        """\
#pragma once
class Foo {
 public:
  int operator()(int i) const;
};
""",
        """\
#include "foo.h"

int Foo::operator()(int i) const {
  return i; // OLD
}
""",
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Foo f;
  return f(1);
}
""",
    ),
    "cpp_nested_rep": (
        "cpp",
        """\
#pragma once
class Foo {
 public:
  Foo();
  int v() const;

 private:
  struct Rep;
  Rep* rep_;
};
""",
        """\
#include "foo.h"

struct Foo::Rep {
  Rep() {
    v = 1; // OLD
  }
  int v;
};

struct Holder {
  int Get() { return rep.v; }
  Foo::Rep rep;
};

int Foo::v() const {
  Holder h;
  return h.Get();
}
""",
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Foo* f = nullptr;
  return f->v();
}
""",
    ),
    "cpp_typedef": (
        "cpp",
        FOO_H + "typedef Foo Alias;\n",
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Alias f;
  return f.v;
}
""",
    ),
    "cpp_using": (
        "cpp",
        FOO_H + "using Alias = Foo;\n",
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Alias f;
  return f.v;
}
""",
    ),
    "cpp_converts": (
        "cpp",
        """\
#pragma once
class Foo {
 public:
  Foo(int x);
  int v;
};
""",
        """\
#include "foo.h"

Foo::Foo(int x) {
  v = x; // OLD
}
""",
        """\
#include "run.h"
#include "foo.h"

int Take(const Foo& f) {
  return f.v;
}

int Run() {
  return Take(1);
}
""",
    ),
    "cpp_export_macro": (
        "cpp",
        FOO_H.replace("class Foo", "struct LIB_EXPORT Foo"),
        FOO_CTOR,
        """\
#include "run.h"
#include "foo.h"

int Run() {
  Foo f;
  return f.v;
}
""",
    ),
    "java_ref_new": (
        "java",
        "",
        """\
package a;

public class Foo {
    int v;

    Foo() {
        v = 1; // OLD
    }
}
""",
        """\
package a;

import java.util.function.Supplier;

public class Run {
    static int run() {
        Supplier<Foo> f = Foo::new;
        return f.get().v;
    }
}
""",
    ),
    "java_reflect": (
        "java",
        "",
        """\
package a;

public class Foo {
    static {
        System.out.println(1); // OLD
    }
}
""",
        """\
package a;

public class Run {
    static int run() throws Exception {
        Class.forName("a.Foo");
        return 1;
    }
}
""",
    ),
    "cs_target_new": (
        "cs",
        "",
        """\
namespace A;

public class Foo {
    public int V;

    public Foo() {
        V = 1; // OLD
    }
}
""",
        """\
namespace A;

public static class Run {
    public static int Go() {
        Foo f = new();
        return f.V;
    }
}
""",
    ),
    "kt_infix": (
        "kt",
        "",
        """\
package a

infix fun Int.plusOne(o: Int): Int {
    return this + o // OLD
}
""",
        """\
package a

fun run1(): Int {
    return 1 plusOne 0
}
""",
    ),
    "kt_ext_ref": (
        "kt",
        "",
        """\
package a

fun Int.plusOne(): Int {
    return this // OLD
}
""",
        """\
package a

fun run1(): Int {
    return listOf(1).map(Int::plusOne).first()
}
""",
    ),
    "php_static_str": (
        "php",
        "",
        """\
<?php
namespace A;

class Foo {
    public static function work(int $x): int {
        return $x; // OLD
    }
}
""",
        """\
<?php
namespace A;

class Run {
    public function go(): int {
        return array_map([Foo::class, "work"], [1])[0];
    }
}
""",
    ),
    "php_self_array": (
        "php",
        "",
        """\
<?php
namespace A;

class Foo {
    public static function helper(int $x): int {
        return $x; // OLD
    }

    public static function all(array $a): array {
        return array_map([self::class, "helper"], $a);
    }
}
""",
        """\
<?php
namespace A;

class Run {
    public function go(): int {
        return Foo::all([1])[0];
    }
}
""",
    ),
    "sc_unapply": (
        "scala",
        "",
        """\
package a

object Foo {
  def unapply(x: Int): Option[Int] = {
    Some(x) // OLD
  }
}
""",
        """\
package a

object Run {
  def go(): Int = {
    1 match {
      case Foo(y) => y
    }
  }
}
""",
    ),
    "sc_implicit": (
        "scala",
        "",
        """\
package a

object Foo {
  implicit def conv(x: String): Int = {
    x.length // OLD
  }
}
""",
        """\
package a

import Foo._

object Run {
  def go(): Int = {
    val x: Int = "a"
    x
  }
}
""",
    ),
    "sc_given": (
        "scala",
        "",
        """\
package a

trait Show {
  def show(x: Int): Int
}

object Foo {
  implicit val s: Show = new Show {
    def show(x: Int): Int = {
      x // OLD
    }
  }
}
""",
        """\
package a

import Foo._

object Run {
  def go()(implicit s: Show): Int = {
    s.show(1)
  }
}
""",
    ),
    "sc_ext_class": (
        "scala",
        "",
        """\
package a

object Foo {
  implicit class Rich(x: Int) {
    def twice: Int = {
      x * 2 // OLD
    }
  }
}
""",
        """\
package a

import Foo._

object Run {
  def go(): Int = {
    1.twice
  }
}
""",
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_code_run_without_a_visible_call_selects_its_test(tmp_path, name):
    lang, header, definition, use = CASES[name]
    using, defining, test, source, extra = LAYOUT[lang]
    files = {**extra, using: use, defining: definition, test: source}
    if header:
        files["src/foo.h"] = header
    result = _affected(tmp_path, files, defining, "// OLD", "// NEW")
    assert result["affected_tests"] == [test], result["incomplete_reason"]


def _cpp(use: str, header: str, definition: str) -> dict[str, str]:
    using, defining, test, source, extra = LAYOUT["cpp"]
    return {**extra, using: use, defining: definition, test: source, "src/foo.h": header}


@pytest.mark.parametrize(
    ("header", "definition", "use", "said"),
    [
        (
            "#pragma once\nint Helper(int x);\n#define CHECKED(x) Helper(x)\n",
            '#include "foo.h"\n\nint Helper(int x) {\n  return x; // OLD\n}\n',
            '#include "run.h"\n#include "foo.h"\n\nint Run() {\n  return CHECKED(1);\n}\n',
            "in a #define",
        ),
        (
            "#pragma once\nstruct Foo {\n  int v;\n};\nbool operator==(const Foo& a, const Foo& b);\n",
            '#include "foo.h"\n\nbool operator==(const Foo& a, const Foo& b) {\n'
            "  return a.v == b.v; // OLD\n}\n",
            '#include "run.h"\n#include "foo.h"\n\nint Run() {\n  Foo a;\n  Foo b;\n  return a == b;\n}\n',
            "operator==",
        ),
        (
            FOO_DTOR,
            WORK_H,
            '#include "run.h"\n#include "foo.h"\n\ntypedef void (*Fn)(void*);\n'
            "static const Fn kTable[] = {&Foo::Work};\n\n"
            "int Run() {\n  int x = 0;\n  kTable[0](&x);\n  return x;\n}\n",
            "module-level value (src/run.cc)",
        ),
    ],
    ids=["macro", "free-operator", "table"],
)
def test_code_run_in_a_way_the_graph_cannot_follow_is_flagged(
    tmp_path, header, definition, use, said
):
    result = _affected(tmp_path, _cpp(use, header, definition), "src/foo.cc", "// OLD", "// NEW")
    assert result["truncated"]
    assert said in result["incomplete_reason"]


def test_a_type_only_named_does_not_select_its_users_tests(tmp_path):
    """`Foo*` and `Foo make();` build no `Foo`, and a prototype is no module-level value."""
    use = (
        '#include "run.h"\n#include "foo.h"\n\nclass Box {\n public:\n  Foo Make();\n  Foo* foo_;\n};\n\n'
        "int Other(\n    int a,\n    int b) {\n  return a + b;\n}\n\n"
        "int Run() {\n  Box b;\n  return b.foo_ == nullptr;\n}\n"
    )
    files = _cpp(use, FOO_H, FOO_CTOR)
    files["src/own.cc"] = '#include "foo.h"\n\nint Own() {\n  Foo f;\n  return f.v;\n}\n'
    files["src/own.h"] = "#pragma once\nint Own();\n"
    files["tests/own_test.cc"] = (
        '#include <gtest/gtest.h>\n#include "own.h"\n\nTEST(Own, Works) {\n  EXPECT_EQ(Own(), 1);\n}\n'
    )
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/own_test.cc"]
    assert not result["truncated"], result["incomplete_reason"]


def test_a_csharp_attribute_is_not_a_construction(tmp_path):
    using, defining, test, source, extra = LAYOUT["cs"]
    attribute = (
        "namespace A;\n\npublic class Foo : System.Attribute {\n    public int V;\n\n"
        "    public Foo() {\n        V = 1; // OLD\n    }\n}\n"
    )
    use = (
        "namespace A;\n\npublic static class Run {\n    [Foo]\n    public static int Go() {\n"
        "        return 1;\n    }\n}\n"
    )
    files = {**extra, using: use, defining: attribute, test: source}
    assert _affected(tmp_path, files, defining, "// OLD", "// NEW")["affected_tests"] == []


@pytest.mark.parametrize(
    ("line", "starts"),
    [
        ('std::system("./app");', True),
        ("let p = Process()", True),
        ('Process.Start("dotnet", "run");', True),
        ("$out = shell_exec($cmd);", True),
        ('spawn("node", [cli])', True),
        ("public Task Process(TRequest request, CancellationToken token)", False),
        ("tokio::spawn(async move {", False),
        ("const m = re.exec(line)", False),
        ('platform.system() == "Windows"', False),
        ('$pdo->exec("CREATE TABLE t")', False),
    ],
)
def test_only_starting_a_program_counts_as_starting_one(line, starts):
    assert bool(graphdiff._STARTS_PROGRAM_RE.search(line)) is starts


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ("struct LIB_EXPORT Foo {\n  int v;\n};\n", "struct"),
        ("class LIB_EXPORT Foo {\n public:\n  int v;\n};\n", "class"),
        ("class LIB_EXPORT Foo : public Base {\n public:\n  int v;\n};\n", "class"),
        ("struct FOO final {\n  int v;\n};\n", "struct"),
    ],
)
def test_an_export_macro_does_not_turn_a_type_into_a_function(source, kind):
    symbols = parse.parse_source(source.encode(), "cpp").symbols
    assert [(s.name, s.kind) for s in symbols] == [("FOO" if "FOO" in source else "Foo", kind)]


def test_lines_with_finds_what_splitting_every_line_finds():
    text = "a foo\r\n\nbar\x0cfoo b\nx\u2028foo\nbaz foo foo\nlast bar"
    for names in (("foo",), ("bar", "baz"), ("none",)):
        expected = [ln for ln in text.splitlines() if any(n in ln for n in names)]
        assert list(graphdiff._lines_with(text, names)) == expected


@pytest.mark.parametrize(
    "unit",
    ["typedef a ", "using A = b ", "typedef " + "x" * 40, "#define A \\\n", "= f.", "= a", "  "],
)
def test_the_c_patterns_stay_linear(unit):
    call = graphdiff._call_re(["work"], assigned=True)
    for rx in (graphdiff._C_ALIAS_RE, graphdiff._C_DEFINE_RE, call, graphdiff._STARTS_PROGRAM_RE):
        assert_linear(lambda n, rx=rx: rx.findall(unit * n), 20_000)


@pytest.mark.parametrize("unit", ["class A", "struct AB x ", "class  ", "A_"])
def test_the_type_macro_pattern_stays_linear(unit):
    assert_linear(lambda n: parse._C_TYPE_MACRO_RE.sub(b"", b"class " + unit.encode() * n), 100_000)
