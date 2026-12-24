"use strict";
// The reload button, with a stand-in for the VS Code API and a real extensions.json.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");

test("an update while the window is open shows the button, asks once, and reloads", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval"] });
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "siftctx-ext-"));
  const registry = path.join(dir, "extensions.json");
  const write = (version) =>
    fs.writeFileSync(registry, JSON.stringify([{ identifier: { id: "siftctx.siftctx" }, version }]));
  const items = {};
  const ran = [];
  const asked = [];
  const registered = {};
  const disposable = { dispose() {} };
  const vscode = {
    StatusBarAlignment: { Right: 2 },
    ThemeColor: class {},
    MarkdownString: class {},
    EventEmitter: class {
      fire() {}
    },
    env: { appName: "Visual Studio Code" },
    window: {
      createOutputChannel: () => disposable,
      createStatusBarItem: (id) =>
        (items[id] = { shown: false, show() { this.shown = true; }, hide() { this.shown = false; }, dispose() {} }),
      createTreeView: () => ({ ...disposable, onDidChangeVisibility: () => disposable }),
      showInformationMessage: async (message, button) => (asked.push(message), button),
      showErrorMessage: () => {},
    },
    commands: {
      registerCommand: (id, fn) => ((registered[id] = fn), disposable),
      executeCommand: async (id, ...args) => {
        ran.push([id, ...args]);
        if (registered[id]) await registered[id](...args);
      },
    },
    workspace: { getConfiguration: () => ({ get: () => undefined }), onDidChangeConfiguration: () => disposable },
  };
  const load = Module._load;
  Module._load = (name, ...rest) => (name === "vscode" ? vscode : load(name, ...rest));
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    throw new Error("Siftctx isn't running");
  };
  const file = require.resolve("../extension");
  delete require.cache[file];
  const ext = require(file);
  const memory = {};
  const context = {
    extensionUri: { fsPath: path.join(dir, "siftctx.siftctx-0.6.0") },
    extension: { id: "siftctx.siftctx", packageJSON: { version: "0.6.0" } },
    globalState: { get: (k) => memory[k], update: async (k, v) => void (memory[k] = v) },
    subscriptions: [],
  };
  const settle = () => new Promise((r) => setTimeout(r, 60));
  const tick = async () => (t.mock.timers.tick(3_600_000), settle());
  try {
    write("0.6.0");
    ext.activate(context);
    await settle();
    assert.strictEqual(items["siftctx.reload"].shown, false, "nothing to reload yet");

    write("0.7.0");
    await tick();
    assert.strictEqual(items["siftctx.reload"].shown, true);
    assert.strictEqual(items["siftctx.reload"].command, "siftctx.reloadWindow");
    assert.deepStrictEqual(asked, ["Siftctx extension 0.7.0 is installed. Reload this window to use it."]);
    assert.ok(ran.some(([id]) => id === "workbench.action.reloadWindow"), "the button reloads the window");

    await tick();
    assert.strictEqual(asked.length, 1, "asked once per version");
  } finally {
    ext.deactivate();
    context.subscriptions.forEach((s) => s.dispose && s.dispose());
    Module._load = load;
    globalThis.fetch = realFetch;
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
