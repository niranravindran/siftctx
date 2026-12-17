"use strict";
// Shows Siftctx savings in the editor's status bar. Reads only the local
// Siftctx service (127.0.0.1); nothing is sent anywhere else.
const vscode = require("vscode");
const { describe, readSettings, localUrl } = require("./format");

let item;
let timer;
let disposed = false;
const COMMANDS = [
  "siftctx.openDashboard",
  "siftctx.refresh",
  "siftctx.openSettings",
  "siftctx.openAccounts",
];

function settings() {
  const c = vscode.workspace.getConfiguration("siftctx");
  return readSettings((key) => c.get(key));
}

async function fetchStatus(port) {
  try {
    const res = await fetch(localUrl(port, "/siftctx/api/dashboard?range=today"), {
      signal: AbortSignal.timeout(3000),
    });
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

async function refresh() {
  const { port } = settings();
  const view = describe(await fetchStatus(port));
  if (disposed) return;
  item.text = view.text;
  const tip = new vscode.MarkdownString(view.tooltip, true);
  // Only our own commands can run from the panel's links.
  tip.isTrusted = { enabledCommands: COMMANDS };
  item.tooltip = tip;
  item.backgroundColor =
    view.on && !view.warn ? undefined : new vscode.ThemeColor("statusBarItem.warningBackground");
}

function schedule() {
  clearInterval(timer);
  timer = setInterval(refresh, settings().every * 1000);
}

function activate(context) {
  item = vscode.window.createStatusBarItem("siftctx.status", vscode.StatusBarAlignment.Right, 100);
  item.name = "Siftctx savings";
  item.command = "siftctx.openDashboard";
  item.text = "$(pulse) siftctx";
  item.show();
  context.subscriptions.push(
    item,
    vscode.commands.registerCommand("siftctx.openDashboard", () =>
      vscode.env.openExternal(vscode.Uri.parse(localUrl(settings().port, "/siftctx"))),
    ),
    vscode.commands.registerCommand("siftctx.refresh", refresh),
    vscode.commands.registerCommand("siftctx.openSettings", () =>
      vscode.env.openExternal(vscode.Uri.parse(localUrl(settings().port, "/siftctx#settings"))),
    ),
    vscode.commands.registerCommand("siftctx.openAccounts", () =>
      vscode.env.openExternal(vscode.Uri.parse(localUrl(settings().port, "/siftctx#accounts"))),
    ),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("siftctx")) {
        schedule();
        refresh();
      }
    }),
    { dispose: deactivate },
  );
  refresh();
  schedule();
}

function deactivate() {
  disposed = true;
  clearInterval(timer);
}

module.exports = { activate, deactivate };
