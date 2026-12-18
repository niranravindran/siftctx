import gzip
import json

import httpx
from starlette.testclient import TestClient

from siftctx import usage
from siftctx.proxy import build_app
from siftctx.store import default_store
from tests.test_compress import anthropic_msgs, big_log

ANTHROPIC_SSE = (
    b"event: message_start\n"
    b'data: {"type":"message_start","message":{"usage":{"input_tokens":12,'
    b'"cache_creation_input_tokens":300,"cache_read_input_tokens":9000,"output_tokens":1}}}\n\n'
    b"event: content_block_delta\n"
    b'data: {"type":"content_block_delta","delta":{"text":"' + b"x" * 200_000 + b'"}}\n\n'
    b"event: message_delta\n"
    b'data: {"type":"message_delta","usage":{"output_tokens":420}}\n\n'
)


def test_parse_each_provider():
    a = usage.Tap()
    a.feed(ANTHROPIC_SSE)
    assert usage.parse(a.text(), "anthropic") == {
        "input_tokens": 12,
        "cache_read": 9000,
        "cache_write": 300,
        "output_tokens": 420,
    }
    chat = (
        'data: {"usage":{"prompt_tokens":1000,"completion_tokens":50,'
        '"prompt_tokens_details":{"cached_tokens":800}}}'
    )
    assert usage.parse(chat, "openai") == {
        "input_tokens": 200,
        "cache_read": 800,
        "cache_write": 0,
        "output_tokens": 50,
    }
    responses = (
        '{"type":"response.completed","response":{"usage":{"input_tokens":5000,'
        '"input_tokens_details":{"cached_tokens":4096},"output_tokens":70}}}'
    )
    assert usage.parse(responses, "openai")["cache_read"] == 4096
    gemini = (
        '{"usageMetadata":{"promptTokenCount":3000,"cachedContentTokenCount":2000,'
        '"candidatesTokenCount":9}}'
    )
    assert usage.parse(gemini, "gemini") == {
        "input_tokens": 1000,
        "cache_read": 2000,
        "cache_write": 0,
        "output_tokens": 9,
    }


def test_responses_usage_not_overwritten_by_tool_usage():
    # The ChatGPT Codex backend nests per-item counts in `usage` and follows it
    # with per-tool zero counts
    # (seen live with Codex 0.172); those must not replace the real figures.
    completed = (
        '{"type":"response.completed","response":{"usage":{"input_tokens":13872,'
        '"input_tokens_details":{"cached_tokens":12755,"cache_write_tokens":0},'
        '"output_tokens":33,"output_tokens_details":{"reasoning_tokens":0},'
        '"total_tokens":13905,"attribution":{"items":{"msg_1":{"input_tokens":2,'
        '"cached_tokens":0,"output_tokens":22}}}},"tool_usage":{"image_gen":{"input_tokens":0,'
        '"output_tokens":0,"total_tokens":0}}}}'
    )
    assert usage.parse(completed, "chatgpt") == {
        "input_tokens": 1117,
        "cache_read": 12755,
        "cache_write": 0,
        "output_tokens": 33,
    }


def test_gzip_reply_is_read_and_passed_on_unchanged():
    packed = gzip.compress(ANTHROPIC_SSE)
    tap = usage.Tap(encoding="gzip")
    for i in range(0, len(packed), 1000):
        tap.feed(packed[i : i + 1000])
    assert usage.parse(tap.text(), "anthropic")["cache_read"] == 9000
    assert not usage.Tap(encoding="compress").ok


def test_proxy_records_breakdown_and_cache_use():
    sent = {}

    def upstream(request):
        sent["raw"] = request.content
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream", "content-encoding": "gzip"},
            stream=httpx.ByteStream(gzip.compress(ANTHROPIC_SSE)),
        )

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    client = TestClient(app, base_url="http://127.0.0.1")
    body = {
        "model": "claude-x",
        "system": "You are a careful assistant. " * 50,
        "tools": [{"name": "Bash", "description": "Run a command. " * 40, "input_schema": {}}],
        "messages": anthropic_msgs(big_log()),
    }
    r = client.post("/v1/messages", json=body, headers={"anthropic-version": "2023-06-01"})
    assert r.content == ANTHROPIC_SSE  # the test client decodes the gzip it was sent
    import time

    for _ in range(100):  # usage is saved off the event loop
        ctx = default_store().context()
        if ctx["cache_read"]:
            break
        time.sleep(0.02)
    assert ctx["requests"] == 1 and ctx["avg"]["system"] > 200 and ctx["avg"]["tools"] > 100
    assert ctx["cache_read"] == 9000 and ctx["cache_hit_percent"] == round(100 * 9000 / 9312, 1)
    assert json.loads(sent["raw"])["system"] == body["system"]


def test_current_session_starts_after_a_break(tmp_path):
    from siftctx.pipeline import CompressResult
    from siftctx.store import Store

    store = Store(tmp_path / "s.db")
    r = CompressResult([], 1000, 400, [])
    for ts in (0, 100, 5000, 5100, 5200):  # a break between 100 and 5000
        store.record("claude", "anthropic", "m", r)
        store._conn.execute(
            "UPDATE request_log SET ts = ? WHERE rowid = (SELECT MAX(rowid) FROM request_log)",
            (ts,),
        )
    store._conn.commit()
    s = store.current_session(gap=1800, now=5300)
    assert s == {"since": 5000, "requests": 3, "tokens_saved": 1800}
    assert store.current_session(gap=1800, now=9000)["since"] is None


def test_system_prompt_is_counted_before_siftctx_adds_to_it(monkeypatch):
    from siftctx import config as config_mod
    from siftctx import proxy
    from siftctx.pipeline import Settings

    cfg = config_mod.Config(steering={"concise": True})
    body = {"model": "m", "system": "short", "messages": anthropic_msgs(big_log())}
    out = proxy.process_request(
        json.dumps(body).encode(), Settings(), default_store(), cfg, "claude", "anthropic"
    )
    assert "concise" in json.loads(out)["system"].lower()  # steering did add text
    assert default_store().context()["avg"]["system"] <= 2
