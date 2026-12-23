from h import show
files = {"lib.py": "def f():\n    return 1\n",
 "pytest.ini": "[pytest]\nusefixtures = db\n",
 "conftest.py": "import pytest\nfrom lib import f\n@pytest.fixture\ndef db():\n    f()\n",
 "tests/test_x.py": "def test_x():\n    assert True\n"}
show("usefixtures", files, "lib.py", "def f():\n    return 2\n")
