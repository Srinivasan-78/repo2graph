"""Review round 3 secret leaks: route ids, k8s Secret forms, cookies, SQL, Markdown rows.

Every secret is fake and assembled at runtime, so no scanner sees a token in this file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repo2graph.export import dump_all
from repo2graph.graph import BuildConfig, build
from repo2graph.security import redact_content

FAKE = "Zq81" + "hd7KsLm4Pq"
GHP = "ghp_" + "x" * 36


def test_route_secrets_reach_no_output(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "api.py").write_text(
        "from fastapi import APIRouter\n"
        f"router = APIRouter(prefix='/u?password={FAKE}')\n"
        f"@router.get('/bot/{GHP}/x')\n"
        "def x():\n    pass\n",
        encoding="utf-8",
    )
    (repo / "urls.py").write_text(
        "from django.urls import path\n"
        "def y(request):\n    pass\n"
        f"urlpatterns = [path('hook/{GHP}/', y)]\n",
        encoding="utf-8",
    )
    g = build(repo, config=BuildConfig(framework_edges=True))
    routes = {n for n, a in g.nodes.items() if a["type"] == "route"}
    assert len(routes) == 2
    assert routes == {e["src"] for e in g.edges if e["type"] == "ROUTES_TO"}
    out = tmp_path / "idx"
    dump_all(g, None, out, ["jsonl", "graphml", "cypher", "overview", "html"])
    for f in out.rglob("*"):
        if f.is_file():
            blob = f.read_bytes()
            assert FAKE.encode() not in blob and GHP.encode() not in blob, f.name


@pytest.mark.parametrize(
    "text",
    [
        f'{{"apiVersion": "v1", "kind": "Secret", "data": {{"blob": "{FAKE}"}}}}',
        f'{{\n  "kind": "Secret",\n  "stringData": {{\n    "blob": "{FAKE}"\n  }}\n}}\n',
        f"kind: Secret # comment\ndata:\n  blob: {FAKE}\n",
        f"kind: Secret\r\ndata:\r\n  blob: {FAKE}\r\n",
        f"kind: List\nitems:\n- apiVersion: v1\n  kind: Secret\n  data:\n    blob: {FAKE}\n",
        f"kind: List\nitems:\n  - kind: Secret\n    data:\n      blob: {FAKE}\n",
        f"kind: Secret\ndata: {{a: {FAKE}, b: '{FAKE}'}}\n",
        f'headers = {{"Cookie": "session={FAKE}; a=1"}}',
        f'headers["Cookie"] = "sid={FAKE}"',
        f'req.add_header("Cookie", "session={FAKE}")',
        f"document.cookie = 'session={FAKE}'",
        f'curl -b "session={FAKE}" https://x',
        f"curl -s https://x \\\n  -b session={FAKE}",
        f"wget --cookie='a=1; token={FAKE}'",
        f'["curl", "-b", "session={FAKE}"]',
        f"{{'Set-Cookie': 'session={FAKE}; Path=/'}}",
        f"IDENTIFIED BY '{FAKE}';",
        f"identified with mysql_native_password by '{FAKE}'",
        f"CREATE ROLE bob LOGIN PASSWORD '{FAKE}';",
        f"ALTER USER bob\n  PASSWORD '{FAKE}';",
        f"| key | value |\n|---|---|\n| password | {FAKE} |\n",
        f"| `API key` | `{FAKE * 2}` | prod |",
    ],
)
def test_secret_is_redacted(text: str) -> None:
    out, n = redact_content(text)
    assert n and FAKE not in out
    assert out.count("\n") == text.count("\n")


@pytest.mark.parametrize(
    "text",
    [
        "kind: Secret\nmetadata:\n  name: db-credentials\n",
        '{"kind": "ConfigMap", "data": {"blob": "value123abc"}}',
        "def login(cookie, password):\n    jar['Cookie'] = cookie\n",
        'headers = {"Cookie": f"session={token}"}',
        'headers["Cookie"] = "session=" + sid',
        "document.cookie = 'theme=darkmode; path=/'",
        "curl -b cookies.txt https://x",
        "Rows are identified by 'email' in this table.",
        "CREATE USER bob IDENTIFIED BY '<password>';",
        "| password | string |\n| api_key | --api-key |\n| max_tokens | 4096abcdefghijklmnop |",
        "| Parameter | Type |\n| password | str |",
    ],
)
def test_ordinary_text_is_kept(text: str) -> None:
    assert redact_content(text) == (text, 0)
