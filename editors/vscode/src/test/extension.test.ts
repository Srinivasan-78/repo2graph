// The controller, driven through a stand-in for the `vscode` module.

import * as assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { test } from "node:test";
import { McpClient } from "../core/mcpClient";
import { SymbolNavigator } from "../core/neighbourhood";

test("a late reply does not replace the message for the file now in the editor", async (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "r2g-ext-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  fs.mkdirSync(path.join(root, ".r2g", "agent"), { recursive: true });
  for (const name of ["manifest.json", "chunks.jsonl"]) {
    fs.writeFileSync(path.join(root, ".r2g", "agent", name), "");
  }
  const uri = (file: string) => ({ scheme: "file", fsPath: path.join(root, file) });
  const open = (file: string) => ({ document: { uri: uri(file) }, selection: { active: { line: 0 } } });
  const disposable = () => ({ dispose() {} });

  let provider: any;
  let refresh: () => Promise<void> = async () => {};
  const window = {
    activeTextEditor: open("auth.py"),
    createOutputChannel: () => ({ appendLine() {}, dispose() {} }),
    registerWebviewViewProvider: (_id: string, p: unknown) => ((provider = p), disposable()),
    onDidChangeTextEditorSelection: disposable,
    onDidChangeActiveTextEditor: disposable,
  };
  const vscode = {
    window,
    commands: {
      registerCommand: (id: string, fn: () => Promise<void>) => {
        if (id === "repo2graph.refresh") refresh = fn;
        return disposable();
      },
    },
    workspace: {
      getConfiguration: () => ({ get: (_key: string, fallback: unknown) => fallback }),
      getWorkspaceFolder: () => ({ uri: { fsPath: root, toString: () => root } }),
      onDidChangeConfiguration: disposable,
      onDidSaveTextDocument: disposable,
      onDidChangeWorkspaceFolders: disposable,
    },
  };
  const Module = require("node:module");
  const load = Module._load;
  Module._load = function (request: string, ...rest: unknown[]) {
    return request === "vscode" ? vscode : load.call(this, request, ...rest);
  };
  t.after(() => (Module._load = load));

  let reply: (model: null) => void = () => {};
  t.mock.method(McpClient, "start", async () => ({ alive: true, onExit() {}, dispose() {} }));
  t.mock.method(SymbolNavigator.prototype, "at", () => new Promise((resolve) => (reply = resolve)));

  require("../extension").activate({ subscriptions: [] });
  const pages: string[] = [];
  provider.view = { visible: true, webview: { postMessage: (m: { html: string }) => pages.push(m.html) } };

  const inFlight = refresh();
  await new Promise((resolve) => setImmediate(resolve));
  window.activeTextEditor = open("README.md");
  await refresh();
  reply(null);
  await inFlight;

  assert.equal(pages.length, 1);
  assert.match(pages[0], /does not parse README\.md/);
});
