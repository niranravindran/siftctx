import json

import httpx
from starlette.testclient import TestClient

from siftctx.proxy import build_app
from siftctx.store import default_store
from tests.test_compress import anthropic_msgs, big_log


def make_client():
    seen = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["raw"] = request.content
        try:
            seen["body"] = json.loads(request.content)
        except ValueError:
            seen["body"] = None
        # A real streamed body (Response(json=...) is pre-read and can't be streamed raw).
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=httpx.ByteStream(b'{"id": "msg_1", "type": "message"}'),
        )

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    return TestClient(app, base_url="http://127.0.0.1"), seen


def test_messages_request_is_compressed_and_forwarded():
    client, seen = make_client()
    body = {
        "model": "claude-x",
        "max_tokens": 100,
        "system": "sys",
        "messages": anthropic_msgs(big_log()),
    }
    r = client.post(
        "/v1/messages",
        json=body,
        headers={"x-api-key": "secret", "anthropic-version": "2023-06-01"},
    )
    assert r.status_code == 200 and r.json()["id"] == "msg_1"
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "secret"
    forwarded = seen["body"]
    assert forwarded["system"] == "sys" and forwarded["max_tokens"] == 100
    result = forwarded["messages"][-1]["content"][0]["content"]
    assert result.startswith("[siftctx ref=") and "FATAL" in result
    assert default_store().stats()["requests"] == 1


def test_openai_path_goes_to_openai():
    client, seen = make_client()
    client.post(
        "/v1/chat/completions",
        json={"model": "gpt", "messages": []},
        headers={"authorization": "Bearer k"},
    )
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"


def test_other_paths_pass_through_and_bad_json_untouched():
    client, seen = make_client()
    r = client.post("/v1/messages", content=b"not json", headers={"anthropic-version": "1"})
    assert r.status_code == 200 and seen["raw"] == b"not json"
    client.get("/v1/models?limit=2", headers={"anthropic-version": "1"})
    assert seen["url"] == "https://api.anthropic.com/v1/models?limit=2"


def test_health():
    client, _ = make_client()
    assert client.get("/siftctx/health").json()["service"] == "siftctx"
