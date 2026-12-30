"use strict";
const test = require("node:test");
const assert = require("node:assert");
const { compact, spoken, money, sparkline, describe, readSettings, localUrl, alertLine } = require("../format");

test("compact numbers", () => {
  assert.strictEqual(compact(4830601), "4.8M");
  assert.strictEqual(compact(1500), "1.5K");
  assert.strictEqual(compact(12), "12");
  assert.strictEqual(spoken(1200000), "1.2 million");
  assert.strictEqual(spoken(1500), "1.5 thousand");
});

test("money", () => {
  assert.strictEqual(money(1.8985), "$1.90");
  assert.strictEqual(money(1234.4), "$1,234");
  assert.strictEqual(money(0.007), "<$0.01");
  assert.strictEqual(money(0), "$0.00");
});

const NOW = 1006 * 3600;
const DATA = {
  since: 1000 * 3600,
  series: [{ t: 1003 * 3600, saved: 500 }, { t: 1005 * 3600, saved: 1000 }],
  money: { usd: 6.74, usd_today: 2.65, tokens_saved: 19200000, tokens_saved_today: 6200000 },
  summary: { requests: 1096, results_compressed: 6324, tool_tokens_before: 10, tool_percent_saved: 56.1 },
  session: { since: 1, tokens_saved: 5000 },
  by_tool: [
    { name: "Bash", saved: 4400000, before: 7450000 },
    { name: "[evil](command:workbench.action.terminal.new)", saved: 10, before: 20 },
  ],
};

// Text outside <...> tags. Only used to measure line length, never rendered.
function withoutTags(line) {
  let out = "";
  let inTag = false;
  for (const ch of line) {
    if (ch === "<") inTag = true;
    else if (ch === ">") inTag = false;
    else if (!inTag) out += ch;
  }
  return out;
}

// What a reader sees: no Markdown or HTML, to check line lengths.
function visible(line) {
  return withoutTags(line)
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\$\([a-z-]+\)/g, "*")
    .replace(/\\(.)/g, "$1")
    .replace(/[*#|`]/g, "")
    .trim();
}

function checkLayout(tip) {
  assert.ok(!tip.includes("\n\n\n"), "no empty sections");
  assert.ok(!/---\n\n---/.test(tip), "no double rules");
  for (const line of tip.split("\n")) {
    if (line.startsWith("`")) continue; // the hourly chart
    assert.ok(visible(line).length <= 52, `line too long: ${visible(line)}`);
  }
}

test("running: minimal text, clean hover", () => {
  const v = describe(DATA, { now: NOW });
  assert.ok(v.on && !v.warn);
  assert.strictEqual(v.text, "$(siftctx-logo) 6.2M");
  assert.strictEqual(v.label, "Siftctx: 6.2 million tokens saved today");
  assert.strictEqual(v.command, "siftctx.showView");
  const tip = v.tooltip;
  assert.ok(tip.startsWith("| **Siftctx** | "));
  assert.ok(tip.includes(">Running</span>"));
  assert.ok(tip.includes("## 6.2M tokens saved today"));
  assert.ok(tip.includes("≈ $2.65 today · 56% smaller compressed tool output"));
  assert.ok(tip.includes(">Today, by hour</span>"));
  assert.ok(!tip.includes("00:00"));
  assert.ok(tip.includes("| This session | **5.0K** |"));
  assert.ok(tip.includes("| All time | **19.2M** |"));
  assert.ok(tip.includes("| Results compressed today | **6,324** |"));
  assert.ok(tip.includes("| Est. saved so far | **$6.74** |"));
  assert.ok(tip.includes("| Bash | −59% |"));
  assert.ok(tip.includes("command:siftctx.openDashboard") && tip.includes("command:siftctx.openSettings"));
  assert.ok(!tip.includes("command:siftctx.showSetup"), "no Setup link when nothing needs doing");
  assert.ok(!tip.includes("est. at API prices)\n"));
  assert.strictEqual(tip.split("\n---\n").length, 2, "one rule above the footer");
  checkLayout(tip);
});

test("running with something to set up adds a Setup link", () => {
  const tip = describe(DATA, { now: NOW, needsSetup: true }).tooltip;
  assert.ok(tip.endsWith("[$(checklist) Setup](command:siftctx.showSetup)"));
});

test("no data today: no chart, no empty sections", () => {
  const data = { ...DATA, series: [], by_tool: [], money: { ...DATA.money, tokens_saved_today: 0, usd_today: 0 }, summary: {} };
  const v = describe(data, { now: NOW });
  assert.strictEqual(v.text, "$(siftctx-logo) 0");
  assert.ok(v.tooltip.includes("## 0 tokens saved today"));
  assert.ok(v.tooltip.includes("Nothing compressed yet today"));
  assert.ok(!v.tooltip.includes("Today, by hour") && !v.tooltip.includes("Most saved"));
  assert.ok(v.tooltip.includes("| All time | **19.2M** |"));
  checkLayout(v.tooltip);
});

test("tool names can't add links or commands to the panel", () => {
  const v = describe(DATA, { now: NOW });
  assert.ok(!v.tooltip.includes("](command:workbench"));
  assert.ok(v.tooltip.includes("\\[evil\\]\\(command:workbench\\.action…"));
});

test("newlines, $(icon) and HTML in tool names stay plain text", () => {
  const data = { ...DATA, by_tool: [{ name: "a\n# big $(alert) <b>", saved: 5, before: 10 }] };
  const tip = describe(data, { now: NOW }).tooltip;
  assert.ok(!tip.includes("\n# big") && !tip.includes(" $(alert)") && !tip.includes("<b>"));
  assert.ok(tip.includes("\\$\\(alert\\)") && tip.includes("\\<b\\>"));
});

test("sparkline: one cell per hour, later hours blank", () => {
  const line = sparkline(DATA.series, DATA.since, NOW);
  assert.strictEqual(line.length, 24);
  assert.strictEqual(line.slice(0, 7), "▁▁▁▅▁█▁");
  assert.strictEqual(line.slice(7).trim(), "");
});

test("sparkline keeps the current hour on a 25-hour day and handles half-hour zones", () => {
  const since = 1000 * 3600 + 1800; // local midnight at :30 UTC
  const line = sparkline([{ t: 1024 * 3600, saved: 9 }], since, 1024 * 3600 + 900);
  assert.strictEqual(line.length, 25);
  assert.strictEqual(line[24], "█");
});

const ALERT = { account: 'Claude Code · *work* "x"', window: "5-hour", used: 0.93, level: "high" };

test("a nearly-reached limit: warning icon, no warning background", () => {
  const v = describe({ ...DATA, alerts: [ALERT] }, { now: NOW });
  assert.strictEqual(v.text, "$(warning) 6.2M");
  assert.strictEqual(v.warn, false);
  assert.match(v.label, /5-hour limit 93% used/);
  assert.ok(v.tooltip.includes("$(warning) **5\\-hour limit 93% used** · [Switch account](command:siftctx.switchAccount \"Claude Code · *work* x\")"));
  checkLayout(v.tooltip);
});

test("a reached limit: warning background", () => {
  const v = describe({ ...DATA, alerts: [{ ...ALERT, window: "Weekly", level: "limit" }] }, { now: NOW });
  assert.strictEqual(v.text, "$(warning) 6.2M");
  assert.strictEqual(v.warn, true);
  assert.strictEqual(alertLine({ window: "Weekly", level: "limit" }), "Weekly limit reached");
  assert.ok(v.tooltip.includes("Weekly limit reached"));
});

test("not running", () => {
  const v = describe(null);
  assert.ok(!v.on && !v.warn);
  assert.strictEqual(v.text, "$(siftctx-logo) Siftctx");
  assert.strictEqual(v.command, "siftctx.showSetup");
  assert.ok(v.tooltip.includes(">Not running</span>"));
  assert.ok(v.tooltip.includes("command:siftctx.startProxy") && v.tooltip.includes("command:siftctx.showSetup"));
  checkLayout(v.tooltip);
});

test("not installed", () => {
  const v = describe(null, { installed: false });
  assert.strictEqual(v.text, "$(siftctx-logo) Siftctx");
  assert.strictEqual(v.command, "siftctx.showSetup");
  assert.ok(v.tooltip.includes(">Not installed</span>"));
  assert.ok(v.tooltip.includes("command:siftctx.installSiftctx"));
  checkLayout(v.tooltip);
});

test("settings can't send requests off this computer or poll too fast", () => {
  const bad = { port: "1@evil.example", refreshSeconds: "slow" };
  const s = readSettings((k) => bad[k]);
  assert.deepStrictEqual(s, { port: 8787, every: 15 });
  assert.strictEqual(localUrl("1@evil.example", "/siftctx"), "http://127.0.0.1:8787/siftctx");
  assert.strictEqual(readSettings((k) => ({ port: 9000, refreshSeconds: 1e7 })[k]).every, 3600);
  assert.strictEqual(readSettings((k) => ({ refreshSeconds: 1 })[k]).every, 5);
  assert.strictEqual(readSettings(() => undefined).port, 8787);
});

test("MCP tool names are split into server and tool", () => {
  const f = require("../format");
  assert.deepStrictEqual(f.toolName("mcp__claude-artifacts__create_from_type"), ["claude-artifacts", "create_from_type"]);
  assert.deepStrictEqual(f.toolName("Bash"), ["", "Bash"]);
  assert.deepStrictEqual(f.toolName(null), ["", "(unknown)"]);
  assert.strictEqual(f.shortTool("mcp__siftctx__siftctx_retrieve"), "siftctx · siftctx_retrieve");
});

test("a limit that runs out before it resets says when", () => {
  const line = alertLine({ window: "Weekly", level: "warn", used: 0.8, runs_out: 1790000000 });
  assert.match(line, /^Weekly limit 80% used, runs out about /);
});

test("a newer installed extension waits for a reload; the same, older or unreadable doesn't", () => {
  const { newer, waitingVersion } = require("../format");
  const reg = (version, id = "siftctx.siftctx") => JSON.stringify([{ identifier: { id: "a.b" }, version: "9.0.0" }, { identifier: { id }, version }]);
  const waiting = (text) => waitingVersion(text, "siftctx.siftctx", "0.6.0");
  assert.strictEqual(waiting(reg("0.7.0")), "0.7.0");
  assert.strictEqual(waiting(reg("0.10.0", "Siftctx.siftctx")), "0.10.0", "numbers, not text; any case");
  assert.strictEqual(waiting(reg("0.6.0")), null);
  assert.strictEqual(waiting(reg("0.5.2")), null);
  for (const bad of ["", "[{", "{}", "[null]", "[]", reg("<b>1</b>")]) assert.strictEqual(waiting(bad), null, bad);
  assert.ok(newer("1.0.0", "0.9.9") && !newer("0.9.9", "1.0.0") && !newer(undefined, "1.0.0"));
});

test("turned off: says so and offers to turn it on", () => {
  const v = describe({ enabled: false, summary: {}, money: {} });
  assert.ok(v.text.endsWith("Off"));
  assert.ok(v.tooltip.includes("command:siftctx.enable"));
});
