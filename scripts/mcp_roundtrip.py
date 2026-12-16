#!/usr/bin/env python3
"""Ask a packaged MCP server the golden prompts, over a real stdio session.

The test suite imports `repo2graph.mcp` directly, so it cannot notice an install
without the `mcp` extra (the Glama build failure). This imports nothing from
repo2graph: it spawns the installed executable and speaks JSON-RPC over its
pipes, as a third-party host would.

The prompts and what each answer must contain are in tests/golden/mcp_prompts.json,
and are the same for every package: pip, npm and the container image.

Usage:
    python scripts/mcp_roundtrip.py [--version X.Y.Z] [server command ...]

`{repo}` in the command becomes the sample repository; without it the path is
appended. `--version` is what the server must report, by default the version of
repo2graph installed beside this script.
"""

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PROMPTS = Path(__file__).resolve().parent.parent / "tests" / "golden" / "mcp_prompts.json"

# Per reply: long enough for a cold tree-sitter import plus indexing a
# small repo, short enough that a wedged server fails instead of hanging.
TIMEOUT = 120

SAMPLE = {
    "pkg/__init__.py": "VERSION = '1.0'\n",
    "pkg/service.py": (
        "ROUTES = {'/health': 'ok'}\n\n\ndef handle(request):\n    return ROUTES.get(request)\n"
    ),
    "pkg/app.py": (
        "from pkg.service import handle\n\n\ndef main():\n    return handle('/health')\n"
    ),
}


def sample_repo() -> str:
    """Materialise a tiny repository for the server to index."""
    root = tempfile.mkdtemp(prefix="r2g-roundtrip-")
    for rel, text in SAMPLE.items():
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf8", newline="\n") as fh:
            fh.write(text)
    return root


def default_executable() -> str:
    """Where `uv sync` / `pip install -e .` puts the console script."""
    binary = "Scripts" if os.name == "nt" else "bin"
    name = "repo2graph-mcp.exe" if os.name == "nt" else "repo2graph-mcp"
    local = os.path.join(".venv", binary, name)
    return local if os.path.exists(local) else "repo2graph-mcp"


class Session:
    """One stdio JSON-RPC session against the server process."""

    def __init__(self, command: list[str]):
        # Resolved, because Windows does not find `npx.cmd` by its bare name.
        program = shutil.which(command[0]) or command[0]
        self.proc = subprocess.Popen(
            [program, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self._id = 0
        # A reader thread, so a reply can be awaited with a timeout on every
        # platform (select() does not work on Windows pipes).
        self._lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in iter(self.proc.stdout.readline, b""):
            self._lines.put(line)
        self._lines.put(b"")  # EOF

    def send(self, method: str, params: dict | None = None, notify: bool = False) -> dict | None:
        """Send one frame; return the parsed response unless it is a notification."""
        frame: dict = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self._id += 1
            frame["id"] = self._id
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(frame) + "\n").encode())
        self.proc.stdin.flush()
        if notify:
            return None
        # One deadline for the reply: a notification every minute must not
        # restart the wait, or a server that never answers is never reported.
        deadline = time.monotonic() + TIMEOUT
        while True:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:  # a queue kept full of notifications never raises Empty
                    raise queue.Empty
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise SystemExit(f"no reply to {method!r} within {TIMEOUT}s") from None
            if not line:
                raise SystemExit(
                    f"the server closed stdout without answering {method!r}; "
                    f"exit code {self.proc.poll()}"
                )
            reply = json.loads(line)
            # Skip server-initiated notifications and requests; only our reply counts.
            if reply.get("id") == self._id and "method" not in reply:
                return reply

    def close(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
            self.proc.terminate()
            self.proc.wait(timeout=30)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.kill()


def ask(command: list[str], version: str | None) -> int:
    """One session: handshake, then every golden prompt. Return 0 on success."""
    session = Session(command)
    try:
        reply = session.send(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "roundtrip", "version": "1"},
            },
        )
        info = reply["result"]["serverInfo"]
        print("serverInfo:", info)
        if info["name"] != "repo2graph":
            print(f"::error::serverInfo.name is {info['name']!r}")
            return 1

        # The server must report *its* version. Left unset, the MCP SDK fills
        # this in from its own package, so clients are told repo2graph is
        # whatever release of `mcp` happens to be installed.
        from importlib.metadata import version as package_version

        expected = version or package_version("repo2graph")
        if info.get("version") != expected:
            print(
                f"::error::serverInfo.version is {info.get('version')!r}, expected "
                f"{expected!r} -- the wrong package, or the SDK version leaking through"
            )
            return 1

        session.send("notifications/initialized", notify=True)

        names = [t["name"] for t in session.send("tools/list")["result"]["tools"]]
        print("tools:", names)
        prompts = json.loads(PROMPTS.read_text(encoding="utf8"))
        # The first prompt triggers the on-demand build, the one slow path a
        # host's first call takes.
        failed = 0
        for prompt in prompts:
            label = f"{prompt['tool']} {json.dumps(prompt['arguments'])}"
            result = session.send(
                "tools/call", {"name": prompt["tool"], "arguments": prompt["arguments"]}
            ).get("result", {})
            text = "\n".join(c.get("text", "") for c in result.get("content", []))
            missing = [want for want in prompt["expect"] if want not in text]
            if result.get("isError") or missing:
                failed += 1
                print(f"::error::{label}: missing {missing}\n{text}")
            else:
                print(f"ok: {label}")
        if failed:
            print(f"{failed} of {len(prompts)} golden prompts failed")
            return 1
    finally:
        session.close()
    return 0


def main(argv: list[str]) -> int:
    """Run the round trip; return 0 on success."""
    parser = argparse.ArgumentParser(description="Ask a packaged MCP server the golden prompts.")
    parser.add_argument("--version", help="version the server must report")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="server command")
    args = parser.parse_args(argv[1:])

    repo = sample_repo()
    command = args.command or [default_executable()]
    if not any("{repo}" in part for part in command):
        command = [*command, "{repo}"]
    command = [part.replace("{repo}", repo) for part in command]
    print(f"command: {command}")

    try:
        # Twice: the first session builds the index and the next must accept it. A
        # container that loses its provenance key refuses its own index there.
        for session in ("first", "second"):
            print(f"{session} session")
            if ask(command, args.version):
                return 1
    finally:
        shutil.rmtree(repo, ignore_errors=True)

    print("stdio round trip ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
