import json

import httpx
import pytest
import zstandard
from starlette.testclient import TestClient

import siftctx.wrap as wrap
from siftctx import compress_input
from siftctx.pipeline import Settings
from siftctx.proxy import build_app, route_for
from siftctx.store import default_store
from tests.test_compress import big_log
from tests.test_features import py_source


def responses_input(output, tool="shell"):
    return [
        {
            "type": "message",
            "role": "user",
            "content": [
                {"type": "input_text", "text": "<environment_context>cwd=/x</environment_context>"}
            ],
        },
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "why is the disk full?"}],
        },
        {"type": "function_call", "name": tool, "call_id": "call_1", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": output},
    ]


# ---------------------------------------------------------------- Responses API (Codex)


def test_codex_function_output_compressed():
    r = compress_input(responses_input(big_log()))
    out = r.messages[-1]["output"]
    assert out.startswith("[siftctx ref=") and "FATAL disk full" in out
    assert r.items[0].tool == "shell"


def test_codex_json_wrapped_output_keeps_error_line():
    payload = json.dumps({"output": big_log(), "metadata": {"exit_code": 1}})
    out = compress_input(responses_input(payload)).messages[-1]["output"]
    assert "FATAL disk full" in out and '"exit_code":1' in out


def test_codex_apply_patch_protected():
    items = responses_input(big_log(), tool="apply_patch")
    assert compress_input(items).messages[-1]["output"] == big_log()


def code_mode_input(script, output):
    """Codex code mode: one freeform `exec` tool whose JS calls the real tools."""
    return [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x"}]},
        {"type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": script},
        {
            "type": "custom_tool_call_output",
            "call_id": "c1",
            "output": [
                {"type": "input_text", "text": "Script completed\nOutput:\n"},
                {"type": "input_text", "text": output},
            ],
        },
    ]


def test_codex_code_mode_retrieve_not_compressed_again():
    # Seen live with Codex 0.172: the retrieved original came back through `exec`
    # and was compressed a second time, so retrieval never returned it in full.
    script = 'const r = await tools.mcp__siftctx__siftctx_retrieve({ref:"abc"}); text(r);'
    out = compress_input(code_mode_input(script, big_log())).messages[-1]["output"]
    assert out[1]["text"] == big_log()


def test_codex_code_mode_apply_patch_protected():
    script = "const r = await tools.apply_patch(`*** Begin Patch`); text(r);"
    out = compress_input(code_mode_input(script, big_log())).messages[-1]["output"]
    assert out[1]["text"] == big_log()


CODE_MODE_SETTINGS = (Settings(), Settings(aggressive=True, keep_fresh=2))


def codex_session(calls, pad=0):
    """Codex items: (kind, name, args or script, output) per call, then `pad` shell
    results (with pad=4, in aggressive mode every call above is stale)."""
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x"}]}]
    calls = list(calls) + [("function_call", "shell", "{}", "ok")] * pad
    for i, (kind, name, args, output) in enumerate(calls):
        field = "input" if kind == "custom_tool_call" else "arguments"
        items.append({"type": kind, "name": name, "call_id": f"c{i}", field: args})
        items.append({"type": f"{kind}_output", "call_id": f"c{i}", "output": output})
    return items


def out_of(items, i):
    return items[2 + 2 * i]["output"]


def codex_read(path):
    return ("function_call", "read_file", json.dumps({"path": path}), py_source(80))


def is_pointer(value):
    return isinstance(value, str) and value.startswith("[siftctx ref=") and "earlier read" in value


def check_edit_between_reads(script_call, settings):
    """`script_call` between two identical reads of src/a.py: its own output
    stays exact even when stale, and the later read is not turned into a pointer."""
    calls = [codex_read("src/a.py"), script_call, codex_read("src/a.py")]
    stale = compress_input(codex_session(calls, pad=4), settings).messages
    assert out_of(stale, 1) == script_call[3]
    fresh = compress_input(codex_session(calls), settings).messages
    assert out_of(fresh, 2) == py_source(80)
    # Control: with a harmless call in between, the later read does point back.
    calls[1] = ("custom_tool_call", "exec", 'text(await tools.exec_command({cmd:"ls"}));', "ok")
    assert is_pointer(out_of(compress_input(codex_session(calls), settings).messages, 2))


@pytest.mark.parametrize("settings", CODE_MODE_SETTINGS)
def test_codex_freeform_apply_patch_mentioning_tools_read_stays_exact(settings):
    """Only the code-mode `exec` script is scanned for `tools.x(` calls; a patch
    that happens to contain `tools.read(` is still an apply_patch."""
    patch = (
        "*** Begin Patch\n*** Update File: src/a.py\n"
        "+data = await tools.read({path: 'x'})\n*** End Patch"
    )
    check_edit_between_reads(("custom_tool_call", "apply_patch", patch, big_log()), settings)


@pytest.mark.parametrize("settings", CODE_MODE_SETTINGS)
def test_codex_code_mode_read_then_patch_is_an_edit(settings):
    script = (
        'const b = await tools.read_file({path: "src/b.py"});\n'
        'await tools.apply_patch("*** Begin Patch\\n*** Update File: src/a.py\\n...");\n'
        "text(b);"
    )
    check_edit_between_reads(("custom_tool_call", "exec", script, big_log()), settings)


@pytest.mark.parametrize("settings", CODE_MODE_SETTINGS)
def test_codex_code_mode_patch_from_a_variable_blocks_later_dedupe(settings):
    script = "const p = makePatch();\nconst r = await tools.apply_patch(p);\ntext(r);"
    check_edit_between_reads(("custom_tool_call", "exec", script, big_log()), settings)


@pytest.mark.parametrize("settings", CODE_MODE_SETTINGS)
def test_codex_code_mode_read_and_retrieve_keeps_retrieved_text_exact(settings):
    script = (
        'const a = await tools.read_file({path: "src/a.py"});\n'
        'const r = await tools.mcp__siftctx__siftctx_retrieve({ref: "abc"});\ntext(r);'
    )
    items = codex_session([("custom_tool_call", "exec", script, big_log())], pad=4)
    assert out_of(compress_input(items, settings).messages, 0) == big_log()


@pytest.mark.parametrize("settings", CODE_MODE_SETTINGS)
@pytest.mark.parametrize(
    "script",
    [
        'const r = await tools["mcp__siftctx__siftctx_retrieve"]({ref: "abc"}); text(r);',
        "const {mcp__siftctx__siftctx_retrieve: get} = tools;\ntext(await get({ref: 'abc'}));",
        'text(await tools?.mcp__siftctx__siftctx_retrieve({ref: "abc"}));',
    ],
    ids=["bracket", "destructured", "optional"],
)
def test_codex_code_mode_retrieve_in_other_call_shapes_stays_exact(script, settings):
    items = codex_session([("custom_tool_call", "exec", script, big_log())], pad=4)
    assert out_of(compress_input(items, settings).messages, 0) == big_log()


@pytest.mark.parametrize("settings", CODE_MODE_SETTINGS)
@pytest.mark.parametrize(
    "script",
    [
        'const t = tools;\nawait t.apply_patch(mk("src/" + "a" + ".py"));\ntext("ok");',
        'await tools["apply_patch"](mk("src/" + "a" + ".py"));\ntext("ok");',
        'await tools.apply_patch.call(null, mk("src/" + "a" + ".py"));\ntext("ok");',
        'await run(tools, "src/" + "a" + ".py");\ntext("ok");',
    ],
    ids=["aliased", "bracket", "call", "passed-around"],
)
def test_codex_code_mode_edit_in_other_call_shapes_blocks_later_dedupe(script, settings):
    check_edit_between_reads(("custom_tool_call", "exec", script, big_log()), settings)


def test_shutdown_does_not_wait_for_a_stuck_tokenizer_warm_up(monkeypatch):
    """Offline, loading tiktoken's encoding can hang; stopping the proxy must not."""
    import threading
    import time

    from siftctx import tokens

    release = threading.Event()
    monkeypatch.setattr(tokens, "_encoder", lambda: release.wait(30))
    app = build_app(store=default_store(), transport=httpx.MockTransport(lambda r: None))
    done = threading.Event()

    def run():
        with TestClient(app):
            pass
        done.set()

    started = time.monotonic()
    threading.Thread(target=run, daemon=True).start()
    try:
        assert done.wait(5), "shutdown waited for the tokenizer"
        assert time.monotonic() - started < 5
    finally:
        release.set()


def test_codex_code_mode_shell_output_compressed():
    script = 'const r = await tools.exec_command({cmd:"cat build.log"}); text(r.output);'
    out = compress_input(code_mode_input(script, big_log())).messages[-1]["output"]
    assert out[1]["text"].startswith("[siftctx ref=")


def test_injected_context_does_not_steer_relevance():
    lines = [f"INFO worker {i} heartbeat" for i in range(2000)]
    lines[999] = "INFO cwd scan complete"  # matches 'cwd' from the injected block only
    out = compress_input(responses_input("\n".join(lines))).messages[-1]["output"]
    assert "cwd scan complete" not in out


# ---------------------------------------------------------------- routing


@pytest.mark.parametrize(
    "path,headers,expected",
    [
        ("/v1/messages", {"anthropic-version": "1"}, "https://api.anthropic.com/v1/messages"),
        ("/v1/responses", {}, "https://api.openai.com/v1/responses"),
        (
            "/v1/responses",
            {"chatgpt-account-id": "a"},
            "https://chatgpt.com/backend-api/codex/responses",
        ),
        ("/copilot/chat/completions", {}, "https://api.githubcopilot.com/chat/completions"),
        ("/copilot/v1/messages", {}, "https://api.githubcopilot.com/v1/messages"),
    ],
)
def test_routes(path, headers, expected):
    assert route_for(path, headers)[1] == expected


def make_client():
    seen = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    return TestClient(app, base_url="http://127.0.0.1"), seen


def test_codex_chatgpt_request_compressed_including_zstd_body():
    client, seen = make_client()
    body = json.dumps({"model": "gpt-5", "input": responses_input(big_log())}).encode()
    r = client.post(
        "/v1/responses",
        content=zstandard.ZstdCompressor().compress(body),
        headers={
            "content-encoding": "zstd",
            "chatgpt-account-id": "acct",
            "authorization": "Bearer t",
            "user-agent": "codex_cli_rs/0.172.0",
        },
    )
    assert r.status_code == 200
    assert seen["url"] == "https://chatgpt.com/backend-api/codex/responses"
    assert "content-encoding" not in seen["headers"]
    assert seen["headers"]["authorization"] == "Bearer t"
    assert "FATAL disk full" in seen["body"]["input"][-1]["output"]
    assert default_store().dashboard(0, 3600)["by_agent"][0]["name"] == "codex"


def test_copilot_request_compressed():
    client, seen = make_client()
    msgs = [
        {"role": "user", "content": "what failed"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c", "content": big_log()},
    ]
    client.post("/copilot/chat/completions", json={"model": "gpt-4.1", "messages": msgs})
    assert seen["url"] == "https://api.githubcopilot.com/chat/completions"
    assert seen["body"]["messages"][-1]["content"].startswith("[siftctx ref=")
    agents = default_store().dashboard(0, 3600)["by_agent"]
    assert agents[0]["name"] == "copilot" and agents[0]["saved"] > 0


# ------------------------------------------- base-URL agents (Cline, Roo, Kilo, Continue)

# The request each extension sends once its provider base URL points at the
# proxy: Cline, Roo Code and Kilo Code (Anthropic provider, base URL
# http://127.0.0.1:8787) use the Anthropic SDK, which posts to {base}/v1/messages;
# their "OpenAI Compatible" provider (base URL http://127.0.0.1:8787/v1) and
# Continue's openai provider (apiBase http://127.0.0.1:8787/v1/) post to
# /v1/chat/completions; Continue's anthropic provider (apiBase
# http://127.0.0.1:8787/v1/) posts to /v1/messages.
ANTHROPIC_TOOL_TURN = [
    {"role": "user", "content": "why did the build fail?"},
    {
        "role": "assistant",
        "content": [{"type": "tool_use", "id": "t1", "name": "execute_command", "input": {}}],
    },
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": ""}]},
]


@pytest.mark.parametrize(
    "path, headers, body, upstream",
    [
        (
            "/v1/messages",
            {"x-api-key": "sk-ant-test", "anthropic-version": "2023-06-01"},
            {"model": "claude-x", "max_tokens": 10, "messages": ANTHROPIC_TOOL_TURN},
            "https://api.anthropic.com/v1/messages",
        ),
        (
            "/v1/chat/completions",
            {"authorization": "Bearer sk-test"},
            {
                "model": "gpt-x",
                "stream": True,
                "messages": [
                    {"role": "user", "content": "why did the build fail?"},
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {"name": "execute_command", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c1", "content": ""},
                ],
            },
            "https://api.openai.com/v1/chat/completions",
        ),
    ],
)
def test_base_url_extensions_routed_and_compressed(path, headers, body, upstream):
    body = json.loads(json.dumps(body))
    last = body["messages"][-1]
    if isinstance(last["content"], list):
        last["content"][0]["content"] = big_log()
    else:
        last["content"] = big_log()
    body["unknown_field"] = {"kept": True}
    client, seen = make_client()
    r = client.post(path, json=body, headers=headers)
    assert r.status_code == 200
    assert seen["url"] == upstream
    for key, value in headers.items():
        assert seen["headers"][key] == value  # the extension's own key is forwarded as is
    assert seen["body"]["unknown_field"] == {"kept": True}
    sent = json.dumps(seen["body"]["messages"][-1])
    assert "[siftctx ref=" in sent and "FATAL disk full" in sent


# ---------------------------------------------------------------- dashboard


def test_dashboard_page_and_api():
    client, _ = make_client()
    client.post(
        "/copilot/chat/completions",
        json={
            "model": "m",
            "messages": [{"role": "tool", "tool_call_id": "x", "content": big_log()}],
        },
    )
    assert "Siftctx dashboard" in client.get("/siftctx").text
    data = client.get("/siftctx/api/dashboard?range=7d").json()
    assert data["range"] == "7d" and data["bucket_seconds"] == 6 * 3600
    assert data["summary"]["requests"] == 1 and data["summary"]["tokens_saved"] > 0
    assert data["by_kind"][0]["name"] == "lines"
    assert len(data["series"]) == 1 and data["recent"][0]["agent"] == "copilot"


# ---------------------------------------------------------------- wrappers


@pytest.fixture
def fake_bins(monkeypatch, tmp_path):
    monkeypatch.setattr(wrap.shutil, "which", lambda b: f"/bin/{b}")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return tmp_path


def test_codex_command_selects_proxy_provider(fake_bins):
    (fake_bins / "codex").mkdir()
    (fake_bins / "codex" / "auth.json").write_text("{}")
    cmd, _ = wrap.codex_command(9000, ["exec", "hi"])
    joined = " ".join(cmd)
    assert 'base_url="http://127.0.0.1:9000/v1"' in joined
    assert "requires_openai_auth=true" in joined and 'model_provider="siftctx"' in cmd
    assert cmd[-2:] == ["exec", "hi"]


def test_codex_command_api_key_without_login(fake_bins, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    cmd, _ = wrap.codex_command(9000, [])
    assert 'env_key="OPENAI_API_KEY"' in " ".join(cmd)


def test_copilot_env_points_at_proxy_and_drops_byok(fake_bins, monkeypatch):
    monkeypatch.setenv("COPILOT_PROVIDER_BASE_URL", "http://elsewhere")
    cmd, env = wrap.copilot_command(9000, ["-p", "hi"])
    assert env["COPILOT_API_URL"] == "http://127.0.0.1:9000/copilot"
    assert "COPILOT_PROVIDER_BASE_URL" not in env
    assert cmd[-2:] == ["-p", "hi"]


def test_claude_env(fake_bins):
    _, env = wrap.claude_command(9000, [])
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9000"


def test_claude_wrap_port_beats_settings_env(fake_bins, monkeypatch):
    # Seen live: `siftctx connect` puts env.ANTHROPIC_BASE_URL (port 8787) in
    # settings.json, which Claude Code prefers over the process environment, so
    # `siftctx wrap claude --port N` still went to 8787. --settings outranks it.
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Key: secret")
    cmd, env = wrap.claude_command(9000, ["-p", "hi"])
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings["env"] == {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9000"}
    assert "secret" not in " ".join(cmd)  # custom headers stay out of the command line
    assert "X-Gateway-Key: secret" in env["ANTHROPIC_CUSTOM_HEADERS"]


def test_shared_proxy_stopped_only_by_last_session(monkeypatch):
    killed = []
    monkeypatch.setattr(
        wrap.os, "kill", lambda pid, sig: killed.append((pid, sig)) if sig else None
    )
    wrap._pidfile(9000).write_text("4242")
    first = wrap._register(9000)
    other = wrap._sessions_dir() / "9000-777"
    other.write_text(str(wrap.os.getppid()))  # another live session
    wrap._release(9000, first)
    assert not killed and wrap._pidfile(9000).exists()
    wrap._release(9000, other)
    assert killed == [(4242, wrap.signal.SIGTERM)] and not wrap._pidfile(9000).exists()


@pytest.mark.parametrize(
    "argv,port,extra",
    [
        (["wrap", "codex", "--port", "9100", "exec", "hi"], 9100, ["exec", "hi"]),
        (["wrap", "--port", "9101", "codex", "exec"], 9101, ["exec"]),
        (["wrap", "codex", "--port=9102", "--", "--port", "x"], 9102, ["--port", "x"]),
        (["wrap", "copilot"], 8787, []),
    ],
)
def test_cli_wrap_port_parsing(monkeypatch, argv, port, extra):
    from siftctx import cli

    calls = []
    monkeypatch.setattr(
        wrap, "wrap", lambda agent, p, e, opts=None: calls.append((agent, p, e)) or 0
    )
    assert cli.main(argv) == 0
    assert calls[0][1:] == (port, extra)
