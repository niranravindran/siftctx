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


# Shorter replies (`[steering] concise`): one fixed instruction appended to the system prompt.


def _concise_client(enabled=True):
    from siftctx import config

    seen = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    cfg = config.Config(steering={"concise": True}) if enabled else config.Config()
    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream), cfg=cfg)
    return TestClient(app, base_url="http://127.0.0.1"), seen


_USER = [{"role": "user", "content": "hi"}]
_CONCISE_BODIES = {
    "anthropic-string": ("/v1/messages", {"model": "c", "system": "Base.", "messages": _USER}),
    "anthropic-blocks": (
        "/v1/messages",
        {
            "model": "c",
            "system": [{"type": "text", "text": "Base.", "cache_control": {"type": "ephemeral"}}],
            "messages": _USER,
        },
    ),
    "chat": (
        "/v1/chat/completions",
        {"model": "g", "messages": [{"role": "system", "content": "Base."}, *_USER]},
    ),
    "chat-developer-parts": (
        "/v1/chat/completions",
        {
            "model": "g",
            "messages": [{"role": "developer", "content": [{"type": "text", "text": "Base."}]}]
            + _USER,
        },
    ),
    "responses": (
        "/v1/responses",
        {"model": "g", "instructions": "Base.", "input": [{"role": "user", "content": "hi"}]},
    ),
    "gemini": (
        "/gemini/v1beta/models/x:generateContent",
        {
            "systemInstruction": {"parts": [{"text": "Base."}]},
            "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
        },
    ),
    "gemini-snake-case": (
        "/gemini/v1beta/models/x:generateContent",
        {
            "system_instruction": {"parts": [{"text": "Base."}]},
            "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
        },
    ),
}


def _system_text(kind: str, body: dict) -> str:
    if kind.startswith("anthropic"):
        return json.dumps(body["system"])
    if kind.startswith("chat"):
        return json.dumps([m for m in body["messages"] if m["role"] in ("system", "developer")])
    if kind == "responses":
        return body["instructions"]
    return json.dumps(body.get("systemInstruction")) + json.dumps(body.get("system_instruction"))


def _post(client, kind, body):
    path, _ = _CONCISE_BODIES[kind]
    headers = {"anthropic-version": "2023-06-01"} if kind.startswith("anthropic") else {}
    client.post(path, json=body, headers=headers)


def test_concise_instruction_keeps_code_whole():
    from siftctx import learn

    assert "Code, commands and tool calls are unaffected" in learn.CONCISE_INSTRUCTION


def test_concise_appended_once_per_format_and_idempotent():
    import copy

    from siftctx import learn

    expected = json.dumps(learn.CONCISE_INSTRUCTION)[1:-1]  # as it appears in JSON
    for kind, (_, body) in _CONCISE_BODIES.items():
        client, seen = _concise_client()
        _post(client, kind, copy.deepcopy(body))
        first = seen[-1]
        text = _system_text(kind, first)
        assert "Base." in text and text.count(expected) == 1, kind
        assert text.index("Base.") < text.index(expected), kind  # appended, not prepended
        # The user's message is untouched.
        key = next(k for k in ("messages", "input", "contents") if k in body)
        user = [m for m in first[key] if m.get("role") == "user"]
        assert user == [m for m in body[key] if m.get("role") == "user"], kind
        # A request that already carries the instruction is forwarded unchanged.
        _post(client, kind, copy.deepcopy(first))
        assert seen[-1] == first, kind
        if kind.startswith("chat"):  # added to the existing message, not a second one
            roles = [m["role"] for m in first["messages"]]
            assert roles.count("system") + roles.count("developer") == 1, kind


def test_concise_no_leading_blank_lines_without_instructions():
    from siftctx import learn

    client, seen = _concise_client()
    client.post("/v1/responses", json={"model": "g", "input": [{"role": "user", "content": "hi"}]})
    assert seen[-1]["instructions"] == learn.CONCISE_INSTRUCTION
    client.post(
        "/v1/chat/completions",
        json={"model": "g", "messages": [{"role": "system", "content": ""}, *_USER]},
    )
    assert seen[-1]["messages"][0]["content"] == learn.CONCISE_INSTRUCTION


def test_concise_off_by_default():
    import copy

    for kind, (_, body) in _CONCISE_BODIES.items():
        client, seen = _concise_client(enabled=False)
        _post(client, kind, copy.deepcopy(body))
        assert seen[-1] == body, kind


def test_concise_deterministic_for_prompt_cache():
    import copy

    for kind, (_, body) in _CONCISE_BODIES.items():
        client, seen = _concise_client()
        for _ in range(3):
            _post(client, kind, copy.deepcopy(body))
        assert seen[0] == seen[1] == seen[2], kind
        # A later turn (more messages, same system prompt) gets the same system prompt.
        later = copy.deepcopy(body)
        key = next(k for k in ("messages", "input", "contents") if k in later)
        later[key] = later[key] + copy.deepcopy(later[key][-1:])
        _post(client, kind, later)
        assert _system_text(kind, seen[-1]) == _system_text(kind, seen[0]), kind


def test_unknown_siftctx_paths_are_never_forwarded():
    """An editor extension newer than the proxy may call API routes this version
    lacks: they must get a local 404, not go to a provider with the token."""
    client, seen = make_client()
    token = {"x-siftctx-token": "t0ps3cret"}
    for method, path in [
        ("GET", "/siftctx/api/nope?q=secret"),
        ("GET", "/siftctx/anything"),
        ("POST", "/siftctx/api/originals"),
        ("GET", "/siftctx/"),
    ]:
        r = client.request(method, path, headers=token)
        assert r.status_code == 404, path
    assert seen == {}


def test_siftctx_headers_never_reach_the_provider():
    client, seen = make_client()
    client.post(
        "/v1/messages",
        json={"model": "claude-x", "max_tokens": 1, "messages": []},
        headers={
            "x-api-key": "secret",
            "anthropic-version": "2023-06-01",
            "x-siftctx-token": "t0ps3cret",
            "X-Siftctx-Other": "1",
        },
    )
    assert seen["headers"]["x-api-key"] == "secret"
    assert not any(k.lower().startswith("x-siftctx-") for k in seen["headers"])


def test_unrouted_siftctx_paths_match_in_any_case():
    client, seen = make_client()
    for path in ("/SIFTCTX/api/nope?q=x", "/SiftCtx", "/Siftctx/anything"):
        assert client.get(path, headers={"x-siftctx-token": "t"}).status_code == 404, path
    assert seen == {}


def _client_for(handler):
    app = build_app(store=default_store(), transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1")


def test_unreachable_upstream_is_a_clean_502(caplog):
    def down(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = _client_for(down)
    r = client.post(
        "/v1/nope?k=v",
        json={"secret-body": 1},
        headers={"x-api-key": "sk-secret", "anthropic-version": "2023-06-01"},
    )
    assert r.status_code == 502
    assert r.json() == {"error": "upstream unreachable: api.anthropic.com"}
    logged = caplog.text
    assert "sk-secret" not in logged and "secret-body" not in logged
    assert "Traceback" not in logged


class _BreaksMidway(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"partial": '
        raise httpx.ReadError("connection reset")


def test_upstream_breaking_mid_stream_ends_the_body_without_crashing():
    def flaky(request):
        return httpx.Response(
            200, headers={"content-type": "application/json"}, stream=_BreaksMidway()
        )

    client = _client_for(flaky)
    r = client.post(
        "/v1/messages",
        json={"model": "claude-x", "max_tokens": 1, "messages": []},
        headers={"x-api-key": "k", "anthropic-version": "2023-06-01"},
    )
    assert r.status_code == 200 and r.content == b'{"partial": '
