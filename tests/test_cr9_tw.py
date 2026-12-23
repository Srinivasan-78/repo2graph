"""Round 9 affected-tests findings (R9T-1..3): URL tests far above the edit, test files
that other tests import, and module-level arrow functions."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected

DJANGO = {
    "shop/__init__.py": "",
    "shop/urls.py": (
        "from django.urls import path\nfrom . import views\n"
        "urlpatterns = [path('sum/', views.total_view, name='grand')]\n"
    ),
    "shop/pricing.py": "def tax(x):\n    return x + 1\n",
    "shop/services.py": "from .pricing import tax\n\ndef total(x):\n    return tax(x)\n",
    "shop/views.py": (
        "from .services import total\n\ndef total_view(request):\n    return total(1)\n"
    ),
    "tests/test_pricing.py": "from shop.pricing import tax\n\ndef test_tax():\n    tax(1)\n",
}


@pytest.mark.parametrize(
    "request_line",
    ["client.get('/sum/')", "client.get(reverse('grand'))"],
)
def test_django_url_test_two_calls_above_the_edit(tmp_path, request_line):
    files = {**DJANGO, "tests/test_api.py": f"def test_total(client):\n    {request_line}\n"}
    res = _affected(tmp_path, files, "shop/pricing.py", "x + 1", "x + 2")
    assert "tests/test_api.py" in res["affected_tests"]
    assert "route handler" not in res["incomplete_reason"]


def test_reached_handler_without_a_url_test_is_incomplete(tmp_path):
    files = {**DJANGO, "tests/test_api.py": "def test_total(client):\n    client.get(URL)\n"}
    res = _affected(tmp_path, files, "shop/pricing.py", "x + 1", "x + 2")
    assert res["truncated"] is True
    assert "route handler" in res["incomplete_reason"]


def _php(ns, cls, body, uses="", ext=""):
    return f"<?php\n\nnamespace {ns};\n\n{uses}class {cls}{ext}\n{{\n{body}}}\n"


def test_laravel_url_test_two_calls_above_the_edit(tmp_path):
    files = {
        "app/Services/Price.php": _php(
            "App\\Services",
            "Price",
            "    public function total($x)\n    {\n        return $x + 1;\n    }\n",
        ),
        "app/Services/Cart.php": _php(
            "App\\Services",
            "Cart",
            "    public function sum(Price $p)\n    {\n        return $p->total(2);\n    }\n",
        ),
        "app/Http/Controllers/CartController.php": _php(
            "App\\Http\\Controllers",
            "CartController",
            "    public function show()\n    {\n"
            "        return (new Cart())->sum(new Price());\n    }\n",
            "use App\\Services\\Cart;\nuse App\\Services\\Price;\n\n",
        ),
        "routes/web.php": "<?php\n\nRoute::get('cart', [CartController::class, 'show']);\n",
        "tests/Feature/CartPageTest.php": _php(
            "Tests\\Feature",
            "CartPageTest",
            "    public function test_page()\n    {\n        $this->get('/cart');\n    }\n",
        ),
    }
    res = _affected(tmp_path, files, "app/Services/Price.php", "$x + 1", "$x + 2")
    assert "tests/Feature/CartPageTest.php" in res["affected_tests"]


@pytest.mark.parametrize(
    "test_code",
    [
        "class AddTest(TestCase):\n    def test_add(self):\n        add(1, 2)\n",
        '@mock.patch("pkg.math.x", create=True)\ndef test_add(m):\n    add(1, 2)\n',
    ],
)
def test_imported_test_file_is_not_a_framework_registration(tmp_path, test_code):
    files = {
        "pkg/__init__.py": "",
        "pkg/math.py": "def add(a, b):\n    return a + b\n",
        "tests/__init__.py": "",
        "tests/test_math.py": (
            "from unittest import TestCase, mock\nfrom pkg.math import add\n\n"
            "def make_value():\n    return 3\n\n" + test_code
        ),
        "tests/test_other.py": (
            "from tests.test_math import make_value\n\ndef test_o():\n    make_value()\n"
        ),
    }
    res = _affected(tmp_path, files, "pkg/math.py", "a + b", "a - b")
    assert "tests/test_math.py" in res["affected_tests"]
    assert "registered with a framework" not in res["incomplete_reason"]


@pytest.mark.parametrize("ext", ["js", "ts"])
@pytest.mark.parametrize(
    "decl",
    [
        "export const total = (x) => add(x, 1);\n",
        "export const total = (x) => {\n  return add(x, 1);\n};\n",
        "export const total = async (x) => {\n  return add(x, 1);\n};\n",
        "export const total = function (x) {\n  return add(x, 1);\n};\n",
        "export default (x) => add(x, 1);\n",
    ],
)
def test_module_level_arrow_is_a_definition(tmp_path, ext, decl):
    name = "total" if "default" in decl else "{ total }"
    files = {
        "package.json": '{"scripts":{"test":"jest"}}',
        f"src/math.{ext}": "export function add(a, b) {\n  return a + b;\n}\n",
        f"src/total.{ext}": "import { add } from './math';\n" + decl,
        f"src/total.test.{ext}": f"import {name} from './total';\ntest('x', () => total(1));\n",
    }
    res = _affected(tmp_path, files, f"src/math.{ext}", "a + b", "a - b")
    assert res["affected_tests"] == [f"src/total.test.{ext}"]
    assert "module-level value" not in res["incomplete_reason"]


def test_react_arrow_component_is_a_definition(tmp_path):
    files = {
        "package.json": '{"scripts":{"test":"jest"}}',
        "src/math.js": "export function add(a, b) {\n  return a + b;\n}\n",
        "src/C.jsx": "import { add } from './math';\nexport const C = () => <div>{add(1, 2)}</div>;\n",
        "src/C.test.jsx": "import { C } from './C';\ntest('x', () => <C />);\n",
    }
    res = _affected(tmp_path, files, "src/math.js", "a + b", "a - b")
    assert "src/C.test.jsx" in res["affected_tests"]
    assert "module-level value" not in res["incomplete_reason"]
