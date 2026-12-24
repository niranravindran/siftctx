"use strict";
// The reload button, with a stand-in for the VS Code API and a real extensions.json.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");

/** Activate the extension as 0.6.0. `answer` picks from the message; `memory` is what
 * the editor remembers from earlier windows. */
async function withWindow(t, { answer, memory = {} }, check) {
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
      showInformationMessage: async (message, button) => (asked.push(message), answer(button)),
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
  const context = {
    extensionUri: { fsPath: path.join(dir, "siftctx.siftctx-0.6.0") },
    extension: { id: "siftctx.siftctx", packageJSON: { version: "0.6.0" } },
    globalState: { get: (k) => memory[k], update: async (k, v) => void (memory[k] = v) },
    subscriptions: [],
  };
  const settle = () => new Promise((r) => setTimeout(r, 60));
  // An hour passes. Waits for the button rather than a fixed time: file reads can be slow in CI.
  const tick = async () => {
    t.mock.timers.tick(3_600_000);
    for (let i = 0; i < 100 && !items["siftctx.reload"].shown; i++) await settle();
    await settle();
  };
  try {
    write("0.6.0");
    ext.activate(context);
    await settle();
    const reloaded = () => ran.some(([id]) => id === "workbench.action.reloadWindow");
    await check({ button: items["siftctx.reload"], asked, reloaded, write, tick });
  } finally {
    ext.deactivate();
    context.subscriptions.forEach((s) => s.dispose && s.dispose());
    Module._load = load;
    globalThis.fetch = realFetch;
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test("an update while the window is open shows the button, asks once, and reloads", (t) =>
  withWindow(t, { answer: (button) => button }, async ({ button, asked, reloaded, write, tick }) => {
    assert.strictEqual(button.shown, false, "nothing to reload yet");

    write("0.7.0");
    await tick();
    assert.strictEqual(button.shown, true);
    assert.strictEqual(button.command, "siftctx.reloadWindow");
    assert.deepStrictEqual(asked, ["Siftctx extension 0.7.0 is installed. Reload this window to use it."]);
    assert.ok(reloaded(), "the button reloads the window");

    await tick();
    assert.strictEqual(asked.length, 1, "asked once per version");
  }));

test("dismissing the message never reloads, and the button stays", (t) =>
  withWindow(t, { answer: () => undefined }, async ({ button, asked, reloaded, write, tick }) => {
    write("0.7.0");
    await tick();
    assert.strictEqual(asked.length, 1);
    assert.strictEqual(reloaded(), false);
    assert.strictEqual(button.shown, true);
  }));

test("a version another window already asked about shows only the button", (t) =>
  withWindow(t, { answer: (button) => button, memory: { reloadAsked: "0.7.0" } }, async ({ button, asked, reloaded, write, tick }) => {
    write("0.7.0");
    await tick();
    assert.strictEqual(button.shown, true);
    assert.deepStrictEqual(asked, []);
    assert.strictEqual(reloaded(), false);
  }));
