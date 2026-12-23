"""Round 9 follow-ups: module-level and fixture types are the caller's scope; a call past an
external base, and a Go stdlib import, never reach an unrelated repo namesake."""

import pytest
from test_cr9_graph import _calls

_VIPER = (
    "package v\ntype Viper struct{}\nfunc (x *Viper) Get() {}\nfunc New() *Viper { return nil }\n"
)
_PY = "class Repo:\n    def persist(self): pass\n"
_JS = "class Repo {\n  persist() {}\n}\n"

_GLOBAL = {
    "go": ("v.go", _VIPER + "var v *Viper\nfunc Get() {\n\tv.Get()\n}\n", "Get", "Viper.Get"),
    "go_block": (
        "v.go",
        _VIPER + "var (\n\tv *Viper\n)\nfunc Get() {\n\tv.Get()\n}\n",
        "Get",
        "Viper.Get",
    ),
    "python": (
        "a.py",
        _PY + "repo = Repo()\ndef flush():\n    repo.persist()\n"
        "def other():\n    repo = object()\n",
        "flush",
        "Repo.persist",
    ),
    "js": (
        "a.js",
        _JS + "const repo = new Repo();\nfunction flush() {\n  repo.persist();\n}\n",
        "flush",
        "Repo.persist",
    ),
}


@pytest.mark.parametrize("case", _GLOBAL)
def test_a_module_level_type_is_in_scope(tmp_path, case):
    name, text, caller, target = _GLOBAL[case]
    assert _calls(tmp_path, {name: text})[(caller, target)] == 1.0


@pytest.mark.parametrize(
    "name, text",
    [
        ("a.js", _JS + "const repo = new Repo();\nfunction flush(repo) {\n  repo.persist();\n}\n"),
        (
            "a.py",
            _PY + "repo = Repo()\ndef flush(q):\n    for repo in q:\n        repo.persist()\n",
        ),
        ("a.py", _PY + "def setup():\n    repo = Repo()\ndef flush():\n    repo.persist()\n"),
    ],
    ids=["parameter", "loop", "another-functions-local"],
)
def test_a_bound_or_foreign_local_is_not_the_global(tmp_path, name, text):
    assert _calls(tmp_path, {name: text}).get(("flush", "Repo.persist"), 0) < 1.0


_APP = (
    "class App:\n    def launch(self): pass\n"
    "def test_config():\n    class App:\n        pass\n"  # a test-local namesake
)
_CONFTEST = (
    "import pytest\nfrom app import App\n@pytest.fixture\ndef app():\n"
    "    app = App()\n    return app\n"
)
_TEST = "def test_run(app):\n    app.launch()\ndef test_other():\n    app = object()\n    app.launch()\n"


@pytest.mark.parametrize(
    "conftest",
    [
        _CONFTEST,
        _CONFTEST.replace("    app = App()\n    return app\n", "    return App()\n"),
        "import pytest\nfrom app import App\n@pytest.fixture\ndef app() -> App:\n    yield make()\n",
    ],
    ids=["local", "return-call", "annotation"],
)
def test_a_test_parameter_takes_its_fixtures_type(tmp_path, conftest):
    files = {"app.py": _APP, "tests/conftest.py": conftest, "tests/test_a.py": _TEST}
    assert _calls(tmp_path, files)[("test_run", "App.launch")] == 1.0


def test_an_overridden_fixture_is_not_guessed(tmp_path):
    override = "import pytest\n@pytest.fixture\ndef app():\n    return make()\n"
    files = {
        "app.py": _APP,
        "tests/conftest.py": _CONFTEST,
        "tests/test_a.py": override + _TEST,
    }
    assert _calls(tmp_path, files)[("test_run", "App.launch")] == 0.5


_PAST_BASE = {
    "python": {
        "w.py": "class Factory:\n    def create(self): pass\n",
        "s.py": "from ext import Base\nclass Screen(Base):\n    def open(self):\n"
        "        self.create()\n",
    },
    "php": {
        "W.php": "<?php\nclass Factory {\n  function create() {}\n}\n",
        "S.php": "<?php\nclass Screen extends \\Ext\\Base {\n  function open() {\n"
        "    $this->create();\n  }\n}\n",
    },
    "java": {
        "Factory.java": "class Factory {\n  static void create() {}\n}\n",
        "Screen.java": "class Screen extends com.ext.Base {\n  void open() {\n    create();\n  }\n}\n",
    },
}


@pytest.mark.parametrize("case", _PAST_BASE)
def test_a_call_past_an_external_base_is_not_certain(tmp_path, case):
    calls = _calls(tmp_path, _PAST_BASE[case])
    assert [c for (_, dst), c in calls.items() if dst == "Factory.create"] in ([], [0.5])


def test_a_nested_class_construction_under_an_external_base_stays_certain(tmp_path):
    files = {
        "Outer.java": "class Outer {\n  static class Item {}\n}\n",
        "Screen.java": "class Screen extends com.ext.Base {\n  void open() {\n"
        "    new Outer.Item();\n  }\n}\n",
    }
    assert _calls(tmp_path, files)[("Screen.open", "Outer.Item")] == 1.0


def test_a_go_package_variable_is_in_scope_in_every_file(tmp_path):
    files = {"v.go": _VIPER + "var v *Viper\n", "r.go": "package v\nfunc Get() {\n\tv.Get()\n}\n"}
    assert _calls(tmp_path, files)[("Get", "Viper.Get")] == 1.0


def test_a_trait_method_under_an_external_base_stays_certain(tmp_path):
    files = {
        "T.php": "<?php\ntrait Builds {\n  function create() {}\n}\n",
        "M.php": "<?php\nclass Model extends \\Ext\\Base {\n  use Other,\n    Builds;\n}\n",
        "S.php": "<?php\nclass Screen extends Model {\n  function open() {\n"
        "    $this->create();\n  }\n}\n",
    }
    assert _calls(tmp_path, files)[("Screen.open", "Builds.create")] == 1.0


def test_an_aliased_repo_base_is_not_external(tmp_path):
    files = {
        "src/Eloquent/Model.php": "<?php\nnamespace A\\Eloquent;\nclass Model {\n"
        "  function create() {}\n}\n",
        "tests/S.php": "<?php\nuse A\\Eloquent\\Model as Base;\nclass Screen extends Base {\n"
        "  function open() {\n    $this->create();\n  }\n}\n",
    }
    assert _calls(tmp_path, files)[("Screen.open", "Model.create")] == 1.0
