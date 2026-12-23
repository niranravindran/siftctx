import asyncio
import base64
import io
import json
import sqlite3

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

import siftctx.wrap as wrap
from siftctx import bench, config, learn, mcp_install, memory, service
from siftctx.code import compress_code
from siftctx.compressors import kind_of, query_terms
from siftctx.integrations import wrap_anthropic, wrap_openai
from siftctx.mcp_server import memory_save, memory_search, retrieve, search_all
from siftctx.pipeline import Settings, compress, compress_contents
from siftctx.prose import compress_prose_extractive
from siftctx.proxy import build_app, route_for
from siftctx.store import Store, default_store
from siftctx.tokens import count_messages
from tests.test_compress import big_log, openai_msgs

# ---------------------------------------------------------------- code


def py_source(n=40):
    funcs = []
    for i in range(n):
        body = "\n".join(f"    x{j} = step({j}, {i})" for j in range(8))
        funcs.append(f'def handler_{i}(data):\n    """Doc {i}."""\n{body}\n    return x7\n')
    funcs[17] = (
        "def load_config(path):\n"
        + "\n".join(f"    part{j} = read(path, {j})" for j in range(8))
        + "\n    raise ConfigError('missing region')\n"
    )
    return "import os\n\n\n" + "\n\n".join(funcs)


def test_python_bodies_fold_but_signatures_and_docstrings_stay():
    out = compress_code(py_source(), frozenset())
    assert "def handler_3(data):" in out and '"""Doc 3."""' in out
    assert "x5 = step" not in out and "lines of body omitted" in out
    assert "import os" in out


def test_python_body_matching_question_is_kept():
    out = compress_code(py_source(), query_terms("Where is ConfigError raised?"))
    assert "raise ConfigError('missing region')" in out
    assert "x5 = step(5, 3)" not in out


def test_brace_language_folds():
    body = "\n".join(f"  a += {j};" for j in range(8))
    funcs = "\n".join(f"function f{i}(a) {{\n{body}\n  return a;\n}}" for i in range(30))
    out = compress_code(funcs, frozenset())
    assert "function f4(a) {" in out and "a += 5;" not in out and "// [siftctx" in out


def test_numbered_source_folds_and_keeps_numbers():
    numbered = "\n".join(f"{i + 1:6}\t{ln}" for i, ln in enumerate(py_source().splitlines()))
    assert kind_of(numbered) == "code"
    out = compress_code(numbered, frozenset())
    assert "def handler_3(data):" in out and "lines of body omitted" in out
    assert out.splitlines()[0].strip().startswith("1\t")


def test_large_code_result_is_folded_in_pipeline():
    src = py_source(120)
    r = compress(openai_msgs(src, question="explain handlers", tool="cat"))
    assert r.items and r.items[0].kind == "code"
    assert "def handler_100(data):" in r.messages[-1]["content"]


# ---------------------------------------------------------------- prose


def doc():
    filler = [
        "The committee met on Tuesday to review the schedule for the next release.",
        "Several people asked whether the onboarding guide could be shortened.",
        "A long discussion about meeting room booking took most of the afternoon.",
        "Everyone agreed the office plants needed more regular watering.",
        "The newsletter will move to a monthly cadence starting in spring.",
    ]
    paras = [" ".join(f"{s} ({p}.{i})" for i, s in enumerate(filler)) for p in range(30)]
    paras[21] = "Churn rose to 9 percent after the price increase in March."
    return "\n\n".join(paras)


def test_prose_detected_and_question_sentence_kept():
    text = doc()
    assert kind_of(text) == "prose"
    out = compress_prose_extractive(text, query_terms("what happened to churn after the price"))
    assert "Churn rose to 9 percent" in out
    assert len(out) < len(text) * 0.5 and "sentences omitted" in out


def test_prose_in_pipeline():
    r = compress(openai_msgs(doc(), question="What happened to churn?", tool="WebFetch"))
    assert r.items[0].kind == "prose" and "Churn rose" in r.messages[-1]["content"]


# ---------------------------------------------------------------- images


def png_b64(w, h):
    img = Image.new("RGB", (w, h), (200, 30, 30))
    for x in range(0, w, 50):  # some detail so it isn't trivially compressible
        img.paste((x % 255, 90, 160), (x, 0, x + 10, h))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def test_large_image_downscaled_in_anthropic_message():
    big = png_b64(4000, 3000)
    msgs = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": big},
                },
                {"type": "text", "text": "what is this?"},
            ],
        }
    ]
    r = compress(msgs)
    src = r.messages[0]["content"][0]["source"]
    w, h = Image.open(io.BytesIO(base64.b64decode(src["data"]))).size
    assert max(w, h) == 1568 and r.items[0].kind == "image"
    assert r.tokens_before > r.tokens_after > 0
    # Counted by pixels, not base64 length: 4000x3000/750 = 16000 image tokens.
    assert 16000 <= r.tokens_before < 17000


def test_small_image_untouched_and_openai_data_url_shrunk():
    small = png_b64(400, 300)
    big = png_b64(3000, 3000)
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{small}"}},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{big}"}},
            ],
        }
    ]
    r = compress(msgs)
    assert r.messages[0]["content"][0]["image_url"]["url"].endswith(small)
    assert len(r.messages[0]["content"][1]["image_url"]["url"]) < len(big)


def test_images_can_be_disabled():
    big = png_b64(3000, 3000)
    msgs = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": big},
                }
            ],
        }
    ]
    r = compress(msgs, settings=Settings(images=False))
    assert r.messages == msgs and not r.items


def test_count_messages_uses_pixels():
    msgs = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": png_b64(1500, 750),
                    },
                }
            ],
        }
    ]
    assert 1500 <= count_messages(msgs) < 1600


# ---------------------------------------------------------------- retrieval & search


def test_retrieve_ranks_best_windows():
    lines = [f"INFO heartbeat {i}" for i in range(3000)]
    lines[2500] = "WARN connection pool exhausted for database replica-2"
    text = "\n".join(lines)
    ref = default_store().put(text)
    out = retrieve(ref, "database pool exhausted")
    assert "connection pool exhausted" in out and "--- lines 249" in out
    assert len(out) < 2000


def test_search_across_originals():
    store = default_store()
    store.put("deploy log\nrollout of payments-service failed at step migrate\n" * 50)
    store.put("unrelated output about images " * 100)
    out = search_all("payments migrate")
    assert out.count('ref="') == 1 and "payments" in out


# ---------------------------------------------------------------- protection & budget


def test_protect_recent_leaves_latest_result():
    msgs = openai_msgs(big_log())
    msgs += [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c2", "type": "function", "function": {"name": "logs", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c2", "content": big_log()},
    ]
    r = compress(msgs, settings=Settings(protect_recent=1))
    assert r.messages[3]["content"].startswith("[siftctx")
    assert r.messages[5]["content"] == big_log()


def test_budget_compresses_smaller_results():
    medium = "\n".join(f"line {i} of moderately sized output with words" for i in range(25))
    msgs = openai_msgs(medium)
    assert not compress(msgs).items  # under the normal 400-token threshold... or not worth it
    r = compress(
        msgs + [{"role": "user", "content": "x " * 5000}], settings=Settings(budget_tokens=2000)
    )
    assert r.items


# ---------------------------------------------------------------- Gemini


def gemini_contents(output):
    return [
        {"role": "user", "parts": [{"text": "why did the deploy fail?"}]},
        {"role": "model", "parts": [{"functionCall": {"name": "run_shell_command", "args": {}}}]},
        {
            "role": "user",
            "parts": [
                {"functionResponse": {"name": "run_shell_command", "response": {"output": output}}}
            ],
        },
    ]


def test_gemini_function_response_compressed():
    r = compress_contents(gemini_contents(big_log()))
    out = r.messages[-1]["parts"][0]["functionResponse"]["response"]["output"]
    assert out.startswith("[siftctx ref=") and "FATAL disk full" in out


def test_gemini_read_file_protected():
    contents = gemini_contents(big_log())
    contents[2]["parts"][0]["functionResponse"]["name"] = "read_file"
    assert compress_contents(contents).messages == contents


# ---------------------------------------------------------------- proxy features


def client_for(cfg=None):
    seen = {}

    def upstream(request):
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        try:
            seen["body"] = json.loads(request.content)
        except ValueError:
            seen["body"] = None
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(
        store=default_store(), transport=httpx.MockTransport(upstream), cfg=cfg or config.Config()
    )
    return TestClient(app, base_url="http://127.0.0.1"), seen


def test_gemini_routes():
    assert route_for("/gemini/v1beta/models/g:generateContent", {})[1] == (
        "https://generativelanguage.googleapis.com/v1beta/models/g:generateContent"
    )
    assert route_for("/gemini-code-assist/v1internal:generateContent", {})[1] == (
        "https://cloudcode-pa.googleapis.com/v1internal:generateContent"
    )


def test_code_assist_envelope_compressed():
    client, seen = client_for()
    body = {
        "model": "gemini-2.5-pro",
        "project": "p",
        "request": {"contents": gemini_contents(big_log())},
    }
    client.post("/gemini-code-assist/v1internal:streamGenerateContent?alt=sse", json=body)
    assert seen["url"].endswith("/v1internal:streamGenerateContent?alt=sse")
    resp = seen["body"]["request"]["contents"][-1]["parts"][0]["functionResponse"]["response"]
    assert "FATAL" in resp["output"] and resp["output"].startswith("[siftctx")


def test_custom_upstream_route():
    cfg = config.Config(upstreams={"local": "http://127.0.0.1:11434"})
    client, seen = client_for(cfg)
    client.post("/u/local/v1/chat/completions", json={"model": "m", "messages": []})
    assert seen["url"] == "http://127.0.0.1:11434/v1/chat/completions"


def test_project_header_recorded_and_not_forwarded():
    client, seen = client_for()
    client.post(
        "/v1/messages",
        json={"model": "c", "messages": [{"role": "user", "content": "hi"}]},
        headers={"anthropic-version": "1", "x-siftctx-project": "shop"},
    )
    assert "x-siftctx-project" not in seen["headers"]
    assert default_store().execute("SELECT project FROM request_log")[0][0] == "shop"


def test_corrections_detected_from_answered_user_turn():
    client, _ = client_for()
    msgs = [{"role": "user", "content": "Don't use mocks in the integration tests. Fix the bug."}]
    msgs.append({"role": "assistant", "content": "Fixed."})
    msgs.append({"role": "user", "content": "thanks"})
    client.post(
        "/v1/messages",
        json={"model": "c", "messages": msgs},
        headers={"anthropic-version": "1", "x-siftctx-project": "shop"},
    )
    pending = learn.pending("shop")
    assert [p["text"] for p in pending] == ["Don't use mocks in the integration tests."]


def test_concise_and_memory_steering_anthropic():
    memory.add("Deploys go through the staging branch first", project="shop")
    cfg = config.Config(steering={"concise": True, "inject_memories": True})
    client, seen = client_for(cfg)
    body = {
        "model": "c",
        "system": [{"type": "text", "text": "You are Claude Code."}],
        "messages": [{"role": "user", "content": "hi"}],
    }
    client.post(
        "/v1/messages", json=body, headers={"anthropic-version": "1", "x-siftctx-project": "shop"}
    )
    system = seen["body"]["system"]
    assert system[0]["text"] == "You are Claude Code." and len(system) == 2
    assert learn.CONCISE_INSTRUCTION in system[1]["text"] and "staging branch" in system[1]["text"]


def test_concise_steering_other_formats():
    cfg = config.Config(steering={"concise": True})
    client, seen = client_for(cfg)
    client.post(
        "/v1/chat/completions", json={"model": "g", "messages": [{"role": "user", "content": "hi"}]}
    )
    assert seen["body"]["messages"][0] == {"role": "system", "content": learn.CONCISE_INSTRUCTION}
    client.post("/v1/responses", json={"model": "g", "input": [], "instructions": "Base."})
    assert (
        seen["body"]["instructions"].startswith("Base.")
        and "concise" in seen["body"]["instructions"]
    )
    client.post("/gemini/v1beta/models/x:generateContent", json={"contents": []})
    assert "concise" in seen["body"]["systemInstruction"]["parts"][0]["text"]


def test_compress_api():
    client, _ = client_for()
    r = client.post("/siftctx/api/compress", json={"messages": openai_msgs(big_log())})
    data = r.json()
    assert data["tokens_saved"] > 0 and "FATAL" in data["messages"][-1]["content"]
    assert client.post("/siftctx/api/compress", json={"x": 1}).status_code == 400


def test_latency_recorded_for_perf():
    client, _ = client_for()
    client.post("/v1/chat/completions", json={"model": "g", "messages": openai_msgs(big_log())})
    perf = default_store().perf()
    assert perf["requests"] == 1 and perf["p50_ms"] > 0


# ---------------------------------------------------------------- memory & learning


def test_memory_add_dedupe_search_forget():
    a = memory.add("Use pnpm, not npm, in this repo", project="web")
    assert memory.add("use pnpm,  not npm, in this repo", project="web") == a
    memory.add("Global: prefer UTC timestamps", project="")
    memory.add("Unrelated project note", project="api")
    hits = memory.search("pnpm", project="web")
    assert [h["id"] for h in hits] == [a]
    listed = {m["text"] for m in memory.list_memories("web")}
    assert listed == {"Use pnpm, not npm, in this repo", "Global: prefer UTC timestamps"}
    assert memory.forget(a) and not memory.search("pnpm", project="web")


def test_memory_mcp_functions(monkeypatch):
    monkeypatch.setenv("SIFTCTX_PROJECT", "web")
    assert "Saved memory" in memory_save("API keys live in 1Password", kind="fact")
    assert "1Password" in memory_search("keys")
    assert "1Password" in memory_search("")


def test_memory_prompt_is_stable():
    memory.add("first", project="p")
    memory.add("second", project="p")
    before = memory.as_prompt("p")
    memory.add("first", project="p")  # refresh, not a new memory
    assert memory.as_prompt("p") == before


def test_detect_corrections():
    found = learn.detect_corrections(
        "Please fix the test. Never commit directly to main! Why is this slow? "
        "Always run ruff before pushing.\n<system-reminder>don't</system-reminder>"
    )
    assert found == ["Never commit directly to main!", "Always run ruff before pushing."]


def test_apply_corrections_to_file(tmp_path):
    f = tmp_path / "CLAUDE.md"
    f.write_text("# Project\n\nSome intro.\n")
    assert learn.apply_to_file(["Never commit to main."], f) == 1
    assert learn.apply_to_file(["Never commit to main.", "Use pnpm."], f) == 1
    f.write_text(f.read_text() + "\n## Other\n\ntext\n")
    learn.apply_to_file(["Run ruff."], f)
    text = f.read_text()
    section = text.split(learn.SECTION)[1].split("## Other")[0]
    assert "- Never commit to main." in section and "- Use pnpm." in section
    assert "- Run ruff." in section and text.count(learn.SECTION) == 1


def test_learn_cli_apply_and_status(tmp_path, monkeypatch, capsys):
    from siftctx import cli

    monkeypatch.setenv("SIFTCTX_PROJECT", "proj")
    learn.record("Stop adding emojis to commit messages.", project="proj")
    cli.main(["learn"])
    assert "Stop adding emojis" in capsys.readouterr().out
    target = tmp_path / "AGENTS.md"
    cli.main(["learn", "--apply", str(target), "--to-memory"])
    assert "Stop adding emojis" in target.read_text()
    assert memory.search("emojis", project="proj") and not learn.pending("proj")


# ---------------------------------------------------------------- config, store


def test_settings_from_config(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[compression]\nmin_tokens = 123\nprotected_tools = ["Mine"]\n'
        '[upstreams]\nx = "http://h/"\n'
    )
    cfg = config.load(p)
    s = Settings.from_config(cfg)
    assert s.min_tokens == 123 and "Mine" in s.protected_tools and "Read" in s.protected_tools
    assert cfg.upstreams == {"x": "http://h"}


def test_old_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE request_log (ts REAL NOT NULL, agent TEXT, upstream TEXT,"
        " model TEXT, tokens_before INTEGER, tokens_after INTEGER, items INTEGER)"
    )
    conn.commit()
    conn.close()
    store = Store(path)
    cols = {r[1] for r in store.execute("PRAGMA table_info(request_log)")}
    assert {"latency_ms", "project"} <= cols


# ---------------------------------------------------------------- wrappers & installers


@pytest.fixture
def bins(monkeypatch):
    monkeypatch.setattr(wrap.shutil, "which", lambda b: f"/bin/{b}")
    monkeypatch.setenv("SIFTCTX_PROJECT", "shop")


def test_gemini_and_opencode_env(bins):
    _, env = wrap.gemini_command(9000, [])
    assert env["GOOGLE_GEMINI_BASE_URL"] == "http://127.0.0.1:9000/gemini"
    assert env["CODE_ASSIST_ENDPOINT"] == "http://127.0.0.1:9000/gemini-code-assist"
    _, env = wrap.opencode_command(9000, [])
    assert env["ANTHROPIC_BASE_URL"] == env["OPENAI_BASE_URL"] == "http://127.0.0.1:9000/v1"
    assert "siftctx" in json.loads(env["OPENCODE_CONFIG_CONTENT"])["mcp"]


def test_claude_project_header(bins, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Existing: 1")
    _, env = wrap.claude_command(9000, [])
    assert env["ANTHROPIC_CUSTOM_HEADERS"] == "X-Existing: 1\nX-Siftctx-Project: shop"


def test_copilot_byok(bins, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    with pytest.raises(SystemExit):
        wrap.copilot_command(9000, [], {"byok": "anthropic"})  # no --model
    _, env = wrap.copilot_command(9000, ["--model", "claude-x"], {"byok": "anthropic"})
    assert env["COPILOT_PROVIDER_TYPE"] == "anthropic"
    assert env["COPILOT_PROVIDER_BASE_URL"] == "http://127.0.0.1:9000"
    assert env["COPILOT_PROVIDER_API_KEY"] == "sk-ant" and "COPILOT_API_URL" not in env
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        wrap.copilot_command(9000, ["--model", "x"], {"byok": "openai"})


def test_mcp_install_json_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_install.Path, "home", lambda: tmp_path)
    cursor = tmp_path / ".cursor/mcp.json"
    cursor.parent.mkdir()
    cursor.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    mcp_install.install("cursor")
    data = json.loads(cursor.read_text())
    assert set(data["mcpServers"]) == {"other", "siftctx"}
    assert (tmp_path / ".cursor/mcp.json.siftctx-backup").exists()
    mcp_install.install("copilot")
    entry = json.loads((tmp_path / ".copilot/mcp-config.json").read_text())["mcpServers"]["siftctx"]
    assert entry["tools"] == ["*"] and entry["type"] == "local"
    mcp_install.uninstall("cursor")
    assert set(json.loads(cursor.read_text())["mcpServers"]) == {"other"}


def test_mcp_install_refuses_jsonc(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_install.Path, "home", lambda: tmp_path)
    f = tmp_path / ".cursor/mcp.json"
    f.parent.mkdir()
    f.write_text('{ // comment\n "mcpServers": {} }')
    with pytest.raises(SystemExit, match="isn't plain JSON"):
        mcp_install.install("cursor")
    assert "comment" in f.read_text()


def test_service_files():
    assert "<string>proxy</string>" in service.launchd_plist(8787)
    assert "siftctx proxy --port 9001" in service.systemd_unit(9001)


# ---------------------------------------------------------------- doctor, bench, integrations


def test_doctor_offline():
    from siftctx import doctor

    checks = doctor.run_checks(port=1, network=False)
    names = {c.name for c in checks}
    assert {"Python", "Data folder", "Config", "Proxy"} <= names
    assert not [c for c in checks if c.status == doctor.FAIL]


def test_bench_keeps_every_needle():
    results = bench.run()
    assert len(results) == len(bench.SCENARIOS) >= 15
    assert sum(r["source"] == "real" for r in results) >= 4
    assert all(r["needle_kept"] and r["saved_percent"] > 50 for r in results), [
        (r["scenario"], r["missing"], r["saved_percent"]) for r in results
    ]


def test_bench_says_when_token_counts_are_estimates(monkeypatch, capsys):
    # Without tiktoken the numbers are chars/4 and don't match the README table.
    from siftctx import tokens

    results = [
        {
            "scenario": "Build log",
            "source": "synthetic",
            "tokens_before": 100,
            "tokens_after": 10,
            "saved_percent": 90.0,
            "needle_kept": True,
            "ms": 1.0,
        }
    ]
    session = [
        {
            "mode": m,
            "requests": 2,
            "tokens_before": 100,
            "tokens_after": 50,
            "percent_saved": 50.0,
            "tool_percent_saved": 60.0,
        }
        for m in ("standard", "aggressive")
    ]
    monkeypatch.setattr(tokens, "_encoder", lambda: None)
    bench.print_table(results)
    bench.print_session(session)
    out = capsys.readouterr().out
    assert out.count(bench.ESTIMATE_NOTE) == 2

    monkeypatch.setattr(tokens, "_encoder", lambda: object())
    bench.print_table(results)
    bench.print_session(session)
    assert "estimates" not in capsys.readouterr().out


@pytest.mark.parametrize("sc", bench.SCENARIOS, ids=lambda sc: sc.name)
def test_bench_sample_keeps_failures(sc):
    # Failing test names, error lines and the odd one out survive compression,
    # in standard and aggressive mode.
    import random

    from siftctx.pipeline import Settings, compress

    text = sc.make(random.Random(42))
    assert all(n in text for n in sc.needles)
    msgs = [
        {"role": "user", "content": sc.question},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": sc.tool, "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": text},
    ]
    for settings in (Settings(reversible=False), Settings(reversible=False, aggressive=True)):
        res = compress(msgs, settings=settings)
        out = res.messages[-1]["content"]
        assert res.items, "sample was not compressed"
        missing = [n for n in sc.needles if n not in out]
        assert not missing, missing


class _Fake:
    def __init__(self, is_async=False):
        self.calls = []
        outer = self

        class Res:
            if is_async:

                async def create(self, **kw):
                    outer.calls.append(kw)
                    return "ok"
            else:

                def create(self, **kw):
                    outer.calls.append(kw)
                    return "ok"

            def stream(self, **kw):
                outer.calls.append(kw)

        self.messages = Res()
        self.chat = type("C", (), {"completions": Res()})()
        self.responses = Res()


def test_wrap_openai_and_anthropic_clients():
    client = wrap_openai(_Fake())
    client.chat.completions.create(model="m", messages=openai_msgs(big_log()))
    assert client.calls[0]["messages"][-1]["content"].startswith("[siftctx")
    wrap_openai(client)  # wrapping twice is harmless
    client.responses.create(
        model="m",
        input=[
            {"type": "function_call", "name": "shell", "call_id": "a"},
            {"type": "function_call_output", "call_id": "a", "output": big_log()},
        ],
    )
    assert client.calls[1]["input"][-1]["output"].startswith("[siftctx")

    aclient = wrap_anthropic(_Fake(is_async=True))
    asyncio.run(aclient.messages.create(model="m", messages=openai_msgs(big_log())))
    assert aclient.calls[0]["messages"][-1]["content"].startswith("[siftctx")
