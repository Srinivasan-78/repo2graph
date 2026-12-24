"""Code run with no visible call: a declaration that constructs, an operator, a function used as a
value, reflection. The one test calls `run`, which reaches the edited body only that way, so
`diff --affected-tests` has to select it."""

from __future__ import annotations

import inspect

import pytest
from conftest import assert_linear
from test_cr7_tw import _affected

from repo2graph import graphdiff, parse
from repo2graph.cli import main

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
        (  # The code between two quote characters is no string.
            "#pragma once\nint Helper(int x);\n"
            "#define CHECKED(x) ((x) == '\"' ? Helper(x) : (x) == '\"')\n",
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
    ids=["macro", "macro-quotes", "free-operator", "table"],
)
def test_code_run_in_a_way_the_graph_cannot_follow_is_flagged(
    tmp_path, header, definition, use, said
):
    result = _affected(tmp_path, _cpp(use, header, definition), "src/foo.cc", "// OLD", "// NEW")
    assert result["truncated"]
    assert said in result["incomplete_reason"]


def test_a_type_only_named_does_not_select_its_users_tests(tmp_path):
    """`Foo*` and `Foo make();` build no `Foo`, and a signature over several lines is no module code."""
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


WORK = {
    "src/foo.h": "#pragma once\nint Work(int x);\n",
    "src/foo.cc": '#include "foo.h"\n\nint Work(int x) {\n  return x; // OLD\n}\n',
    # Another caller with its own test, so that `Work` is no dead end.
    "src/other.cc": '#include "foo.h"\n\nint Other() {\n  return Work(2);\n}\n',
    "src/other.h": "#pragma once\nint Other();\n",
    "tests/other_test.cc": '#include <gtest/gtest.h>\n#include "other.h"\n\n'
    "TEST(Other, Works) {\n  EXPECT_EQ(Other(), 2);\n}\n",
}


def _work(use: str) -> dict[str, str]:
    using, _, test, source, extra = LAYOUT["cpp"]
    return {**extra, **WORK, using: '#include "run.h"\n#include "foo.h"\n\n' + use, test: source}


def _in_namespace(files: dict[str, str]) -> dict[str, str]:
    """The same code, all of it but the tests in `namespace app`."""
    out = {}
    for path, text in files.items():
        head, sep, code = text.rpartition('.h"\n' if ".cc" in path else "once\n")
        inside = f"{head}{sep}\nnamespace app {{\n{code}\n}}  // namespace app\n"
        calls = text.replace("Run()", "app::Run()").replace("Other()", "app::Other()")
        out[path] = inside if path[:4] == "src/" else calls
    return out


@pytest.mark.parametrize(
    "use",
    [
        'struct E {\n  const char* n;\n  int v;\n};\nstatic const E kTable[] = {\n    {"a", Work(1)},\n};\n',
        "static const int kValue =\n    Work(1);\n",
        "static Box g(Work(1));\n",
        "static Box g{Work(1)};\n",
        'static const struct Cmd {\n  const char* n;\n  int (*f)(int);\n} kCmds[] = {{"a", Work}};\n',
        "static const int kId = g_reg.Work(1);\n",
        "static const int kId = Registry::Get().Work(1);\n",
        "static const int kValue = [] {\n  return Work(1);\n}();\n",
        "static const int kValue = Work<int>(1);\n",
        "static const Fn kTable[] = {Work<int>, Work<char>};\n",
        "static const int kValue =\n    kBase * Work(1);\n",
    ],
    ids=[
        "table",
        "next-line",
        "parentheses",
        "braces",
        "after-type",
        "method",
        "getter",
        "lambda",
        "template-call",
        "template-table",
        "product",
    ],
)
def test_a_c_value_built_at_load_time_is_followed(tmp_path, use):
    files = _work(use + "\nint Run() {\n  return 1;\n}\n")
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert "module-level value (src/run.cc)" in result["incomplete_reason"]


def test_a_c_prototype_is_no_use(tmp_path):
    files = _work("int Run() {\n  return Work(1);\n}\n")
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/other_test.cc", "tests/run_test.cc"]
    assert not result["truncated"], result["incomplete_reason"]


@pytest.mark.parametrize("qualified", [False, True])
@pytest.mark.parametrize("argument", ["Work", "&Work", "app::Work"])
def test_a_function_of_a_cpp_namespace_is_followed_as_a_value(tmp_path, argument, qualified):
    use = f"int Apply(int (*f)(int));\n\nint Run() {{\n  return Apply({argument});\n}}\n"
    files = _in_namespace(_work(use))
    if qualified:  # `int app::Work(int x) {`, outside `namespace app`
        files["src/foo.cc"] = WORK["src/foo.cc"].replace("Work(", "app::Work(")
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/other_test.cc", "tests/run_test.cc"]


@pytest.mark.parametrize("static", ["static ", "static\n      "])
def test_a_static_method_named_bare_in_its_class_is_followed(tmp_path, static):
    header = FOO_DTOR.replace("  void Tick();\n", "  static int Start();\n")
    header = header.replace("static void", static + "void")
    definition = (
        '#include "foo.h"\n\nvoid Schedule(void (*f)(void*), void* p);\n\n'
        "void Foo::Work(void* p) {\n  *(int*)p = 1; // OLD\n}\n\n"
        "int Foo::Start() {\n  int x = 0;\n  Schedule(Work, &x);\n  return x;\n}\n"
    )
    use = '#include "run.h"\n#include "foo.h"\n\nint Run() {\n  return Foo::Start();\n}\n'
    result = _affected(tmp_path, _cpp(use, header, definition), "src/foo.cc", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/run_test.cc"]


@pytest.mark.parametrize(
    "body",
    [
        "  struct TIMEVAL tv{\n      Work(1),\n      0,\n  };\n  return tv.s;\n",
        "  int n = 0;\n  for (struct DIRENT e : kList) {\n    n += Work(1);\n  }\n  return n;\n",
    ],
    ids=["brace-init", "range-for"],
)
def test_a_variable_of_an_all_caps_struct_is_not_read_as_a_type(tmp_path, body):
    files = _work("int Run() {\n" + body + "}\n")
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/other_test.cc", "tests/run_test.cc"]


def test_a_class_included_through_another_header_is_found_beside_its_namesake(tmp_path):
    using, defining, test, source, extra = LAYOUT["cpp"]
    files = {
        **extra,
        "src/real.h": FOO_H,
        "src/all.h": '#pragma once\n#include "real.h"\n',
        "src/legacy.h": "#pragma once\nnamespace legacy {\nclass Foo {\n public:\n  int w;\n};\n}\n",
        "src/old.cc": '#include "legacy.h"\n\nint Old() {\n  legacy::Foo f;\n  return f.w;\n}\n',
        defining: '#include "legacy.h"\n' + FOO_CTOR.replace("foo.h", "all.h"),
        using: '#include "run.h"\n#include "real.h"\n\nint Run() {\n  Foo f;\n  return f.v;\n}\n',
        test: source,
    }
    result = _affected(tmp_path, files, defining, "// OLD", "// NEW")
    assert result["affected_tests"] == [test]


def test_a_function_held_in_an_inline_rust_module_is_followed(tmp_path):
    call = "#[test]\nfn works() {{\n    assert_eq!(a::{0}(), 2);\n}}\n"
    files = {
        "Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/util.rs": "pub fn double(x: i32) -> i32 {\n    x * 2 // OLD\n}\n",
        "src/lib.rs": "pub mod util;\n\npub mod table {\n    use crate::util::double;\n\n"
        "    pub static HANDLERS: &[fn(i32) -> i32] = &[double];\n}\n\n"
        "pub fn run() -> i32 {\n    (table::HANDLERS[0])(1)\n}\n\n"
        "pub fn other() -> i32 {\n    util::double(1)\n}\n",
        "tests/run.rs": call.format("run"),
        "tests/other.rs": call.format("other"),
    }
    result = _affected(tmp_path, files, "src/util.rs", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/other.rs", "tests/run.rs"]


@pytest.mark.parametrize(
    "header",
    [
        "#define SUM(Work) ((Work) + 1)\n",
        '#define USAGE "usage: Work a file"\n',
        "#define N 3  // Work more later\n",
    ],
    ids=["parameter", "string", "comment"],
)
def test_a_word_of_a_macro_that_is_no_code_does_not_flag(tmp_path, header):
    files = _work("int Run() {\n  return Work(1);\n}\n")
    files["src/macros.h"] = "#pragma once\n" + header
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert not result["truncated"], result["incomplete_reason"]


def test_an_uncalled_function_is_not_flagged_for_its_own_namespace(tmp_path):
    files = _work("int Run() {\n  return Work(1);\n}\n")
    files["src/entry.cc"] = '#include "foo.h"\n\nint Entry() {\n  return Work(3);\n}\n'
    files = _in_namespace(files)
    files["scripts/release.py"] = 'status = Entry("make")\n'  # another `Entry`
    result = _affected(tmp_path, files, "src/foo.cc", "// OLD", "// NEW")
    assert result["affected_tests"] == ["tests/other_test.cc", "tests/run_test.cc"]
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
        ("class API Foo : public Base {};\n", "class"),
        ("class API Foo : public ns::Base, public Other {\n  int v;\n};\n", "class"),
        ("struct API Foo : Base<int> {\n  int v;\n};\n", "struct"),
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
    [
        "add_executable(a ",
        '"\\',
        "a::",
        "typedef a ",
        "using A = b ",
        "typedef " + "x" * 40,
        "#define A \\\n",
        "= f.",
        "= a",
        "  ",
    ],
)
def test_the_c_patterns_stay_linear(unit):
    call = graphdiff._call_re(("work",), in_c=True)
    module = graphdiff
    for rx in (
        *(module._C_ALIAS_RE, module._C_DEFINE_RE, module._C_NO_CODE_RE, call),
        *(module._STARTS_PROGRAM_RE, module._BUILD_PROGRAM_RE, module._MAKE_TEST_RE),
    ):
        assert_linear(lambda n, rx=rx: rx.findall(unit * n), 20_000)
    assert_linear(lambda n: module._without_declarations(unit * n, "a.cc", ("work",)), 20_000)


@pytest.mark.parametrize("unit", ["class A", "struct AB x ", "class  ", "A_"])
def test_the_type_macro_pattern_stays_linear(unit):
    assert_linear(lambda n: parse._C_TYPE_MACRO_RE.sub(b"", b"class " + unit.encode() * n), 100_000)


def test_finding_lines_stays_linear_when_a_name_is_absent():
    assert_linear(lambda n: list(graphdiff._lines_with("fmt(x)\n" * n, ("fmt", "absent"))), 100_000)


def test_a_header_whose_only_cpp_sign_is_the_base_of_an_exported_struct_is_cpp():
    source = b"#pragma once\nstruct LIB_EXPORT Foo : Base, Other {\n  int v;\n};\n"
    assert parse.sniff_header_lang(source) == "cpp"


@pytest.mark.parametrize(
    "prototype",
    [
        "int Work(int x);",
        "[[nodiscard]] int Work(int x);",
        'extern "C" int Work(int x);',
        "__declspec(dllexport) int Work(int x);",
        '__attribute__((visibility("default"))) int Work(int x);',
        "int __attribute__((noinline)) Work(int x);",
        "API(1, 2)\nstatic const std::map<int, int>& app::Work(int x);",
        "/* Work(x); it works */\nint\nWork(int x);",
        "namespace app { int* Work(int x); }",
        "int a = 1;  // one, two.\nextern int Work(int x);",
        "#if defined(X)\nint Work(int x);\n#endif",
        "template int Work<int>(int x);",
    ],
)
def test_a_c_prototype_in_any_form_is_no_call(prototype):
    code = graphdiff._without_declarations(prototype, "a.h", ("Work",))
    assert not graphdiff._value_line(graphdiff._call_re(("Work",), in_c=True), code, ("Work",))


@pytest.mark.parametrize(
    "statement",
    [
        "static char buf[Work(kN)];",
        "static const bool ok =\n    kOn && Work(kN);",
        "static const int size =\n    kRows * Work(kCols);",
        "static const int size = kFast\n    ? kN\n    : Work(kN);",
        "static const int all[] = {kRows * Work(kN)};",
        "static const int all[] = {\n    Work(kN),\n    Work(kM)};",
        "static const int all[] = {(int) Work(kN)};",
        "static Reg reg(Work(kN));",
        "static auto run = [] { return Work(kN); };",
        "int other(int a = Work(kN));",
    ],
)
def test_a_c_call_at_load_time_in_any_form_is_a_call(statement):
    code = graphdiff._without_declarations(statement, "a.cc", ("Work",))
    assert graphdiff._value_line(graphdiff._call_re(("Work",), in_c=True), code, ("Work",))


UNIT = "add_executable(unit_tests tests/unit.cc src/lib.cc)\n"


@pytest.mark.parametrize(
    ("build", "runs"),
    [
        # The tests run a binary of their own, not the program.
        (
            UNIT
            + "add_executable(${PROJECT_NAME} src/main.cc)\nadd_test(NAME u COMMAND unit_tests)",
            False,
        ),
        (
            UNIT
            + "foreach(e main)\nadd_executable(${e} src/${e}.cc)\nendforeach()\nadd_test(u unit_tests)",
            False,
        ),
        (
            UNIT
            + "add_executable(app src/main.cc)\nadd_test(NAME u COMMAND unit_tests WORKING_DIRECTORY ${ROOT})",
            False,
        ),
        (
            UNIT
            + "add_executable(app src/main.cc)\nadd_test(NAME u COMMAND unit_tests ${PROJECT_SOURCE_DIR}/data)",
            False,
        ),
        (
            "add_executable(${t} ${t}.cc)\nadd_executable(${b} ${b}.cc)\nadd_test(NAME ${t} COMMAND ${t}_tests)\nadd_executable(${t}_tests x.cc)",
            False,
        ),
        ("add_executable(app src/main.cc)\n# add_test(NAME cli COMMAND app)", False),
        (
            "add_executable(app src/main.cc)\nset(PYTHON_EXECUTABLE ${Python3_EXECUTABLE})\n"
            "add_test(NAME format COMMAND ${PYTHON_EXECUTABLE} tools/check_format.py)",
            False,
        ),
        # They run the program.
        ("add_executable(app src/main.cc)\nadd_test(NAME cli COMMAND app --help)", True),
        (
            "add_executable(${PROJECT_NAME} src/main.cc)\nadd_test(NAME cli COMMAND tool --help)",
            True,
        ),
        ("add_executable(app src/main.cc)\nadd_test(NAME cli COMMAND $<TARGET_FILE:app>)", True),
        (
            "add_executable(app src/main.cc)\nadd_test(NAME cli COMMAND ${Python3_EXECUTABLE} run.py ${BIN_DIR}/app)",
            True,
        ),
        ("add_executable(app src/main.cc)\nadd_test(NAME cli COMMAND ${VALGRIND} ${APP})", True),
        ("set(APP app)\nadd_executable(${APP} src/main.cc)\nadd_test(NAME cli COMMAND app)", True),
        (
            "if(WIN32)\nset(APP a)\nelse()\nset(APP b)\nendif()\nadd_executable(b src/main.cc)\nadd_test(c ${APP})",
            True,
        ),
        # A source list or a program some other line fills.
        (
            "set(SRCS lib.cc)\nlist(APPEND SRCS main.cc)\nadd_executable(app ${SRCS})\nadd_test(c app)",
            True,
        ),
        (
            "add_executable(app src/main.cc)\nset(APP_EXECUTABLE $<TARGET_FILE:app>)\n"
            "add_test(NAME cli COMMAND ${APP_EXECUTABLE} --version)",
            True,
        ),
        (
            "add_executable(app src/main.cc)\nset(APP_EXECUTABLE $<TARGET_FILE:app>)\n"
            "set(RUN_EXECUTABLE ${APP_EXECUTABLE})\nadd_test(NAME cli COMMAND ${RUN_EXECUTABLE} -v)",
            True,
        ),
        (
            "foreach(e app main)\nadd_executable(${e} src/${e}.cc)\nendforeach()\nadd_test(NAME cli COMMAND main)",
            True,
        ),
    ],
)
def test_a_cmake_test_runs_the_program_only_when_its_command_names_it(tmp_path, build, runs):
    (tmp_path / "CMakeLists.txt").write_text(f"project(tool)\n{build}\n", encoding="utf-8")
    assert bool(graphdiff._build_tests(tmp_path, ["CMakeLists.txt"], {"main.cc"})) is runs


def test_a_folder_name_holding_spec_does_not_hide_its_build_test(tmp_path):
    path = "tools/inspector/CMakeLists.txt"
    (tmp_path / path).parent.mkdir(parents=True)
    build = "add_executable(app main.cc)\nadd_test(NAME cli COMMAND app)\n"
    (tmp_path / path).write_text(build, encoding="utf-8")
    assert graphdiff._build_tests(tmp_path, [path], {"main.cc"}) == [path]


def test_a_script_run_by_a_build_test_is_found_outside_the_test_folders(tmp_path):
    (tmp_path / "meson.build").write_text(
        "test('smoke run', find_program('ci/smoke.sh'), args: ['-v'])\n", encoding="utf-8"
    )
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci/smoke.sh").write_text("./build/app\n", encoding="utf-8")
    files = ["ci/smoke.sh", "meson.build"]
    assert graphdiff._build_tests(tmp_path, files, {"main.c"}) == ["ci/smoke.sh"]


def test_a_php_template_that_calls_a_function_flags_it(tmp_path):
    result = _affected(
        tmp_path,
        {
            "src/helpers.php": "<?php\nfunction format_price(int $x): int {\n    return $x; // OLD\n}\n",
            "views/price.phtml": "<p><?php echo format_price(1); ?></p>\n",
            "tests/PageTest.php": "<?php\nclass PageTest extends TestCase {\n"
            "    public function testRender(): void {\n        (new Page())->render();\n    }\n}\n",
        },
        "src/helpers.php",
        "// OLD",
        "// NEW",
    )
    assert result["truncated"], result


@pytest.mark.parametrize(
    "unit", ["a b\n", "a *\n", "a ", " ", "Work(x)\n", "{Work(x), ", "((Work(x)"]
)
def test_telling_prototypes_from_calls_stays_linear(unit):
    assert_linear(lambda n: graphdiff._without_declarations(unit * n, "a.cc", ("Work",)), 1500)


@pytest.mark.parametrize(
    "unit", ["add_test(", "add_test((", "set(a ", "x = executable(", "project("]
)
def test_reading_build_files_stays_linear(tmp_path, unit):
    def read(n: int) -> None:
        (tmp_path / "meson.build").write_text(unit * n, encoding="utf-8")
        graphdiff._source.cache_clear()
        graphdiff._build_tests(tmp_path, ["meson.build"], {"main.c"})

    assert_linear(read, 1500)


@pytest.mark.parametrize(
    ("program", "runs"),
    [("inspector", True), ("fastest", True), ("app_tests", False), ("test_app", False)],
)
def test_a_makefile_test_of_a_program_whose_name_holds_spec_is_found(tmp_path, program, runs):
    (tmp_path / "Makefile").write_text(f"check: {program}\n\t./{program} -v\n", encoding="utf-8")
    assert bool(graphdiff._build_tests(tmp_path, ["Makefile"], {"main.c"})) is runs


def test_every_cache_of_file_contents_is_cleared_between_runs(tmp_path):
    """The MCP server asks again in the same process, after the files changed."""
    path = tmp_path / "a.py"
    caches = [f for f in vars(graphdiff).values() if hasattr(f, "cache_clear")]
    of_files = [f for f in caches if "root" in inspect.signature(f).parameters]
    assert len(of_files) >= 10
    path.write_text("from b import work\n", encoding="utf-8")
    assert graphdiff._imported_names(tmp_path, "a.py") == {"from", "b", "import", "work"}
    main(["build", str(tmp_path), "-o", str(tmp_path / "idx"), "--formats", "jsonl"])
    graphdiff.find_affected_tests(tmp_path / "idx", modified_files=[], repo_path=tmp_path)
    assert all(f.cache_info().misses == f.cache_info().currsize for f in of_files)
    path.write_text("from b import other\n", encoding="utf-8")
    graphdiff.find_affected_tests(tmp_path / "idx", modified_files=[], repo_path=tmp_path)
    assert graphdiff._imported_names(tmp_path, "a.py") == {"from", "b", "import", "other"}


def test_a_changed_import_is_seen_by_the_next_run_in_the_same_process(tmp_path):
    files = {
        "app/__init__.py": "",
        "app/model.py": "def build():\n    return 1  # OLD\n",
        "app/barrel.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
        "    from app.model import build\n",
        "tests/helper.py": "import app.barrel\n",
        "tests/test_helper.py": "import helper\n\n\ndef test_it():\n    assert helper.app\n",
    }
    first = _affected(tmp_path / "one", files, "app/model.py", "OLD", "NEW")
    assert first["affected_tests"] == []
    root = tmp_path / "one/repo"
    (root / "app/barrel.py").write_text("from app.model import build\n", encoding="utf-8")
    main(["build", str(root), "-o", str(tmp_path / "idx"), "--formats", "jsonl"])
    again = graphdiff.find_affected_tests(
        tmp_path / "idx", modified_spans={"app/model.py": [(2, 2)]}, repo_path=root
    )
    assert again["affected_tests"] == ["tests/test_helper.py"]
