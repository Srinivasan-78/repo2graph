#!/usr/bin/env node
// SPDX-FileCopyrightText: 2026 Srinivasan Vijayaraghavan <srinivasan.shyam2000@gmail.com>
// SPDX-License-Identifier: MIT
"use strict";

// npx launcher for the Python `repo2graph-mcp` console script (PyPI:
// `repo2graph[mcp]`). stdio is the MCP transport, so every message this script
// prints goes to stderr.
//
// Resolution order, matching docs/mcp.md:
//   1. `uvx --from "repo2graph[mcp]" repo2graph-mcp <args>`
//   2. `repo2graph-mcp` already on PATH
//   3. `pipx run --spec "repo2graph[mcp]" repo2graph-mcp <args>`
//   4. otherwise print install instructions and exit 1; never install anything.

const { spawn } = require("node:child_process");
const path = require("node:path");
const fs = require("node:fs");

const PACKAGE_SPEC = "repo2graph[mcp]";
const CONSOLE_SCRIPT = "repo2graph-mcp";

function resolveCommand(cmd) {
  // A PATH walk, not `cmd --version` (not a promised contract). Returns the
  // resolved path because `run()` needs its extension.
  const pathEnv = process.env.PATH || process.env.Path || "";
  const dirs = pathEnv.split(path.delimiter).filter(Boolean);
  const isWindows = process.platform === "win32";
  const exts = isWindows
    ? (process.env.PATHEXT || ".COM;.EXE;.BAT;.CMD").split(";").filter(Boolean)
    : [""];
  for (const dir of dirs) {
    for (const ext of exts) {
      const candidate = path.join(dir, cmd + ext);
      try {
        const st = fs.statSync(candidate);
        if (st.isFile()) return candidate;
      } catch {
        // not found here, keep looking
      }
    }
  }
  return null;
}

// cmd.exe metacharacters. A resolved path or a forwarded argument containing
// one of these cannot be passed through `shell: true` unquoted.
const CMD_UNSAFE_RE = /[&|<>^"%!()\s]/;

function quoteForCmd(arg) {
  // Double quotes stop cmd.exe splitting on whitespace and treating &|<>^ as
  // operators. `%`, `!` and `"` cannot be escaped on a `shell: true` line, so
  // `run()` refuses them; an embedded `"` is refused here too. Trailing
  // backslashes are doubled so the C runtime does not read `\"` as a literal
  // quote and merge this argument with the next.
  const s = String(arg);
  if (s.includes('"')) {
    throw new Error(`cannot quote an argument containing '"' for cmd.exe: ${s}`);
  }
  return `"${s.replace(/(\\+)$/, "$1$1")}"`;
}

function run(resolved, args) {
  // Node >= 18.20 / 20.12 refuses to spawn a `.cmd`/`.bat` without
  // `shell: true` (EINVAL, the CVE-2024-27980 fix), and uvx/pipx are often
  // installed as batch shims. Everything else is spawned with no shell.
  const ext = path.extname(resolved).toLowerCase();
  const needsShell =
    process.platform === "win32" && (ext === ".cmd" || ext === ".bat");

  let cmd = resolved;
  let spawnArgs = args;
  const options = { stdio: "inherit" };

  if (needsShell) {
    const unquotable = [resolved, ...args].find((a) => /[%!"]/.test(String(a)));
    if (unquotable !== undefined) {
      process.stderr.write(
        `repo2graph-mcp: cannot safely run the batch shim '${resolved}' because ` +
          `'${unquotable}' contains '%', '!', or quotes, which cmd.exe cannot safely escape.\n` +
          `Install uv (which ships a real uvx.exe) or run ` +
          `${CONSOLE_SCRIPT} directly instead.\n`
      );
      process.exit(1);
    }
    options.shell = true;
    cmd = quoteForCmd(resolved);
    spawnArgs = args.map((a) =>
      // An empty argument must be quoted or cmd.exe drops it.
      String(a) === "" || CMD_UNSAFE_RE.test(String(a)) ? quoteForCmd(a) : String(a)
    );
  }

  // Asynchronous, so this process can react to a signal while the server runs:
  // a client that stops only the launcher must not leave the server behind.
  const child = spawn(cmd, spawnArgs, options);

  child.on("error", (err) => {
    process.stderr.write(
      `repo2graph-mcp: failed to run ${resolved}: ${err.message}\n`
    );
    process.exit(1);
  });

  const forward = (signal) => {
    // On Windows a console Ctrl-C already reaches the child, and `kill()` is an
    // immediate TerminateProcess, so SIGINT is only waited out there.
    if (!(process.platform === "win32" && signal === "SIGINT")) child.kill(signal);
  };
  const signals = ["SIGINT", "SIGTERM", "SIGHUP"];
  for (const signal of signals) process.on(signal, forward);

  child.on("exit", (code, signal) => {
    if (signal) {
      // Die of the same signal, so the parent sees why the server ended.
      for (const s of signals) process.removeListener(s, forward);
      process.kill(process.pid, signal);
      return;
    }
    process.exit(code === null ? 1 : code);
  });
}

function main() {
  const forwardedArgs = process.argv.slice(2);

  const uvx = resolveCommand("uvx");
  if (uvx) {
    run(uvx, ["--from", PACKAGE_SPEC, CONSOLE_SCRIPT, ...forwardedArgs]);
    return;
  }

  const direct = resolveCommand(CONSOLE_SCRIPT);
  if (direct) {
    run(direct, forwardedArgs);
    return;
  }

  const pipx = resolveCommand("pipx");
  if (pipx) {
    run(pipx, ["run", "--spec", PACKAGE_SPEC, CONSOLE_SCRIPT, ...forwardedArgs]);
    return;
  }

  process.stderr.write(
    [
      "repo2graph-mcp: no working Python launcher found on PATH.",
      "",
      "This package is a thin npx launcher; the actual MCP server is Python.",
      "Install one of the following, then re-run this command:",
      "",
      "  - uv (recommended, no separate install step after this):",
      "      https://docs.astral.sh/uv/getting-started/installation/",
      "  - pipx:",
      "      https://pipx.pypa.io/stable/installation/",
      "  - pip, then run the server directly instead of through npx:",
      `      pip install "${PACKAGE_SPEC}"`,
      `      ${CONSOLE_SCRIPT} <path-to-your-project>`,
      "",
      "Full install and client configuration:",
      "  https://github.com/Srinivasan-78/repo2graph/blob/main/docs/mcp.md",
      "",
    ].join("\n")
  );
  process.exit(1);
}

main();
