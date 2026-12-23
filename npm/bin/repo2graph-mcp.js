#!/usr/bin/env node
// SPDX-FileCopyrightText: 2026 Srinivasan Vijayaraghavan <srinivasan.shyam2000@gmail.com>
// SPDX-License-Identifier: MIT
"use strict";

// npx launcher for the Python `repo2graph-mcp` console script (PyPI:
// `repo2graph[mcp]`). stdio is the MCP transport, so every message this script
// prints goes to stderr.
//
// Resolution order, matching docs/mcp.md:
//   1. `uvx --from PACKAGE_SPEC repo2graph-mcp <args>` (this release, pinned)
//   2. `repo2graph-mcp` already on PATH
//   3. `python -P -m repo2graph.mcp`, when pip installed it off PATH
//   4. `pipx run --spec PACKAGE_SPEC repo2graph-mcp <args>`
//   5. otherwise print install instructions and exit 1; never install anything.

const { spawn, spawnSync } = require("node:child_process");
const path = require("node:path");
const fs = require("node:fs");

// Pinned to this package's own version; scripts/version_surfaces.py bumps it.
const PACKAGE_SPEC = "repo2graph[mcp]==5.3.0";
const CONSOLE_SCRIPT = "repo2graph-mcp";

// npx, pnpm, bunx and `npm install -g` put this launcher on PATH under the
// server's own name. Running that would start this file again, without end.
// Runners use `node_modules/.bin`; a global install is a symlink, which reads as
// this file, or a script that names it.
function isThisLauncher(candidate) {
  if (path.dirname(candidate).endsWith(path.join("node_modules", ".bin"))) return true;
  try {
    return fs.readFileSync(candidate).includes("repo2graph-mcp.js");
  } catch {
    return false;
  }
}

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
        if (st.isFile() && !(cmd === CONSOLE_SCRIPT && isThisLauncher(candidate))) {
          return candidate;
        }
      } catch {
        // not found here, keep looking
      }
    }
  }
  return null;
}

function resolvePythonWithServer() {
  // `pip install --user`, and pip on Windows, often leave the console script in
  // a directory that is not on PATH. `-P` (Python 3.11+, as repo2graph needs)
  // keeps a `repo2graph/` in the current directory from being run instead.
  const probe =
    "import sys; from importlib.util import find_spec as f; " +
    "sys.exit(0 if f('mcp') and f('repo2graph.mcp') else 1)";
  for (const name of ["python3", "python", "py"]) {
    const python = resolveCommand(name);
    if (!python) continue;
    // pyenv-win's python is a batch file, which needs a shell: see `run()`.
    const shell = /\.(cmd|bat)$/i.test(python);
    const quote = shell ? quoteForCmd : String;
    const found = spawnSync(quote(python), ["-P", "-c", quote(probe)], {
      stdio: "ignore",
      shell,
      timeout: 10000, // a Python that hangs at startup must not hide pipx
    });
    if (found.status === 0) return python;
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

  // The variable stops a shim `isThisLauncher` cannot read, such as a global bun
  // install's .exe.
  const direct = process.env.REPO2GRAPH_MCP_LAUNCHER ? null : resolveCommand(CONSOLE_SCRIPT);
  if (direct) {
    process.env.REPO2GRAPH_MCP_LAUNCHER = "1";
    run(direct, forwardedArgs);
    return;
  }

  const python = resolvePythonWithServer();
  if (python) {
    run(python, ["-P", "-m", "repo2graph.mcp", ...forwardedArgs]);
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
