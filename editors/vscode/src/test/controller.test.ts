// Which folder commands act on, unsaved edits, removed folders and index
// status, with `vscode`, the CLI and the server all stood in for.

import * as assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { after, test, type TestContext } from "node:test";
import * as cli from "../core/cli";
import { McpClient } from "../core/mcpClient";
import { type Neighbourhood, SymbolNavigator } from "../core/neighbourhood";

const disposable = () => ({ dispose() {} });
const uriOf = (file: string, scheme = "file") => ({ scheme, fsPath: file, toString: () => `${scheme}:${file}` });

const world = {
  folders: [] as Array<{ uri: ReturnType<typeof uriOf> }>,
  commands: new Map<string, () => unknown>(),
  provider: undefined as any,
  removed: (_event: { removed: unknown[] }) => {},
  warnings: [] as string[],
  infos: [] as string[],
};

const window = {
  activeTextEditor: undefined as unknown,
  createOutputChannel: () => ({ appendLine() {}, append() {}, show() {}, dispose() {} }),
  registerWebviewViewProvider: (_id: string, p: unknown) => ((world.provider = p), disposable()),
  onDidChangeTextEditorSelection: disposable,
  onDidChangeActiveTextEditor: disposable,
  showWarningMessage: async (m: string) => void world.warnings.push(m),
  showInformationMessage: async (m: string) => void world.infos.push(m),
  showErrorMessage: async (m: string) => void world.warnings.push(`error: ${m}`),
  withProgress: (_options: unknown, task: () => unknown) => task(),
};

const vscode = {
  window,
  ProgressLocation: { Notification: 15 },
  commands: {
    registerCommand: (id: string, fn: () => unknown) => (world.commands.set(id, fn), disposable()),
  },
  workspace: {
    get workspaceFolders() {
      return world.folders;
    },
    getConfiguration: () => ({ get: (_key: string, fallback: unknown) => fallback }),
    getWorkspaceFolder: (uri: { fsPath: string }) =>
      world.folders.find((f) => uri.fsPath === f.uri.fsPath || uri.fsPath.startsWith(f.uri.fsPath + path.sep)),
    onDidChangeConfiguration: disposable,
    onDidSaveTextDocument: disposable,
    onDidChangeWorkspaceFolders: (fn: (event: { removed: unknown[] }) => void) => ((world.removed = fn), disposable()),
  },
};

const Module = require("node:module");
const load = Module._load;
Module._load = function (request: string, ...rest: unknown[]) {
  return request === "vscode" ? vscode : load.call(this, request, ...rest);
};
after(() => (Module._load = load));

function folder(t: TestContext, indexed: boolean) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "r2g-ctl-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  if (indexed) {
    fs.mkdirSync(path.join(root, ".r2g", "agent"), { recursive: true });
    for (const name of ["manifest.json", "chunks.jsonl"]) {
      fs.writeFileSync(path.join(root, ".r2g", "agent", name), "");
    }
  }
  return { root, uri: uriOf(root) };
}

const editor = (file: string, isDirty = false, scheme = "file") => ({
  document: { uri: uriOf(file, scheme), isDirty },
  selection: { active: { line: 0 } },
});

const model: Neighbourhood = {
  node: { node_id: "sym:a.py::f", name: "f", qualname: "f", kind: "function", path: "a.py", start_line: 1, end_line: 2, lang: "python" },
  enclosing: [],
  sections: [],
  cochange: [],
  truncated: false,
  cochangeTruncated: false,
  nextCursor: null,
  notes: [],
  stale: false,
};

function start(t: TestContext, folders: Array<{ uri: ReturnType<typeof uriOf> }>) {
  world.folders = folders;
  world.warnings.length = 0;
  world.infos.length = 0;
  window.activeTextEditor = undefined;
  const runs: string[][] = [];
  let stdout = "";
  let code = 0;
  t.mock.method(cli, "run", async (_command: string, args: string[]) => {
    runs.push(args);
    return { code, stdout, stderr: "" };
  });
  const servers = { disposed: 0 };
  t.mock.method(McpClient, "start", async () => ({ alive: true, onExit() {}, dispose: () => void servers.disposed++ }));
  t.mock.method(SymbolNavigator.prototype, "at", async () => model);
  const subscriptions: Array<{ dispose(): void }> = [];
  require("../extension").activate({ subscriptions });
  t.after(() => subscriptions.forEach((s) => s.dispose()));
  const pages: string[] = [];
  world.provider.view = { visible: true, webview: { postMessage: (m: { html: string }) => pages.push(m.html) } };
  return {
    runs,
    pages,
    servers,
    reply: (nextCode: number, nextStdout: string) => ((code = nextCode), (stdout = nextStdout)),
    command: (name: string) => Promise.resolve(world.commands.get(`repo2graph.${name}`)!()),
  };
}

test("commands act on the folder the view shows when focus is not on a file", async (t) => {
  const a = folder(t, true);
  const b = folder(t, false);
  const app = start(t, [a, b]);
  window.activeTextEditor = editor(path.join(b.root, "b.py"));
  await app.command("refresh");
  assert.match(app.pages.at(-1)!, /No repo2graph index yet/);

  for (const focus of [undefined, editor("log", false, "output")]) {
    window.activeTextEditor = focus;
    app.runs.length = 0;
    await app.command("buildIndex");
    assert.deepEqual(app.runs.map((r) => r.slice(0, 2)), [["build", b.root]]);
  }
});

test("with several folders and none shown, a command says so instead of picking one", async (t) => {
  const app = start(t, [folder(t, true), folder(t, true)]);
  await app.command("buildIndex");
  await app.command("indexStatus");
  assert.deepEqual(app.runs, []);
  assert.equal(world.warnings.length, 2);
  assert.match(world.warnings[0], /open a file/);
});

test("unsaved edits are noted on the neighbourhood, and only then", async (t) => {
  const a = folder(t, true);
  const app = start(t, [a]);
  window.activeTextEditor = editor(path.join(a.root, "a.py"), true);
  await app.command("refresh");
  assert.match(app.pages.at(-1)!, /unsaved changes/);
  window.activeTextEditor = editor(path.join(a.root, "a.py"));
  await app.command("refresh");
  assert.doesNotMatch(app.pages.at(-1)!, /unsaved changes/);
});

test("removing a workspace folder stops its server and drops its view", async (t) => {
  const a = folder(t, true);
  const b = folder(t, true);
  const app = start(t, [a, b]);
  window.activeTextEditor = editor(path.join(a.root, "a.py"));
  await app.command("refresh");
  window.activeTextEditor = undefined;
  world.folders = [b];
  world.removed({ removed: [a] });
  assert.equal(app.servers.disposed, 1);
  assert.match(app.pages.at(-1)!, /Place the cursor/);
});

test("index status warns about an incomplete index and reads a damaged one's report", async (t) => {
  const a = folder(t, true);
  const app = start(t, [a]);
  const report = (index: object) =>
    JSON.stringify({
      index: { path: ".r2g", created_at: null, age_seconds: 1, ...index },
      source: { path: ".", commit: null, short_commit: null },
      contents: { files_parsed: 1, symbols: 2, nodes: 3, edges: 2 },
      freshness: { status: "current", reasons: [], notes: [], counts: { added: 0, removed: 0, modified: 0 } },
    });
  app.reply(0, report({ intact: true, incomplete: true, limits_hit: { nodes_dropped: 1 } }));
  await app.command("indexStatus");
  assert.match(world.warnings.at(-1)!, /incomplete \(nodes_dropped=1\)/);
  app.reply(1, report({ intact: false, incomplete: false, limits_hit: {} }));
  await app.command("indexStatus");
  assert.match(world.warnings.at(-1)!, /damaged/);
  assert.equal(world.infos.length, 0);
});

test("a build that ends while focus is off the editor does not leave the view building", async (t) => {
  const a = folder(t, false);
  const app = start(t, [a]);
  window.activeTextEditor = editor(path.join(a.root, "a.py"));
  await app.command("refresh");
  window.activeTextEditor = undefined;
  app.reply(1, "");
  await app.command("buildIndex");
  assert.match(app.pages.at(-1)!, /No repo2graph index yet/);
  assert.doesNotMatch(app.pages.at(-1)!, /Building/i);
});
