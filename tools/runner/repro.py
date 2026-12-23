import json, time
from h import show
J = lambda o: json.dumps(o)
# T19
base = {"lib.py": "def f():\n    return 1\n",
 "conftest.py": "pytest_plugins = ['testing.first']\n",
 "testing/__init__.py": "",
 "testing/first.py": "import os\npytest_plugins = os.environ.get('P', 'testing.second')\n",
 "testing/second.py": "from lib import f\ndef pytest_runtest_setup(item):\n    f()\n",
 "tests/test_x.py": "def test_x():\n    assert True\n"}
show("T19", base, "lib.py", "def f():\n    return 2\n")
show("T19 ctl", {**base, "testing/first.py": "pytest_plugins = 'testing.second'\n"}, "lib.py", "def f():\n    return 2\n")
S = "globalThis.X = 1;\n"
t25 = {"package.json": J({"jest": {"projects": [{"rootDir": "a", "setupFiles": ["<rootDir>/setup.js"]}, {"rootDir": "b", "setupFiles": ["<rootDir>/setup.js"]}]}}),
 "a/setup.js": S, "b/setup.js": S, "a/x.test.js": "it('a',()=>{});\n", "b/y.test.js": "it('b',()=>{});\n"}
show("T25 change b", t25, "b/setup.js")
show("T25 change a", t25, "a/setup.js")
t31 = {".mocharc.json": J({"require": ["./hooks"]}), "hooks/index.js": "exports.mochaHooks = {};\n", "test/a.test.js": "it('a',()=>{});\n"}
show("T31", t31, "hooks/index.js")
show("T31 ctl", {**t31, ".mocharc.json": J({"require": ["./hooks/index"]})}, "hooks/index.js")
t45 = {"package.json": J({"scripts": {"test": "jest --rootDir packages/a --testMatch '<rootDir>/checks/*.js'"}}),
 "packages/a/lib.js": "export function f(){ return 1; }\n", "packages/a/checks/one.js": "import {f} from '../lib.js';\nit('a',()=>f());\n"}
show("T45", t45, "packages/a/lib.js")
show("T45 ctl", {**t45, "package.json": J({"scripts": {"test": "jest --testMatch '<rootDir>/packages/a/checks/*.js'"}})}, "packages/a/lib.js")
a3 = {"pkg/m.py": "def f():\n    return 1\n", "tests/test_m.py": "from pkg.m import f\ndef test_m():\n    f()\n",
 "pkg/agent/manifest.json": '{"format":"repo2graph/1"}', "pkg/agent/chunks.jsonl": ""}
show("A3", a3, "pkg/m.py", "def f():\n    return 2\n")
show("A3 ctl", {k: v for k, v in a3.items() if "agent" not in k}, "pkg/m.py", "def f():\n    return 2\n")
t10 = {"a.py": "def f():\n    return 1\n", "generated/test_x.py": "from a import f\ndef test_x():\n    f()\n"}
show("T10", t10, "a.py", "def f():\n    return 2\n", build_args=["--include", "**/*.py", "--include", "generated/**", "--exclude-dir", "generated"])
t46 = {"package.json": J({"scripts": {"test": "jest --testRegex '(a+)+$'"}}), "a" * 24 + "b.js": "1;\n", "x.js": "export const a=1;\n"}
s = time.process_time(); show("T46", t46, "x.js"); print(" cpu", time.process_time() - s)
