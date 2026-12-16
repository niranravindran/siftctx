"use strict";
const test = require("node:test");
const assert = require("node:assert");
const { compact, money, describe, readSettings, localUrl } = require("../format");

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

test("status bar text when running", () => {
  const v = describe({
    version: "0.4.0",
    money: { usd: 5.98, month_estimate: 88.86 },
    today: { tokens_saved: 4830601, usd_saved: 1.8985, requests: 9 },
  });
  assert.ok(v.on);
  assert.strictEqual(v.text, "$(pulse) siftctx · saved 4.8M tokens ($1.90) today");
  assert.ok(v.lines.some((l) => l.includes("$5.98")));
  assert.ok(v.lines.some((l) => l.includes("≈$88.86 a month")));
});

test("no dollar figure below half a cent; no month line without an estimate", () => {
  const v = describe({ money: { usd: 0, month_estimate: null }, today: { tokens_saved: 900, usd_saved: 0 } });
  assert.strictEqual(v.text, "$(pulse) siftctx · saved 900 tokens today");
  assert.ok(!v.lines.some((l) => l.includes("a month")));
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
