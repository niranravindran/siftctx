"use strict";
// Siftctx in VS Code: status bar, a side panel (Savings, Accounts, Setup, Help), the
// dashboard in an editor tab, and commands. Talks only to the local Siftctx
// service (127.0.0.1); nothing is sent anywhere else. Nothing is installed or run
// without the user asking: commands are typed into a terminal for the user to
// run, and changes ask first. Switching account runs `siftctx <agent> <account>`
// in a new terminal when the user clicks it.
const fs = require("fs");
const os = require("os");
const path = require("path");
const vscode = require("vscode");
const { describe, readSettings, localUrl, waitingVersion } = require("./format");
const { Api, validRef } = require("./api");
const views = require("./views");
const help = require("./help");

const OWN_COMMANDS = [
  "siftctx.openDashboard",
  "siftctx.refresh",
  "siftctx.openSettings",
  "siftctx.openAccounts",
  "siftctx.switchAccount",
  "siftctx.showSetup",
  "siftctx.showView",
  "siftctx.startProxy",
  "siftctx.installSiftctx",
];

let item;
let reloadItem;
let reloadVersion = null; // a newer extension is installed; this window still runs the old one
let timer;
let disposed = false;
let panel;
let output;
let api;
const state = {
  data: null,
  running: false,
  installed: true,
  path: null,
  health: null,
  doctor: undefined, // the agents-and-tools check runs only when asked
  integrations: null,
  editors: null,
  accounts: null,
  update: null,
  setupNodes: [],
};

function settings() {
  const c = vscode.workspace.getConfiguration("siftctx");
  return readSettings((key) => c.get(key));
}

// ---------------------------------------------------------------- trees

class NodeTree {
  constructor(getNodes) {
    this.getNodes = getNodes;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }
  changed() {
    this.emitter.fire(undefined);
  }
  getChildren(node) {
    return node ? node.children || [] : this.getNodes();
  }
  getTreeItem(n) {
    const t = new vscode.TreeItem(
      n.label,
      !n.children
        ? vscode.TreeItemCollapsibleState.None
        : n.collapsed
          ? vscode.TreeItemCollapsibleState.Collapsed
          : vscode.TreeItemCollapsibleState.Expanded,
    );
    t.id = n.id;
    t.description = n.description;
    if (n.tooltip) t.tooltip = n.tooltip;
    t.iconPath = icon(n);
    if (n.action) t.command = { command: "siftctx.item.run", title: "Run", arguments: [n] };
    t.contextValue = n.account ? "account" : n.action && n.action.kind === "cmd" ? "cmd" : "item";
    return t;
  }
}

function icon(n) {
  if (n.status === "ok") return new vscode.ThemeIcon("pass-filled", new vscode.ThemeColor("testing.iconPassed"));
  if (n.status === "todo") return new vscode.ThemeIcon("circle-large-outline", new vscode.ThemeColor("list.warningForeground"));
  if (n.status === "optional") return new vscode.ThemeIcon("circle-large-outline");
  if (n.status === "error") return new vscode.ThemeIcon("error", new vscode.ThemeColor("list.errorForeground"));
  if (n.warn) return new vscode.ThemeIcon(n.icon, new vscode.ThemeColor("list.warningForeground"));
  // Siftctx's own figures carry the logo, in the brand colour.
  if (n.brand) return new vscode.ThemeIcon(n.icon, new vscode.ThemeColor("siftctx.brand"));
  return new vscode.ThemeIcon(n.icon || "info");
}

function helpNodes() {
  return help.HELP.map((g, gi) => ({
    id: `help-${gi}`,
    label: g.label,
    status: "info",
    icon: g.icon,
    collapsed: true,
    children: g.items.map((h, i) => ({
      id: `help-${gi}-${i}`,
      label: h.label,
      tooltip: [h.detail, h.tip].filter(Boolean).join("\n"),
      status: "info",
      icon: h.link ? "link-external" : "play",
      action: h.command ? { kind: "command", command: h.command } : { kind: "link", url: h.link },
    })),
  }));
}

const savingsTree = new NodeTree(() => views.savingsNodes(state.data));
const accountsTree = new NodeTree(() => views.accountNodes(state.accounts, { port: settings().port }));
const setupTree = new NodeTree(() => views.foldDone(state.setupNodes));
const helpTree = new NodeTree(helpNodes);
let setupView;
let accountsView;

// ---------------------------------------------------------------- refresh

function findSiftctx() {
  return help.findSiftctx(process.env, os.homedir(), process.platform, (p) => {
    try {
      return fs.statSync(p).isFile();
    } catch {
      return false;
    }
  });
}

function rebuildSetup() {
  state.setupNodes = views.setupNodes({
    installed: state.installed,
    path: state.path,
    running: state.running,
    health: state.health,
    doctor: state.doctor,
    quickDoctor: api.supports("quickDoctor"),
    integrations: state.integrations,
    editors: state.editors,
    update: state.update,
    appKey: views.appKey(vscode.env.appName),
  });
  setupTree.changed();
}

/** The integrations and editors lists: file reads on the proxy's side, no agent
 * processes. Only routes the running version has (api.js checks). */
async function loadSetup() {
  if (!state.running) return rebuildSetup();
  const safe = (p) => p.catch(() => null);
  const [integrations, editors] = await Promise.all([safe(api.integrations()), safe(api.editors())]);
  state.integrations = integrations && integrations.items;
  state.editors = editors;
  if (!disposed) rebuildSetup();
}

/** Accounts and their limits: only while the view is open, or when switching. */
async function loadAccounts() {
  if (!state.running) state.accounts = null;
  else state.accounts = await api.accounts().catch((err) => ({ error: err.message }));
  if (!disposed) accountsTree.changed();
}

let doctorRun = null;

/** "Check agents and tools": the doctor without network checks. It runs the agents'
 * own commands (`claude mcp list` …), so only when the user asks; one at a time. */
function checkSetup() {
  if (!state.running) return refreshAll();
  api.need("quickDoctor");
  if (!doctorRun) {
    state.doctor = null;
    rebuildSetup();
    doctorRun = api
      .doctor(false)
      .then((d) => (state.doctor = d))
      .catch((err) => (state.doctor = { error: err.message }))
      .finally(() => {
        doctorRun = null;
        rebuildSetup();
        paint();
      });
  }
  return doctorRun;
}

async function refreshStatus() {
  const data = await api.dashboard();
  if (disposed) return false;
  const wasRunning = state.running;
  state.data = data;
  state.running = Boolean(data);
  if (state.running) {
    // Before anything else is called: the version decides which routes exist.
    state.health = await api.health().catch(() => null);
    state.installed = true;
  } else {
    api.setVersion(null);
    state.health = null;
    state.doctor = undefined;
    state.update = null;
    state.path = findSiftctx();
    state.installed = Boolean(state.path);
  }
  vscode.commands.executeCommand("setContext", "siftctx.running", state.running);
  vscode.commands.executeCommand("setContext", "siftctx.installed", state.installed);
  savingsTree.changed();
  paint();
  return wasRunning !== state.running;
}

function paint() {
  const view = describe(state.data, {
    installed: state.installed,
    needsSetup: views.needsSetup(state.setupNodes),
  });
  item.text = view.text;
  item.accessibilityInformation = { label: view.label, role: "button" };
  const tip = new vscode.MarkdownString(view.tooltip, true);
  tip.supportHtml = true; // only for the muted-colour <span>; names are escaped
  tip.isTrusted = { enabledCommands: OWN_COMMANDS }; // only our own commands run from links
  item.tooltip = tip;
  item.command = view.command;
  item.backgroundColor = view.warn ? new vscode.ThemeColor("statusBarItem.warningBackground") : undefined;
}

async function refreshAll() {
  await refreshStatus();
  await Promise.all([loadSetup(), loadAccounts()]);
  paint();
}

/** After an update the editor keeps running the version this window loaded. Say so:
 * a status bar button until the reload, and one message per version. */
async function checkReload(context) {
  const registry = path.join(path.dirname(context.extensionUri.fsPath), "extensions.json");
  const text = await fs.promises.readFile(registry, "utf8").catch(() => "");
  const version = waitingVersion(text, context.extension.id.toLowerCase(), context.extension.packageJSON.version);
  if (disposed || !version || version === reloadVersion) return;
  reloadVersion = version;
  vscode.commands.executeCommand("setContext", "siftctx.reloadNeeded", true);
  reloadItem.tooltip = `Siftctx extension ${version} is installed. This window still runs ${context.extension.packageJSON.version}.`;
  reloadItem.show();
  if (context.globalState.get("reloadAsked") === version) return;
  await context.globalState.update("reloadAsked", version);
  const pick = await vscode.window.showInformationMessage(
    `Siftctx extension ${version} is installed. Reload this window to use it.`,
    "Reload window",
  );
  if (pick) await vscode.commands.executeCommand("siftctx.reloadWindow");
}

function schedule() {
  clearInterval(timer);
  timer = setInterval(async () => {
    // Started or stopped since last time: the checklist changes too.
    const changed = await refreshStatus();
    if (changed) await loadSetup();
    if (changed || accountsView.visible) await loadAccounts();
    paint();
  }, settings().every * 1000);
}

// ---------------------------------------------------------------- actions

function typeInTerminal(cmd) {
  // Typed, not run: the user reads it and presses Enter.
  const term = vscode.window.createTerminal({ name: "Siftctx" });
  term.show();
  term.sendText(cmd, false);
}

async function copy(cmd) {
  await vscode.env.clipboard.writeText(cmd);
  vscode.window.showInformationMessage(`Copied: ${cmd}`);
}

async function confirm(message, detail, button) {
  const pick = await vscode.window.showInformationMessage(message, { modal: true, detail }, button);
  return pick === button;
}

function showError(err) {
  vscode.window.showErrorMessage(`Siftctx: ${err && err.message ? err.message : err}`);
}

async function runNode(n) {
  const a = n && n.action;
  if (!a) return;
  try {
    if (a.kind === "cmd") {
      const pick = await vscode.window.showInformationMessage(a.cmd, "Type in terminal", "Copy");
      if (pick === "Copy") await copy(a.cmd);
      else if (pick) typeInTerminal(a.cmd);
    } else if (a.kind === "command") {
      await vscode.commands.executeCommand(a.command);
    } else if (a.kind === "link") {
      await vscode.env.openExternal(vscode.Uri.parse(a.url));
    } else if (a.kind === "integration") {
      await changeIntegration(a.key, a.on, a.label, a.help);
    } else if (a.kind === "editor") {
      if (!(await confirm(`${a.verb} the Siftctx extension in ${a.label}?`, "Uses the editor's own command line.", a.verb))) return;
      const r = await withProgress(`${a.verb}ing in ${a.label}…`, () => api.setEditor(a.key, true));
      vscode.window.showInformationMessage(r.message);
      await loadSetup();
    } else if (a.kind === "account") {
      await startAccount(a.account);
    } else if (a.kind === "update") {
      await updateNow(a.latest);
    }
  } catch (err) {
    showError(err);
  }
}

/** Start the agent with this account in a new terminal, in the project's folder. */
async function startAccount(account) {
  const cmd = account && views.accountCommand(account.agent, account.name, settings().port);
  if (!cmd) return;
  const folders = vscode.workspace.workspaceFolders || [];
  let folder = folders[0];
  if (folders.length > 1) {
    folder = await vscode.window.showWorkspaceFolderPick({ placeHolder: `Start ${account.label} in which folder?` });
    if (!folder) return;
  }
  const term = vscode.window.createTerminal({ name: account.label, cwd: folder && folder.uri });
  term.show();
  term.sendText(cmd, true);
}

async function switchAccount() {
  if (!needsRunning()) return;
  state.accounts = await api.accounts();
  accountsTree.changed();
  const add = { label: "$(add) Add or manage accounts…", manage: true };
  const pick = await vscode.window.showQuickPick([...views.accountPicks(views.accountNodes(state.accounts, { port: settings().port })), add], {
    title: "Switch account",
    placeHolder: "Starts the agent with that account in a new terminal",
    matchOnDescription: true,
  });
  if (!pick) return;
  if (pick.manage) await openDashboard("#accounts");
  else await startAccount(pick.account);
}

function withProgress(title, fn) {
  return vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title }, fn);
}

async function changeIntegration(key, on, label, detail) {
  const verb = key.startsWith("connect_") ? (on ? "Connect" : "Disconnect") : on ? "Turn on" : "Turn off";
  if (!(await confirm(`${verb} ${label}?`, detail, verb))) return;
  const r = await withProgress(`${verb}ing…`, () => api.setIntegration(key, on));
  vscode.window.showInformationMessage(r.message);
  state.integrations = r.items;
  rebuildSetup();
  paint();
}

/** The main switch. Works through the terminal too, for when the proxy doesn't answer. */
async function power(on) {
  const r = await api.integrations().catch(() => null);
  const it = r && r.items.find((i) => i.key === "power");
  if (!it) return typeInTerminal(on ? help.ENABLE : help.DISABLE);
  if ((it.state === "on") === on) {
    return vscode.window.showInformationMessage(`Siftctx is already ${on ? "on" : "off"}.`);
  }
  await changeIntegration("power", on, "Siftctx", it.help);
  await refreshAll();
}

async function pickAgent(on) {
  const r = await api.integrations();
  const agents = r.items.filter((i) => i.key.startsWith("connect_") && (i.state === "on") !== on);
  if (!agents.length) {
    vscode.window.showInformationMessage(on ? "Every agent Siftctx can route is already connected." : "No agent is connected.");
    return;
  }
  const pick = await vscode.window.showQuickPick(
    agents.map((i) => ({ label: i.label.split(":")[0], detail: i.help, item: i })),
    { title: on ? "Connect an agent to Siftctx" : "Disconnect an agent from Siftctx" },
  );
  if (pick) await changeIntegration(pick.item.key, on, pick.label, pick.item.help);
}

async function updateNow(latest) {
  if (!(await confirm(`Update Siftctx to ${latest}?`, "Installs the new version, then restarts the proxy.", "Update"))) return;
  await api.update();
  vscode.window.showInformationMessage("Updating Siftctx. The proxy restarts when it's done.");
}

async function openDoc(content, language) {
  const doc = await vscode.workspace.openTextDocument({ content, language });
  await vscode.window.showTextDocument(doc, { preview: true });
}

function needsRunning() {
  if (state.running) return true;
  vscode.window
    .showWarningMessage("Siftctx isn't running on this computer.", "Show setup")
    .then((p) => p && vscode.commands.executeCommand("siftctx.showSetup"));
  return false;
}

// Dashboard in an editor tab: the local page in an iframe. asExternalUri makes it
// reachable when the workspace is remote (SSH, WSL, containers).
async function openDashboard(hash = "") {
  if (!needsRunning()) return;
  const uri = await vscode.env.asExternalUri(vscode.Uri.parse(localUrl(settings().port, "/siftctx")));
  const src = uri.toString(true) + hash;
  const origin = `${uri.scheme}://${uri.authority}`;
  if (!panel) {
    panel = vscode.window.createWebviewPanel("siftctx.dashboard", "Siftctx", vscode.ViewColumn.Active, {
      enableScripts: true,
      retainContextWhenHidden: true,
    });
    panel.iconPath = vscode.Uri.joinPath(extUri, "icon.png");
    panel.onDidDispose(() => (panel = undefined));
  } else {
    panel.reveal();
  }
  const attr = (s) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
  panel.webview.html = `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src ${attr(origin)}; style-src 'unsafe-inline';">
<style>html,body{margin:0;padding:0;height:100%;overflow:hidden}iframe{border:0;width:100%;height:100%}</style>
</head><body><iframe src="${attr(src)}" title="Siftctx dashboard"></iframe></body></html>`;
}

async function openInBrowser(hash = "") {
  if (!needsRunning()) return;
  const uri = await vscode.env.asExternalUri(vscode.Uri.parse(localUrl(settings().port, "/siftctx" + hash)));
  vscode.env.openExternal(uri);
}

function guarded(fn) {
  return async (...args) => {
    try {
      await fn(...args);
    } catch (err) {
      if (err && err.needs) {
        const p = await vscode.window.showWarningMessage(`Siftctx: ${err.message}`, "Check for update");
        if (p) await vscode.commands.executeCommand("siftctx.checkUpdate");
      } else {
        showError(err);
      }
    }
  };
}

const commands = {
  "siftctx.openDashboard": () => openDashboard(),
  "siftctx.openDashboardInBrowser": () => openInBrowser(),
  "siftctx.openSettings": () => openDashboard("#settings"),
  "siftctx.openAccounts": () => openDashboard("#accounts"),
  "siftctx.switchAccount": switchAccount,
  "siftctx.refresh": refreshAll,
  "siftctx.reloadWindow": () => vscode.commands.executeCommand("workbench.action.reloadWindow"),
  "siftctx.checkSetup": checkSetup,
  "siftctx.showView": () => vscode.commands.executeCommand("workbench.view.extension.siftctx"),
  "siftctx.showSetup": () => vscode.commands.executeCommand("siftctx.setup.focus"),
  "siftctx.connectAgent": async () => needsRunning() && pickAgent(true),
  "siftctx.disconnectAgent": async () => needsRunning() && pickAgent(false),
  "siftctx.toggleSettings": async () => {
    if (!needsRunning()) return;
    const picks = views.settingPicks((await api.settings()).settings);
    const chosen = await vscode.window.showQuickPick(picks, {
      canPickMany: true,
      title: "Siftctx features (checked = on)",
      placeHolder: "Check what should be on, then press Enter",
    });
    if (!chosen) return;
    const changes = views.settingChanges(picks, chosen.map((c) => c.key));
    if (!Object.keys(changes).length) return;
    await api.saveSettings(changes);
    const names = picks.filter((p) => p.key in changes).map((p) => `${p.label}: ${changes[p.key] ? "on" : "off"}`);
    vscode.window.showInformationMessage(`Saved. ${names.join("; ")}`);
  },
  "siftctx.searchMemory": async () => {
    if (!needsRunning()) return;
    const q = await vscode.window.showInputBox({ prompt: "Search memories (leave empty for the latest)" });
    if (q === undefined) return;
    const rows = (await api.memories(q)).memories;
    if (!rows.length) return vscode.window.showInformationMessage("No saved memories match.");
    const pick = await vscode.window.showQuickPick(views.memoryPicks(rows), { matchOnDescription: true, matchOnDetail: true });
    if (pick) await openDoc(views.memoryDocument(pick.row), "markdown");
  },
  "siftctx.recentSessions": async () => {
    if (!needsRunning()) return;
    const r = await api.sessions("");
    if (!r.sessions.length) {
      const msg = r.recording
        ? "No sessions recorded yet."
        : "No session notes. Recording is off; turn on Session notes in Siftctx's settings.";
      return vscode.window.showInformationMessage(msg);
    }
    const pick = await vscode.window.showQuickPick(views.sessionPicks(r.sessions), { matchOnDescription: true, matchOnDetail: true });
    if (pick) await openDoc(pick.row.text, "markdown");
  },
  "siftctx.searchOriginals": async () => {
    if (!needsRunning()) return;
    const q = await vscode.window.showInputBox({ prompt: "Search stored tool output" });
    if (!q) return;
    const hits = (await api.searchOriginals(q)).hits;
    if (!hits.length) return vscode.window.showInformationMessage("Nothing stored matches.");
    const pick = await vscode.window.showQuickPick(
      hits.map((h) => ({ label: h.ref, detail: h.snippet.replace(/\s+/g, " "), ref: h.ref })),
      { matchOnDetail: true },
    );
    if (pick) await openDoc((await api.original(pick.ref, q)).text, "plaintext");
  },
  "siftctx.retrieve": async () => {
    if (!needsRunning()) return;
    const raw = await vscode.window.showInputBox({
      prompt: 'Ref from a "[siftctx ref=…]" header',
      validateInput: (v) => (validRef(v) ? null : "Letters, digits, - and _ only"),
    });
    const ref = validRef(raw);
    if (!ref) return;
    const q = await vscode.window.showInputBox({ prompt: "Only the parts matching (optional)" });
    if (q === undefined) return;
    const r = q ? await api.original(ref, q) : await withProgress("Loading the original…", () => api.fullOriginal(ref));
    if (!r.found) return vscode.window.showWarningMessage(`No stored original for ${ref}.`);
    await openDoc(r.text, "plaintext");
  },
  "siftctx.doctor": async () => {
    if (!needsRunning()) return;
    const r = await withProgress("Running the Siftctx health check…", () => api.doctor(true));
    output.clear();
    output.appendLine(`Siftctx health check (siftctx doctor) · ${new Date().toLocaleString()}`);
    output.appendLine("");
    for (const line of views.doctorLines(r.checks)) output.appendLine(line);
    output.show(true);
    state.doctor = r;
    rebuildSetup();
  },
  "siftctx.checkUpdate": async () => {
    if (!needsRunning()) return;
    const u = await withProgress("Checking for a Siftctx update…", () => api.updateInfo(true));
    state.update = u;
    rebuildSetup();
    paint();
    if (u.error) return vscode.window.showWarningMessage(u.error);
    if (!u.update_available) return vscode.window.showInformationMessage(`Siftctx ${u.installed} is up to date.`);
    if (!u.can_update) {
      const p = await vscode.window.showInformationMessage(`Siftctx ${u.latest} is available.`, "Update now");
      if (p) await updateNow(u.latest);
    } else {
      const p = await vscode.window.showInformationMessage(`Siftctx ${u.latest} is available. ${u.can_update}`, "Copy command");
      if (p) await copy(u.command || "siftctx update");
    }
  },
  "siftctx.help": () =>
    vscode.commands.executeCommand("workbench.action.openWalkthrough", "siftctx.siftctx#siftctx.start", false),
  "siftctx.paletteCommands": () => vscode.commands.executeCommand("workbench.action.quickOpen", ">Siftctx: "),
  "siftctx.installSiftctx": () => {
    typeInTerminal(help.INSTALL);
    vscode.window.showInformationMessage("Press Enter in the terminal to install Siftctx. Then run: siftctx setup");
  },
  "siftctx.runSetup": () => typeInTerminal(help.SETUP),
  "siftctx.enable": () => power(true),
  "siftctx.disable": () => power(false),
  "siftctx.uninstall": () => {
    typeInTerminal(help.UNINSTALL);
    vscode.window.showInformationMessage("Press Enter in the terminal to uninstall Siftctx. It asks before removing anything.");
  },
  "siftctx.startProxy": () => typeInTerminal(help.START),
  "siftctx.item.run": runNode,
  "siftctx.item.switch": (n) => n && startAccount(n.account),
  "siftctx.item.copy": (n) => n && n.action && copy(n.action.cmd),
  "siftctx.item.terminal": (n) => n && n.action && typeInTerminal(n.action.cmd),
};

let extUri;

function activate(context) {
  extUri = context.extensionUri;
  api = new Api(() => settings().port);
  output = vscode.window.createOutputChannel("Siftctx");
  // Right side, low priority: sits at the edge and doesn't push other items.
  item = vscode.window.createStatusBarItem("siftctx.status", vscode.StatusBarAlignment.Right, 10);
  item.name = "Siftctx";
  item.text = "$(siftctx-logo) Siftctx";
  item.command = "siftctx.showView";
  item.show();
  reloadItem = vscode.window.createStatusBarItem("siftctx.reload", vscode.StatusBarAlignment.Right, 11);
  reloadItem.name = "Siftctx: reload to update";
  reloadItem.text = "$(refresh) Reload to update";
  reloadItem.accessibilityInformation = { label: "Siftctx: reload this window to finish the update", role: "button" };
  reloadItem.command = "siftctx.reloadWindow";

  setupView = vscode.window.createTreeView("siftctx.setup", { treeDataProvider: setupTree });
  accountsView = vscode.window.createTreeView("siftctx.accounts", { treeDataProvider: accountsTree });
  context.subscriptions.push(
    accountsView,
    accountsView.onDidChangeVisibility((e) => e.visible && loadAccounts()),
    item,
    reloadItem,
    output,
    setupView,
    vscode.window.createTreeView("siftctx.savings", { treeDataProvider: savingsTree }),
    vscode.window.createTreeView("siftctx.help", { treeDataProvider: helpTree }),
    ...Object.entries(commands).map(([id, fn]) => vscode.commands.registerCommand(id, guarded(fn))),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("siftctx")) {
        schedule();
        refreshAll();
      }
    }),
    { dispose: deactivate },
  );
  rebuildSetup();
  refreshAll();
  schedule();
  // Its own timer: it must work when the Siftctx service isn't running.
  const look = () => checkReload(context).catch(() => {});
  look();
  const reloadTimer = setInterval(look, 3_600_000); // hourly
  context.subscriptions.push({ dispose: () => clearInterval(reloadTimer) });
}

function deactivate() {
  disposed = true;
  clearInterval(timer);
}

module.exports = { activate, deactivate };
