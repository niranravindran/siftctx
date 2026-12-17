"use strict";
const test = require("node:test");
const assert = require("node:assert");
const { compact, money, sparkline, describe, readSettings, localUrl } = require("../format");

test("compact numbers", () => {
  assert.strictEqual(compact(4830601), "4.8M");
  assert.strictEqual(compact(1500), "1.5K");
  assert.strictEqual(compact(12), "12");
});

test("money", () => {
  assert.strictEqual(money(1.8985), "$1.90");
  assert.strictEqual(money(1234.4), "$1,234");
  assert.strictEqual(money(0.007), "<$0.01");
  assert.strictEqual(money(0), "$0.00");
});

const DATA = {
  since: 1000 * 3600,
  series: [{ t: 1003 * 3600, saved: 500 }, { t: 1005 * 3600, saved: 1000 }],
  money: { usd: 6.74, usd_today: 2.65, tokens_saved: 19200000, tokens_saved_today: 6200000 },
  summary: { requests: 1096, results_compressed: 6324, tool_tokens_before: 10, tool_percent_saved: 56.1 },
  by_tool: [
    { name: "Bash", saved: 4400000, before: 7450000 },
    { name: "[evil](command:workbench.action.terminal.new)", saved: 10, before: 20 },
  ],
};

test("status bar leads with tokens; the hover panel has the details", () => {
  const v = describe(DATA, 1006 * 3600);
  assert.ok(v.on);
  assert.strictEqual(v.text, "$(pulse) siftctx · 6.2M tokens saved today");
  assert.ok(v.tooltip.includes("## 6.2M tokens"));
  assert.ok(v.tooltip.includes("56.1% less tool output · 1,096 requests"));
  assert.ok(v.tooltip.includes("**19.2M**") && v.tooltip.includes("**6,324**"));
  assert.ok(v.tooltip.includes("| Bash | 4.4M · 59% smaller |"));
  assert.ok(v.tooltip.includes("≈ $2.65 today · $6.74 so far (est. at API prices)"));
  assert.ok(v.tooltip.includes("command:siftctx.openDashboard"));
});

test("tool names can't add links or commands to the panel", () => {
  const v = describe(DATA, 1006 * 3600);
  assert.ok(!v.tooltip.includes("](command:workbench"));
  assert.ok(v.tooltip.includes("\\[evil\\]\\(command:workbench\\.action\\.terminal\\.new\\)"));
});

test("sparkline: one cell per hour, later hours blank", () => {
  const line = sparkline(DATA.series, DATA.since, 1006 * 3600);
  assert.strictEqual(line.length, 24);
  assert.strictEqual(line.slice(0, 7), "▁▁▁▅▁█▁");
  assert.strictEqual(line.slice(7).trim(), "");
});

test("off", () => {
  const v = describe(null);
  assert.ok(!v.on);
  assert.ok(v.text.includes("off"));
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

test("newlines and $(icon) in tool names stay plain text", () => {
  const data = { ...DATA, by_tool: [{ name: "a\n# big $(alert)", saved: 5, before: 10 }] };
  const tip = describe(data, 1006 * 3600).tooltip;
  assert.ok(!tip.includes("\n# big") && !tip.includes(" $(alert)"));
  assert.ok(tip.includes("\\$\\(alert\\)"));
});

test("sparkline keeps the current hour on a 25-hour day and handles half-hour zones", () => {
  const since = 1000 * 3600 + 1800; // local midnight at :30 UTC
  const line = sparkline([{ t: 1024 * 3600, saved: 9 }], since, 1024 * 3600 + 900);
  assert.strictEqual(line.length, 25);
  assert.strictEqual(line[24], "█");
});

test("an alert shows in the status bar and the hover, escaped", () => {
  const view = describe({
    summary: {},
    since: Math.floor(Date.now() / 1000) - 3600,
    series: [],
    money: { tokens_saved_today: 1000 },
    session: { since: 1, tokens_saved: 5000 },
    alerts: [{ account: "Claude Code · *work*", window: "5-hour", used: 0.93, level: "high" }],
  });
  assert.equal(view.warn, true);
  assert.match(view.text, /93% of limit/);
  assert.match(view.tooltip, /Claude Code · \\\*work\\\*: 93% of the 5\\-hour limit used/);
  assert.match(view.tooltip, /command:siftctx.openAccounts/);
  assert.match(view.tooltip, /\| \*\*5\.0K\*\* \|/);
});
