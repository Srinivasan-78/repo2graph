"""Round 10 affected-tests findings (R10T-1, R10T-2): a plain `urls.py` helper module, and
the `/api` prefix of Laravel's `routes/api.php`."""

from __future__ import annotations

import pytest
from test_cr7_tw import _affected
from test_cr9_tw import DJANGO, _php


@pytest.mark.parametrize(
    "helper",
    [
        "def join(a, b):\n    return a + '/' + b\n",
        # Even beside a real table, the `def` line alone does not make `join` a view.
        "urlpatterns = []\n\n\ndef join(a, b):\n    return a + '/' + b\n",
    ],
)
def test_urls_helper_module_is_not_a_url_table(tmp_path, helper):
    files = {
        "lib/__init__.py": "",
        "lib/urls.py": helper,
        "tests/test_urls.py": (
            "from lib.urls import join\n\ndef test_join():\n    assert join('a', 'b') == 'a/b'\n"
        ),
    }
    res = _affected(tmp_path, files, "lib/urls.py", "a + '/'", "a.rstrip('/') + '/'")
    assert res["affected_tests"] == ["tests/test_urls.py"]
    assert res["truncated"] is False


def test_django_urlpatterns_still_matches(tmp_path):
    files = {**DJANGO, "tests/test_api.py": "def test_total(client):\n    client.get('/sum/')\n"}
    res = _affected(tmp_path, files, "shop/views.py", "total(1)", "total(2)")
    assert "tests/test_api.py" in res["affected_tests"]
    assert "route handler" not in res["incomplete_reason"]


@pytest.mark.parametrize("url", ["/api/cart/1", "api/cart/1", "/cart/1"])
def test_laravel_api_route_is_requested_under_api(tmp_path, url):
    files = {
        "app/Http/Controllers/CartController.php": _php(
            "App\\Http\\Controllers",
            "CartController",
            "    public function show($id)\n    {\n        return $id * 2;\n    }\n",
        ),
        "routes/api.php": "<?php\n\nRoute::get('/cart/{id}', [CartController::class, 'show']);\n",
        "tests/Feature/CartApiTest.php": _php(
            "Tests\\Feature",
            "CartApiTest",
            f"    public function test_show()\n    {{\n        $this->getJson('{url}');\n    }}\n",
        ),
    }
    path = "app/Http/Controllers/CartController.php"
    res = _affected(tmp_path, files, path, "$id * 2", "$id * 3")
    assert "tests/Feature/CartApiTest.php" in res["affected_tests"]
    assert "route handler" not in res["incomplete_reason"]
