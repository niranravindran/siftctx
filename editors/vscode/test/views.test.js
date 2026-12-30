"use strict";
const test = require("node:test");
const assert = require("node:assert");
const v = require("../views");
const { INSTALL, SETUP, START } = require("../help");

function flat(nodes) {
  return nodes.flatMap((n) => [n, ...flat(n.children || [])]);
}
function byId(nodes, id) {
  return flat(nodes).find((n) => n.id === id);
}

test("not installed: install steps with commands to copy or type", () => {
  const nodes = v.setupNodes({ installed: false, running: false });
  assert.strictEqual(byId(nodes, "install").action.cmd, INSTALL);
  assert.strictEqual(byId(nodes, "setup").action.cmd, SETUP);
  assert.ok(INSTALL.includes('"siftctx[all]"'), "quoted for zsh");
  assert.ok(v.needsSetup(nodes));
});

test("installed but not running: start it", () => {
  const nodes = v.setupNodes({ installed: true, running: false, path: "/x/siftctx" });
  assert.strictEqual(byId(nodes, "installed").status, "ok");
  assert.strictEqual(byId(nodes, "start").action.cmd, START);
});

const INTEGRATIONS = [
  { key: "connect_claude", label: "Claude Code: every session", help: "h", state: "on", note: "" },
  { key: "connect_codex", label: "Codex: every session", help: "h", state: "off", note: "" },
  { key: "service", label: "Start the proxy at login", help: "h", state: "on", note: "" },
  { key: "tray", label: "Savings in the menu bar or system tray", help: "h", state: "unavailable", note: "n/a here" },
  { key: "statusline", label: "Savings in Claude Code's status bar", help: "h", state: "off", note: "" },
];
const DOCTOR = {
  checks: [
    { status: "ok", name: "Proxy", detail: "running on port 8787, version 0.5.1" },
    { status: "ok", name: "Claude Code", detail: "2.1" },
    { status: "warn", name: "Codex", detail: "not installed" },
    { status: "warn", name: "Optional: tiktoken", detail: "missing" },
    { status: "ok", name: "MCP in claude", detail: "registered" },
    { status: "warn", name: "MCP in cursor", detail: "not registered" },
    { status: "warn", name: "MCP in $(rm -rf)", detail: "not registered" },
  ],
};
const EDITORS = {
  version: "0.4.0",
  editors: [
    { key: "vscode", label: "VS Code", state: "on", installed: "0.4.0", can: true },
    { key: "cursor", label: "Cursor", state: "update", installed: "0.3.0", can: true },
    { key: "windsurf", label: "Windsurf", state: "off", installed: null, can: false },
  ],
};

test("running: a checklist from the doctor, integrations and editors", () => {
  const nodes = v.setupNodes({
    installed: true,
    running: true,
    health: { version: "0.5.1" },
    doctor: DOCTOR,
    integrations: INTEGRATIONS,
    editors: EDITORS,
    update: null,
    appKey: "vscode",
  });
  assert.strictEqual(byId(nodes, "proxy").status, "ok");
  assert.strictEqual(byId(nodes, "connect_claude").status, "ok");
  // Codex isn't installed: nothing to connect.
  assert.deepStrictEqual([byId(nodes, "connect_codex").status, byId(nodes, "connect_codex").action], ["info", undefined]);
  assert.strictEqual(byId(nodes, "tray").status, "info");
  assert.deepStrictEqual(byId(nodes, "statusline").action, {
    kind: "integration", key: "statusline", on: true, label: "Savings in Claude Code's status bar", help: "h",
  });
  assert.strictEqual(byId(nodes, "mcp-cursor").action.cmd, "siftctx mcp install --agent cursor");
  assert.strictEqual(byId(nodes, "mcp-$(rm -rf)").action, undefined, "odd names never become commands");
  assert.strictEqual(byId(nodes, "tiktoken").status, "optional");
  assert.ok(byId(nodes, "tiktoken").action.cmd.includes('"siftctx[all]"'));
  assert.strictEqual(byId(nodes, "ed-vscode").label, "VS Code (this editor)");
  assert.deepStrictEqual(byId(nodes, "ed-cursor").action, { kind: "editor", key: "cursor", label: "Cursor", verb: "Update" });
  assert.strictEqual(byId(nodes, "ed-windsurf").action, undefined);
  assert.strictEqual(byId(nodes, "update").action.command, "siftctx.checkUpdate");
  assert.ok(v.needsSetup(nodes));
});

test("a not-connected agent that is installed gets Connect", () => {
  const doctor = { checks: DOCTOR.checks.map((c) => (c.name === "Codex" ? { ...c, status: "ok", detail: "0.17" } : c)) };
  const nodes = v.setupNodes({ installed: true, running: true, doctor, integrations: INTEGRATIONS });
  assert.strictEqual(byId(nodes, "connect_codex").description, "Connect");
  assert.strictEqual(byId(nodes, "connect_codex").action.kind, "integration");
});

test("all done: nothing needs setup", () => {
  const nodes = v.setupNodes({
    installed: true,
    running: true,
    doctor: { checks: [{ status: "ok", name: "MCP in claude", detail: "registered" }] },
    integrations: INTEGRATIONS.filter((i) => i.key !== "connect_codex"),
    editors: { editors: [EDITORS.editors[0]] },
    update: { installed: "0.5.1", latest: "0.5.1", update_available: false },
  });
  assert.ok(!v.needsSetup(nodes), JSON.stringify(flat(nodes).filter((n) => n.status === "todo")));
  assert.strictEqual(byId(nodes, "update").label, "Up to date");
});

test("doctor still loading, or failed", () => {
  assert.ok(byId(v.setupNodes({ installed: true, running: true, doctor: null }), "checking"));
  const err = byId(v.setupNodes({ installed: true, running: true, doctor: { error: "boom" } }), "doctor-error");
  assert.strictEqual(err.description, "boom");
});

test("update available: Update now, or the command when it can't update itself", () => {
  const base = { installed: true, running: true, doctor: { checks: [] } };
  const can = v.setupNodes({ ...base, update: { update_available: true, latest: "0.6.0", can_update: null } });
  assert.deepStrictEqual(byId(can, "update").action, { kind: "update", latest: "0.6.0" });
  const cant = v.setupNodes({
    ...base,
    update: { update_available: true, latest: "0.6.0", can_update: "Installed with pip", command: "pip install -U siftctx" },
  });
  assert.strictEqual(byId(cant, "update").action.cmd, "pip install -U siftctx");
});

test("savings view shows the dashboard's numbers", () => {
  const nodes = v.savingsNodes({
    money: { tokens_saved_today: 6200000, usd_today: 2.65, tokens_saved: 19200000, usd: 6.74, month_estimate: 30, estimate_days: 7 },
    summary: { tool_tokens_before: 10, tool_percent_saved: 56.1, results_compressed: 6324 },
    session: { since: 1, tokens_saved: 5000 },
    by_tool: [
      { name: "Bash", saved: 4400000, before: 7450000 },
      { name: "mcp__claude-artifacts__create_from_type", saved: 83700, before: 146800 },
    ],
  });
  assert.strictEqual(byId(nodes, "today").description, "6.2M tokens · ≈ $2.65");
  assert.strictEqual(byId(nodes, "total").description, "19.2M tokens · ≈ $6.74");
  assert.ok(byId(nodes, "today").tooltip.includes("5.0K tokens"));
  assert.ok(byId(nodes, "total").tooltip.includes("$30.00 per month"));
  assert.strictEqual(byId(nodes, "tool").description, "56% smaller");
  assert.ok(byId(nodes, "tool").tooltip.includes("6,324 results"));
  assert.strictEqual(byId(nodes, "top").collapsed, true);
  assert.strictEqual(byId(nodes, "top-0").description, "4.4M · −59%");
  assert.strictEqual(byId(nodes, "top-1").label, "create_from_type");
  assert.strictEqual(byId(nodes, "top-1").description, "83.7K · −57% · claude-artifacts");
  assert.strictEqual(byId(nodes, "top-1").tooltip, "mcp__claude-artifacts__create_from_type");
  assert.strictEqual(byId(nodes, "today").icon, "siftctx-logo");
  assert.deepStrictEqual(v.savingsNodes(null), []);
  const noMonth = v.savingsNodes({ money: { month_estimate: null } });
  assert.ok(!byId(noMonth, "total").tooltip.includes("per month"));
});

test("settings toggles: only bools, only changes are sent", () => {
  const picks = v.settingPicks([
    { key: "aggressive", type: "bool", label: "Aggressive mode", value: false, group: "Compression" },
    { key: "images", type: "bool", label: "Images", value: true, group: "Compression" },
    { key: "min_tokens", type: "int", label: "Min", value: 400 },
  ]);
  assert.deepStrictEqual(picks.map((p) => [p.key, p.picked]), [["aggressive", false], ["images", true]]);
  assert.deepStrictEqual(v.settingChanges(picks, ["aggressive", "images"]), { aggressive: true });
  assert.deepStrictEqual(v.settingChanges(picks, []), { images: false });
  assert.deepStrictEqual(v.settingChanges(picks, ["images"]), {});
});

test("this editor's key from its app name", () => {
  assert.strictEqual(v.appKey("Visual Studio Code"), "vscode");
  assert.strictEqual(v.appKey("Visual Studio Code - Insiders"), "vscode-insiders");
  assert.strictEqual(v.appKey("Cursor"), "cursor");
  assert.strictEqual(v.appKey("Windsurf"), "windsurf");
  assert.strictEqual(v.appKey("VSCodium"), "vscodium");
  assert.strictEqual(v.appKey("Antigravity"), "antigravity");
  assert.strictEqual(v.appKey("Something"), null);
});

test("pick lists and the doctor's output", () => {
  const m = v.memoryPicks([{ id: 3, kind: "decision", project: "", text: "use\nuv", updated: 0 }]);
  assert.strictEqual(m[0].label, "use uv");
  assert.strictEqual(m[0].description, "decision · global");
  const s = v.sessionPicks([{ id: "a", title: "", agent: "claude", project: "p", updated: 0, turns: 2, edited: 1, errors: 0 }]);
  assert.strictEqual(s[0].label, "a");
  const lines = v.doctorLines([
    { status: "ok", name: "Python", detail: "3.13" },
    { status: "fail", name: "Proxy", detail: "down" },
  ]);
  assert.deepStrictEqual(lines, ["✓  Python  3.13", "✗  Proxy   down", "", "1 problem(s) to fix."]);
});

test("before the doctor has run, an unconnected agent isn't a to-do yet", () => {
  const nodes = v.setupNodes({ installed: true, running: true, doctor: null, integrations: INTEGRATIONS });
  assert.strictEqual(byId(nodes, "connect_codex").status, "optional");
  assert.strictEqual(byId(nodes, "connect_codex").action.kind, "integration");
});

test("the doctor runs only when asked; older proxies get an update hint instead", () => {
  const base = { installed: true, running: true, integrations: INTEGRATIONS };
  const notYet = byId(v.setupNodes({ ...base, doctor: undefined, quickDoctor: true }), "check");
  assert.deepStrictEqual(notYet.action, { kind: "command", command: "siftctx.checkSetup" });
  assert.strictEqual(notYet.label, "Check agents and tools");
  const old = v.setupNodes({ ...base, doctor: undefined, quickDoctor: false });
  assert.strictEqual(byId(old, "check"), undefined);
  assert.strictEqual(byId(old, "check-update").action.cmd, "siftctx update");
  assert.ok(byId(v.setupNodes({ ...base, doctor: null, quickDoctor: true }), "checking"));
});

test("the savings view says the percentage is of compressed tool output", () => {
  const nodes = v.savingsNodes({ money: {}, summary: { tool_tokens_before: 1, tool_percent_saved: 50 } });
  assert.strictEqual(byId(nodes, "tool").label, "Compressed tool output");
});

const NOW = 1798018000;
const win = (key, used, extra = {}) => ({
  key, label: key === "5h" ? "5-hour" : "Weekly", used, reset: NOW + 3600, status: "allowed", runs_out: null, ...extra,
});
const ACCOUNTS = {
  agents: { claude: "Claude Code", codex: "Codex", gemini: "Gemini CLI" },
  default_usage: { claude: {}, codex: {} },
  default_info: {
    claude: { login: { logged_in: true, email: "a@example.com" }, limits: { seen: NOW, windows: [win("5h", 0.22), win("7d", 0.04)] } },
    codex: { login: null, limits: null },
    gemini: { login: { logged_in: false }, limits: null },
  },
  accounts: [
    { agent: "claude", name: "full", login: { logged_in: true }, limits: { seen: NOW, windows: [win("5h", 1, { status: "rejected" }), win("7d", 0.39)] } },
    { agent: "claude", name: "near", login: { logged_in: true }, limits: { seen: NOW, windows: [win("5h", 0.85, { runs_out: NOW + 600 }), win("7d", 0.1)] } },
    { agent: "claude", name: "new", login: { logged_in: false }, limits: null },
    { agent: "codex", name: "bad; rm -rf", login: null, limits: null },
  ],
};

test("accounts: limits left, reached and near, with a switch action", () => {
  const nodes = v.accountNodes(ACCOUNTS, { now: NOW });
  assert.deepStrictEqual(nodes.map((n) => n.id), ["acct:claude:", "acct:claude:full", "acct:claude:near", "acct:claude:new", "acct:codex:", "acct:codex:bad; rm -rf"]);
  assert.strictEqual(nodes[0].label, "Claude Code");
  assert.strictEqual(nodes[0].description, "5h 78% · week 96% left");
  assert.ok(nodes[0].tooltip.includes("a@example.com") && !nodes[0].description.includes("@"), "emails only in the tooltip");
  assert.ok(nodes[1].description.startsWith("5h limit reached · "));
  assert.ok(nodes[1].tooltip.includes("5-hour limit reached, resets "));
  assert.strictEqual(nodes[1].status, "error");
  assert.strictEqual(byId(nodes, "acct:claude:full/7d").description.split(" · ")[0], "61% left");
  assert.strictEqual(nodes[2].warn, true);
  assert.ok(byId(nodes, "acct:claude:near/5h").tooltip.includes("runs out about"));
  assert.strictEqual(byId(nodes, "acct:claude:full/switch").action.account.cmd, "siftctx claude full");
  assert.strictEqual(nodes[3].description, "no login found");
  assert.strictEqual(nodes[4].description, "");
  assert.strictEqual(nodes[4].action.account.cmd, "siftctx codex");
});

test("accounts: odd names never become commands", () => {
  const odd = v.accountNodes(ACCOUNTS, { now: NOW })[5];
  assert.deepStrictEqual([odd.account, odd.action], [undefined, undefined]);
  for (const name of ["a b", "x;ls", "$(id)", "-rf", "a".repeat(40)]) assert.strictEqual(v.accountCommand("claude", name), null);
  assert.strictEqual(v.accountCommand("bash", ""), null);
});

test("accounts: nothing loaded, an error, and the switch list", () => {
  assert.deepStrictEqual(v.accountNodes(null), []);
  assert.strictEqual(v.accountNodes({ error: "Needs Siftctx 0.5.0" })[0].description, "Needs Siftctx 0.5.0");
  const picks = v.accountPicks(v.accountNodes(ACCOUNTS, { now: NOW }));
  assert.strictEqual(picks.length, 5);
  assert.strictEqual(picks[picks.length - 1].label, "Claude Code · full", "accounts at a limit go last");
});

test("finished setup steps fold into one row; to-dos stay in view", () => {
  const ok = (id) => ({ id, label: id, status: "ok" });
  const all = v.foldDone([{ ...ok("proxy"), description: "v0.8.0" }, ok("connect_claude"), { id: "update", label: "Updates", status: "optional" }]);
  assert.deepStrictEqual(all.map((n) => n.id), ["done", "update"]);
  assert.deepStrictEqual([all[0].label, all[0].description, all[0].collapsed], ["Siftctx is set up", "v0.8.0", true]);
  const some = v.foldDone([ok("proxy"), ok("a"), { id: "x", label: "x", status: "todo" }]);
  assert.deepStrictEqual(some.map((n) => n.label), ["x", "2 steps done"]);
  assert.deepStrictEqual(v.foldDone([ok("installed"), { id: "start", status: "todo" }]).map((n) => n.id), ["installed", "start"]);
});

test("no agent connected, or a failed check, isn't called set up", () => {
  const ok = (id) => ({ id, label: id, status: "ok" });
  const label = (nodes) => byId(v.foldDone(nodes), "done").label;
  assert.strictEqual(label([ok("proxy"), ok("service"), { id: "connect_claude", status: "optional" }]), "2 steps done");
  assert.strictEqual(label([ok("proxy"), ok("connect_claude"), { id: "doctor-error", status: "error" }]), "2 steps done");
});

const one = (limits, name = "work") => ({
  agents: { claude: "Claude Code" }, accounts: [{ agent: "claude", name, login: { logged_in: true }, limits: { seen: NOW, ...limits } }],
});

test("accounts: a limit is reached by the server's rule, not by rounding", () => {
  const named = v.accountNodes(one({ status: "rejected", claim: "five_hour", windows: [win("5h", 0.97), win("7d", 0.2)] }), { now: NOW });
  assert.strictEqual(named[0].status, "error");
  assert.ok(byId(named, "acct:claude:work/5h").description.startsWith("limit reached"));
  assert.ok(byId(named, "acct:claude:work/7d").description.startsWith("80% left"));
  const almost = v.accountNodes(one({ status: "allowed", windows: [win("5h", 0.996)] }), { now: NOW });
  assert.strictEqual(almost[0].description, "5h 1% left");
  assert.notStrictEqual(almost[0].status, "error");
});

test("accounts: ids don't clash, old limits say so, an empty list offers to add one", () => {
  const data = one({ windows: [win("5h", 0.1)] });
  data.accounts.push({ ...data.accounts[0], name: "work-5h" }, { ...data.accounts[0], name: "work-switch" });
  const ids = flat(v.accountNodes(data, { now: NOW })).map((n) => n.id);
  assert.strictEqual(new Set(ids).size, ids.length);
  const old = v.accountNodes(one({ seen: NOW - 23 * 86400, windows: [win("5h", 0, { reset: null, expired: true })] }), { now: NOW });
  assert.ok(byId(old, "acct:claude:work/5h").description.includes("reset since last seen"));
  assert.ok(/Nov/.test(old[0].tooltip) || !/^en/.test(Intl.DateTimeFormat().resolvedOptions().locale), old[0].tooltip);
  assert.strictEqual(v.accountNodes({ agents: { claude: "Claude Code" } })[0].id, "acct-add");
});

test("accounts: switching uses the port from the settings", () => {
  assert.strictEqual(v.accountCommand("claude", "work", 8787), "siftctx claude work");
  assert.strictEqual(v.accountCommand("claude", "work", 9000), "siftctx claude work --port 9000");
  assert.strictEqual(v.accountCommand("codex", "", 9000), "siftctx codex --port 9000");
  assert.strictEqual(byId(v.accountNodes(ACCOUNTS, { now: NOW, port: 9000 }), "acct:claude:full").account.cmd, "siftctx claude full --port 9000");
});

test("setup view: the main switch and uninstall", () => {
  const nodes = (state) =>
    v.setupNodes({ running: true, installed: true, integrations: [{ key: "power", label: "Siftctx", help: "h", state }] });
  assert.deepStrictEqual(byId(nodes("on"), "power").action, { kind: "command", command: "siftctx.disable" });
  assert.deepStrictEqual(byId(nodes("off"), "power").action, { kind: "command", command: "siftctx.enable" });
  assert.strictEqual(byId(nodes("off"), "power").status, "todo");
  assert.strictEqual(byId(nodes("on"), "uninstall").action.command, "siftctx.uninstall");
});
