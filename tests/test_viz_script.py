"""The JavaScript inside viz.TEMPLATE, which no Python linter sees (#551)."""

import re
import shutil
import subprocess

import pytest

from repo2graph.viz import TEMPLATE


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_the_graph_page_script_parses(tmp_path):
    scripts = re.findall(r"<script>(.*?)</script>", TEMPLATE, re.S)
    assert len(scripts) == 1
    file = tmp_path / "page.js"
    file.write_text(re.sub(r"__R2G_\w+__", "null", scripts[0]), encoding="utf8")
    done = subprocess.run(["node", "--check", str(file)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
