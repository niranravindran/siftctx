"use strict";
const test = require("node:test");
const assert = require("node:assert");
const { Api, NEW_API, atLeast, extractToken, validRef } = require("../api");

const TOKEN = "0123456789abcdef0123456789abcdef";

function fakeFetch(routes, version = "0.6.0") {
  routes = { "GET /siftctx/health": [200, { ok: true, service: "siftctx", version }], ...routes };
  const calls = [];
  const fn = async (url, opts = {}) => {
    calls.push({ url, opts });
    const path = new URL(url).pathname + new URL(url).search;
    const r = routes[`${opts.method || "GET"} ${path}`];
    if (!r) return { ok: false, status: 404, json: async () => ({ error: "not found" }), text: async () => "" };
    const [status, body] = typeof r === "function" ? r(opts) : r;
    return {
      ok: status < 400,
      status,
      json: async () => (typeof body === "string" ? JSON.parse(body) : body),
      text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
    };
  };
  fn.calls = calls;
  return fn;
}

test("token comes from the dashboard page", () => {
  assert.strictEqual(extractToken(`<script>const TOKEN = "${TOKEN}";</script>`), TOKEN);
  assert.strictEqual(extractToken('const TOKEN = "__SIFTCTX_TOKEN__";'), null);
  assert.strictEqual(extractToken(null), null);
});

test("requests go to 127.0.0.1 only, writes carry the token", async () => {
  const fetch = fakeFetch({
    "GET /siftctx": [200, `const TOKEN = "${TOKEN}";`],
    "POST /siftctx/api/integrations": [200, { message: "Connected.", items: [] }],
    "GET /siftctx/api/integrations": [200, { items: [] }],
  });
  const api = new Api(() => "1@evil.example", fetch);
  api.setVersion("0.6.0");
  await api.integrations();
  const r = await api.setIntegration("connect_claude", true);
  assert.strictEqual(r.message, "Connected.");
  for (const c of fetch.calls) assert.ok(c.url.startsWith("http://127.0.0.1:8787/"));
  const post = fetch.calls.find((c) => c.opts.method === "POST");
  assert.strictEqual(post.opts.headers["x-siftctx-token"], TOKEN);
  assert.deepStrictEqual(JSON.parse(post.opts.body), { key: "connect_claude", on: true });
  const get = fetch.calls.find((c) => c.url.endsWith("/api/integrations") && c.opts.method === "GET");
  assert.ok(!("x-siftctx-token" in get.opts.headers), "reads don't send the token");
});

test("the token is fetched once, and again after a 403", async () => {
  let n = 0;
  const fetch = fakeFetch({
    "GET /siftctx": () => [200, `const TOKEN = "${TOKEN}";`],
    "GET /siftctx/api/doctor?network=0": () => (++n === 1 ? [403, { error: "forbidden" }] : [200, { checks: [] }]),
  });
  const api = new Api(() => 8787, fetch);
  api.setVersion("0.6.0");
  await assert.rejects(api.doctor(false), /forbidden/);
  await api.doctor(false);
  assert.strictEqual(fetch.calls.filter((c) => c.url.endsWith("/siftctx")).length, 2);
});

test("API errors come back as messages; a dead service as 'not answering'", async () => {
  const api = new Api(() => 8787, fakeFetch({ "GET /siftctx/api/settings": [400, { error: "bad thing" }] }));
  api.setVersion("0.5.1");
  await assert.rejects(api.settings(), /bad thing/);
  const dead = new Api(() => 8787, async () => {
    throw new Error("ECONNREFUSED");
  });
  dead.setVersion("0.5.1");
  await assert.rejects(dead.settings(), /isn't answering/);
  assert.strictEqual(await dead.dashboard(), null);
});

test("query strings are encoded", async () => {
  const fetch = fakeFetch({});
  const api = new Api(() => 8787, fetch);
  api.setVersion("0.5.1");
  await api.memories("a&b=c").catch(() => {});
  assert.ok(fetch.calls[0].url.endsWith("/siftctx/api/memories?q=a%26b%3Dc"));
});

test("refs", () => {
  assert.strictEqual(validRef(' ref="2b03d1459f133ccd" '), "2b03d1459f133ccd");
  assert.strictEqual(validRef("2b03d1459f133ccd"), "2b03d1459f133ccd");
  assert.strictEqual(validRef("../etc"), null);
  assert.strictEqual(validRef(""), null);
});

test("versions", () => {
  assert.strictEqual(NEW_API, "0.6.0");
  assert.ok(atLeast("0.6.0", "0.6.0") && atLeast("0.10.0", "0.6.0") && atLeast("1.0.0rc1", "0.6.0"));
  assert.ok(!atLeast("0.5.1", "0.6.0") && !atLeast(null, "0.2.0") && !atLeast("dev", "0.2.0"));
});

test("an older proxy is never sent routes it doesn't have, nor the token for them", async () => {
  // 0.5.1 forwards unknown /siftctx paths to a provider: these must not leave the extension.
  const fetch = fakeFetch({
    "GET /siftctx/health": [200, { ok: true, service: "siftctx", version: "0.5.1" }],
    "GET /siftctx": [200, `const TOKEN = "${TOKEN}";`],
  });
  const api = new Api(() => 8787, fetch);
  await api.health();
  assert.strictEqual(api.version, "0.5.1");
  for (const call of [() => api.searchOriginals("secret"), () => api.original("abc", "q"), () => api.fullOriginal("abc"), () => api.doctor(false)]) {
    await assert.rejects(call(), (err) => err.needs === "0.6.0" && /Needs Siftctx 0\.6\.0 or newer \(this is 0\.5\.1\)/.test(err.message));
  }
  assert.deepStrictEqual([...new Set(fetch.calls.map((c) => new URL(c.url).pathname))], ["/siftctx/health"]);
  assert.ok(api.supports("doctor") && api.supports("editors") && !api.supports("originals"));
});

test("with no known version, only the dashboard and health are called", async () => {
  const fetch = fakeFetch({ "GET /siftctx/health": [200, { ok: true }] });
  const api = new Api(() => 8787, fetch);
  await api.health();
  for (const call of [() => api.settings(), () => api.integrations(), () => api.saveSettings({ a: true })]) {
    await assert.rejects(call(), (err) => Boolean(err.needs));
  }
  assert.ok(fetch.calls.every((c) => new URL(c.url).pathname === "/siftctx/health"));
  await assert.rejects(new Api(() => 8787, async () => { throw new Error("down"); }).health());
});

test("a whole original is read page by page, up to a cap", async () => {
  const text = "abcdefghijklmnopqrstuvwxyz";
  const page = (offset) => {
    const chunk = text.slice(offset, offset + 10);
    return [200, { ref: "r1", found: true, text: chunk, offset, end: offset + chunk.length, total: text.length }];
  };
  const routes = { "GET /siftctx": [200, `const TOKEN = "${TOKEN}";`] };
  for (const o of [0, 10, 20]) routes[`GET /siftctx/api/originals/r1?q=&offset=${o}`] = page(o);
  routes["GET /siftctx/api/originals/nope?q=&offset=0"] = [200, { ref: "nope", found: false, text: "" }];
  const api = new Api(() => 8787, fakeFetch(routes));
  api.setVersion("0.6.0");
  assert.strictEqual((await api.fullOriginal("r1")).text, text);
  const capped = await api.fullOriginal("r1", 15);
  assert.ok(capped.text.startsWith("abcdefghijklmno\n\n(truncated at "));
  assert.match(capped.text, /15 of 26 characters shown/);
  assert.strictEqual((await api.fullOriginal("nope")).found, false);
});

test("a new port means a new version check before any gated call", async () => {
  // 8787 runs 0.6.0; then the setting changes to 8788, where 0.5.1 runs.
  const servers = {
    8787: fakeFetch({ "GET /siftctx": [200, `const TOKEN = "${TOKEN}";`] }, "0.6.0"),
    8788: fakeFetch({ "GET /siftctx": [200, `const TOKEN = "${TOKEN}";`] }, "0.5.1"),
  };
  const sent = [];
  let port = 8787;
  const fetch = (url, opts) => {
    sent.push(url);
    return servers[new URL(url).port](url, opts);
  };
  const api = new Api(() => port, fetch);
  await api.health();
  assert.ok(api.supports("originals"));
  port = 8788;
  assert.ok(!api.supports("originals"), "the cached version was for another port");
  await assert.rejects(api.searchOriginals("secret"), (err) => err.needs === "0.6.0");
  assert.ok(!sent.some((u) => u.includes("8788/siftctx/api/originals")));
  assert.ok(!sent.some((u) => u.includes("8788/siftctx?") || u.endsWith("8788/siftctx")), "no token fetched there");
});

test("a proxy replaced since the last poll is checked again before a token-bearing call", async () => {
  let version = "0.6.0";
  const routes = {
    "GET /siftctx": [200, `const TOKEN = "${TOKEN}";`],
    "GET /siftctx/api/originals?q=x": [200, { hits: [] }],
  };
  const base = fakeFetch(routes);
  const fetch = (url, opts) =>
    new URL(url).pathname === "/siftctx/health"
      ? Promise.resolve({ ok: true, status: 200, json: async () => ({ version }) })
      : base(url, opts);
  const api = new Api(() => 8787, fetch);
  await api.health();
  await api.searchOriginals("x");
  version = "0.5.1"; // downgraded and restarted between polls
  await assert.rejects(api.searchOriginals("x"), (err) => err.needs === "0.6.0");
  assert.strictEqual(base.calls.filter((c) => c.url.includes("/api/originals")).length, 1);
});

test("a dead proxy on a gated call says it isn't answering", async () => {
  const api = new Api(() => 8787, async () => {
    throw new Error("ECONNREFUSED");
  });
  await assert.rejects(api.settings(), /isn't answering/);
});

test("update check is callable after the proxy version is known", async () => {
  // `api.version` holds the proxy's version string; the update check must not share its name.
  const fetch = fakeFetch({ "GET /siftctx/api/version?check=1": [200, { version: "0.6.0", update_available: false }] });
  const api = new Api(() => 8787, fetch);
  await api.health();
  assert.strictEqual(api.version, "0.6.0");
  const u = await api.updateInfo(true);
  assert.strictEqual(u.update_available, false);
});
