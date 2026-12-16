"""The golden prompts (tests/golden/mcp_prompts.json) against the server itself.

CI asks the same prompts of every package: pip, uvx, pipx, npm and the container
image (`scripts/mcp_roundtrip.py`). Here they run without a package, over each way
a client reaches the server: a direct call, stdio and SSE.
"""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import mcp_roundtrip

PROMPTS = json.loads(mcp_roundtrip.PROMPTS.read_text(encoding="utf8"))
SERVER = [sys.executable, "-m", "repo2graph.mcp"]


@pytest.fixture
def sample():
    repo = mcp_roundtrip.sample_repo()
    yield repo
    shutil.rmtree(repo, ignore_errors=True)


def _check(prompt: dict, text: str) -> None:
    missing = [want for want in prompt["expect"] if want not in text]
    assert not missing, f"{prompt['tool']} {prompt['arguments']}: missing {missing}\n{text}"


def test_every_tool_that_reads_code_has_a_golden_prompt():
    from repo2graph.mcp import TOOL_DESCRIPTIONS

    diagnostics = {"repo_cache_stats", "repo_build_status"}
    assert {p["tool"] for p in PROMPTS} == set(TOOL_DESCRIPTIONS) - diagnostics


def test_direct_call_answers_the_golden_prompts(sample):
    from repo2graph.mcp.server import run_tool

    for prompt in PROMPTS:
        _check(prompt, run_tool(Path(sample, ".r2g"), sample, prompt["tool"], prompt["arguments"]))


def test_stdio_server_answers_the_golden_prompts():
    pytest.importorskip("mcp")
    from repo2graph import __version__

    # Not the installed metadata: a release tests the bumped tree before reinstalling it.
    command = ["mcp_roundtrip.py", "--version", __version__, *SERVER]
    assert mcp_roundtrip.main(command) == 0


def test_sse_server_answers_the_golden_prompts(sample):
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def ask() -> None:
        headers = {"Authorization": "Bearer golden"}
        async with sse_client(f"http://127.0.0.1:{port}/sse", headers=headers) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                for prompt in PROMPTS:
                    result = await session.call_tool(prompt["tool"], prompt["arguments"])
                    _check(prompt, "\n".join(c.text for c in result.content))

    server = subprocess.Popen(
        [*SERVER, sample, "--transport", "sse", "--port", str(port)],
        env={**os.environ, "REPO2GRAPH_MCP_AUTH_TOKEN": "golden"},
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert server.poll() is None, f"the server exited {server.returncode}"
                assert time.monotonic() < deadline, "the SSE server never listened"
                time.sleep(0.1)
        asyncio.run(asyncio.wait_for(ask(), 120))
    finally:
        server.kill()
        server.wait(timeout=30)
