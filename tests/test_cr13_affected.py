"""Round 13: edits to functions run through a value, an instance or an attribute, which a
comparison with per-test coverage showed `diff --affected-tests` silently missing."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

TEST = ["tests/test_it.py"]

CALLBACK = {
    "cli/__init__.py": "from cli._main import main\n",
    "cli/_main.py": (
        "import click\n\n\ndef show_help(ctx, param, value):\n    print('help')\n\n\n"
        "@click.command()\n@click.option('--hi', callback=show_help)\ndef main(hi):\n"
        "    print(hi)\n"
    ),
    "tests/test_it.py": (
        "import cli\nfrom click.testing import CliRunner\n\n\ndef test_help():\n"
        "    CliRunner().invoke(cli.main, ['--hi'])\n"
    ),
}

# Nothing the tests touch names `Provider`: only the attribute leads to `response`.
PROVIDER = {
    "lib/provider.py": (
        "class Provider:\n    mimetype = 'application/json'\n\n"
        "    def response(self):\n        return self.mimetype\n"
    ),
    "lib/app.py": "def jsonify(app):\n    return app.json.response()\n",
    "tests/test_it.py": (
        "from lib.app import jsonify\n\n\ndef test_it():\n    assert jsonify(make_app())\n"
    ),
}

MIDDLEWARE = {
    "web/errors.py": (
        "class ErrorMiddleware:\n    def __init__(self, app):\n        self.app = app\n\n"
        "    def __call__(self, scope):\n        return self.app(scope)\n"
    ),
    "web/app.py": (
        "from web.errors import ErrorMiddleware\n\n\ndef build(app):\n"
        "    for cls in [ErrorMiddleware]:\n        app = cls(app)\n    return app\n"
    ),
    "tests/test_it.py": (
        "from web.app import build\n\n\ndef test_it():\n    assert build(len)('a') == 1\n"
    ),
}

# The class attribute holding the class sits far below the `class` line.
STORED = {
    "lib/config.py": "class Config:\n    def __init__(self):\n        self.x = 1\n",
    "lib/app.py": (
        "from lib.config import Config\n\n\nclass App:\n"
        + "".join(
            f"    def m{i}(self):\n        return 'padding padding {i}'\n\n" for i in range(300)
        )
        + "    config_class = Config\n\n    def make(self):\n        return self.config_class()\n"
    ),
    "lib/run.py": "def run(app):\n    return app.make()\n",
    "tests/test_it.py": "from lib.run import run\n\n\ndef test_it():\n    assert run(fake())\n",
}

ALIAS = {
    "lib/box.py": (
        "class Box:\n    def _get(self):\n        return 1\n\n    value = property(_get)\n"
    ),
    "lib/use.py": "def read(box):\n    return box.value\n",
    "tests/test_it.py": "from lib.use import read\n\n\ndef test_it():\n    assert read(fake())\n",
}

# `report = _aborted` far enough down `main` to be in a later chunk of it.
LATE = {
    "lib/core.py": (
        "def _aborted():\n    print('a')\n\n\ndef main(flag):\n"
        + "".join(f"    value_{i} = str({i}) + 'padding padding padding'\n" for i in range(400))
        + "    try:\n        pass\n    except (OSError, ValueError) as e:\n"
        "        report = _aborted\n    if flag in (1, 2):\n        report()\n"
    ),
    "lib/run.py": "from lib.core import main\n\n\ndef run():\n    main(1)\n",
    "tests/test_it.py": "from lib.run import run\n\n\ndef test_it():\n    run()\n",
}

LOCAL_IMPORT = {
    "lib/__init__.py": "from lib.ui import pager as pager\n",
    "lib/_impl.py": "def pager():\n    return 1\n",
    "lib/ui.py": "def pager():\n    from ._impl import pager\n\n    return pager()\n",
    "tests/test_it.py": "import lib\n\n\ndef test_it():\n    assert lib.pager() == 1\n",
}

# Only a test calls `dumps` by name; the app hands the module's instance to a library.
INSTANCE = {
    "lib/tag.py": "class Serializer:\n    def dumps(self, v):\n        return str(v)\n",
    "lib/sessions.py": (
        "from lib.tag import Serializer\n\nserializer = Serializer()\n\n\n"
        "def save(sign, v):\n    return sign(serializer, v)\n"
    ),
    "tests/test_it.py": (
        "from lib.sessions import save\n\n\ndef test_it():\n    assert save(sign, 1)\n"
    ),
    "tests/test_tag.py": (
        "from lib.tag import Serializer\n\n\ndef test_it():\n    s = Serializer()\n"
        "    assert s.dumps(1)\n"
    ),
}


@pytest.mark.parametrize(
    ("files", "path", "old", "new", "expected"),
    [
        (CALLBACK, "cli/_main.py", "print('help')", "print('usage')", TEST),
        (PROVIDER, "lib/provider.py", "application/json", "text/json", TEST),
        (MIDDLEWARE, "web/errors.py", "return self.app(scope)", "return self.app(scope[:])", TEST),
        (STORED, "lib/config.py", "self.x = 1", "self.x = 2", TEST),
        (ALIAS, "lib/box.py", "return 1", "return 2", TEST),
        (LATE, "lib/core.py", "print('a')", "print('b')", TEST),
        (LOCAL_IMPORT, "lib/_impl.py", "return 1", "return 2", TEST),
        (INSTANCE, "lib/tag.py", "str(v)", "repr(v)", [*TEST, "tests/test_tag.py"]),
    ],
    ids=[
        "decorator-callback-then-value",
        "class-attribute-read-through-self",
        "call-dunder-of-a-listed-class",
        "class-stored-late-in-a-class-body",
        "property-bound-in-class-body",
        "value-use-in-a-later-chunk",
        "local-import-with-the-callers-name",
        "module-level-instance",
    ],
)
def test_edit_selects_the_tests_that_run_it(tmp_path, files, path, old, new, expected):
    res = _affected(tmp_path, files, path, old, new)
    assert set(expected) <= set(res["affected_tests"])


def test_implicit_protocol_method_is_flagged(tmp_path):
    files = {
        "lib/name.py": "class Name:\n    def __repr__(self):\n        return 'a'\n",
        "tests/test_it.py": (
            "from lib.name import Name\n\n\ndef test_it():\n    assert repr(Name())\n"
        ),
    }
    res = _affected(tmp_path, files, "lib/name.py", "return 'a'", "return 'b'")
    assert res["truncated"]
    assert "implicitly" in res["incomplete_reason"]


def test_an_ordinary_edit_stays_complete(tmp_path):
    res = _affected(tmp_path, PROVIDER, "lib/provider.py", "return self.mimetype", "return 'x'")
    assert res["affected_tests"] == TEST
    assert not res["truncated"]
