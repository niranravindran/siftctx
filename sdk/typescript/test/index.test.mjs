import assert from "node:assert/strict";
import { test } from "node:test";
import { compress, isRunning, siftctxBaseURL } from "../dist/index.js";

test("base URLs", () => {
  const o = { proxyUrl: "http://127.0.0.1:9000/" };
  assert.equal(siftctxBaseURL("anthropic", o), "http://127.0.0.1:9000");
  assert.equal(siftctxBaseURL("openai", o), "http://127.0.0.1:9000/v1");
  assert.equal(siftctxBaseURL("copilot", o), "http://127.0.0.1:9000/copilot");
});

test("trailing slashes are trimmed, quickly even on odd input", () => {
  assert.equal(siftctxBaseURL("anthropic", { proxyUrl: "http://p///" }), "http://p");
  const odd = "http://p" + "/".repeat(200_000) + "x";
  const started = performance.now();
  assert.equal(siftctxBaseURL("anthropic", { proxyUrl: odd }), odd);
  assert.ok(performance.now() - started < 1000);
});

test("compress posts to the proxy and maps the result", async () => {
  let seen;
  const fakeFetch = async (url, init) => {
    seen = { url, body: JSON.parse(init.body) };
    return new Response(JSON.stringify({
      input: [{ type: "x" }], tokens_before: 100, tokens_after: 10, tokens_saved: 90,
      compression_ratio: 0.1, items: [],
    }));
  };
  const r = await compress([{ type: "y" }], { proxyUrl: "http://p", format: "input", fetch: fakeFetch });
  assert.equal(seen.url, "http://p/siftctx/api/compress");
  assert.deepEqual(seen.body, { input: [{ type: "y" }] });
  assert.equal(r.tokensSaved, 90);
  assert.deepEqual(r.messages, [{ type: "x" }]);
});

test("isRunning is false when nothing listens", async () => {
  assert.equal(await isRunning({ proxyUrl: "http://127.0.0.1:1" }), false);
});
