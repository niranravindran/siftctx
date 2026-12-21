"""Setup wizard, dashboard management API, live settings, caching, CLI home."""

import json
import time

import httpx
from starlette.testclient import TestClient

from siftctx import config, dashboard_api, learn, memory, setup
from siftctx.cli import main
from siftctx.pipeline import Settings, compress
from siftctx.proxy import build_app
from siftctx.store import default_store


def _client(host="127.0.0.1"):
    def upstream(request):
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    return TestClient(app, base_url=f"http://{host}")


def _auth():
    return {"x-siftctx-token": dashboard_api.dashboard_token()}


def test_dashboard_page_embeds_token():
    page = _client().get("/siftctx").text
    assert dashboard_api.dashboard_token() in page
    assert "__SIFTCTX_TOKEN__" not in page


def test_memory_api_round_trip():
    c = _client()
    r = c.post(
        "/siftctx/api/memories", json={"text": "Use pnpm", "kind": "decision"}, headers=_auth()
    )
    assert r.status_code == 200
    rows = c.get("/siftctx/api/memories").json()["memories"]
    assert rows[0]["text"] == "Use pnpm" and rows[0]["kind"] == "decision"
    assert c.get("/siftctx/api/memories?q=pnpm").json()["memories"]
    assert c.delete(f"/siftctx/api/memories/{rows[0]['id']}", headers=_auth()).json()["deleted"]
    assert c.get("/siftctx/api/memories").json()["memories"] == []


def test_writes_need_token_and_local_origin():
    c = _client()
    assert c.post("/siftctx/api/memories", json={"text": "x"}).status_code == 403
    bad = {**_auth(), "origin": "https://evil.example"}
    assert c.post("/siftctx/api/memories", json={"text": "x"}, headers=bad).status_code == 403
    ok = {**_auth(), "origin": "http://127.0.0.1:8787"}
    assert c.post("/siftctx/api/memories", json={"text": "x"}, headers=ok).status_code == 200


def test_rebinding_host_is_refused():
    c = _client(host="attacker.example")
    assert c.get("/siftctx/api/memories").status_code == 403
    assert c.get("/siftctx/api/dashboard?range=24h").status_code == 403
    assert c.get("/siftctx").status_code == 403  # page holds the token
    assert c.get("/siftctx/health").status_code == 200


def test_corrections_api_keep_and_dismiss():
    learn.record("Don't use mocks in these tests.", project="p", agent="claude")
    learn.record("Always run the linter first.", project="p", agent="claude")
    c = _client()
    items = c.get("/siftctx/api/corrections").json()["corrections"]
    assert len(items) == 2
    keep, drop = items
    c.post(f"/siftctx/api/corrections/{keep['id']}", json={"action": "memory"}, headers=_auth())
    c.post(f"/siftctx/api/corrections/{drop['id']}", json={"action": "dismiss"}, headers=_auth())
    assert c.get("/siftctx/api/corrections").json()["corrections"] == []
    assert [m["text"] for m in memory.list_memories(None)] == [keep["text"]]


def test_settings_api_saves_and_validates():
    c = _client()
    data = c.get("/siftctx/api/settings").json()
    assert {s["key"] for s in data["settings"]} >= {"concise", "min_tokens"}
    r = c.post("/siftctx/api/settings", json={"concise": True, "min_tokens": 900}, headers=_auth())
    assert r.status_code == 200
    cfg = config.load()
    assert cfg.get("steering", "concise") is True
    assert cfg.get("compression", "min_tokens") == 900
    bad = c.post("/siftctx/api/settings", json={"min_tokens": -5}, headers=_auth())
    assert bad.status_code == 400


def test_proxy_reloads_hand_edited_config():
    seen = []

    def upstream(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    c = TestClient(app, base_url="http://127.0.0.1")
    body = {"model": "m", "system": "S", "messages": [{"role": "user", "content": "hi"}]}
    c.post("/v1/messages", json=body)
    assert seen[-1]["system"] == "S"
    time.sleep(0.01)
    config.save({"steering": {"concise": True}})
    c.post("/v1/messages", json=body)
    assert seen[-1]["system"] != "S" and "concise" in json.dumps(seen[-1]["system"]).lower()


def test_compression_is_cached_and_identical():
    text = "\n".join(f"INFO step {i} ok" for i in range(3000)) + "\nERROR disk full\n"
    msgs = [
        {"role": "user", "content": "why did it fail"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]},
    ]
    s, store = Settings(), default_store()
    t0 = time.perf_counter()
    a = compress(msgs, settings=s, store=store)
    first = time.perf_counter() - t0
    t0 = time.perf_counter()
    b = compress(msgs, settings=s, store=store)
    second = time.perf_counter() - t0
    assert a.messages == b.messages
    assert a.tokens_saved == b.tokens_saved > 0
    assert "ERROR disk full" in json.dumps(b.messages)
    assert second < first


def test_config_save_merges_and_backs_up(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[compression]\nmin_tokens = 500\n\n[upstreams]\nlocal = "http://x"\n')
    config.save({"steering": {"concise": True}}, path)
    data = config.tomllib.loads(path.read_text())
    assert data["compression"]["min_tokens"] == 500
    assert data["upstreams"]["local"] == "http://x"
    assert data["steering"]["concise"] is True
    assert (tmp_path / "c.toml.bak").exists()


def test_alias_block_add_and_remove(tmp_path):
    rc = tmp_path / ".zshrc"
    rc.write_text("export A=1\n")
    setup.write_aliases(rc, ["claude", "codex"])
    setup.write_aliases(rc, ["claude"])  # rewriting replaces, never duplicates
    text = rc.read_text()
    assert text.count(setup.BLOCK_START) == 1
    assert 'wrap claude"' in text and 'wrap codex"' not in text
    assert setup.remove_block(text) == "export A=1\n"


def test_cli_home_screen(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "siftctx setup" in out and "siftctx wrap claude" in out


def test_pricing_fresh_vs_cached():
    from siftctx import pricing

    assert pricing.price_for("claude-opus-5-5") == (4.0, 0.2)
    assert pricing.price_for("claude-opus-5") == (5.0, 0.5)  # longest match wins
    assert pricing.price_for("claude-sonnet-5-5[1m]") == (2.0, 0.1)
    assert pricing.price_for("gpt-5.3-codex") is None
    # 1M fresh tokens at $4 + 1M repeated tokens at the $0.20 cache-read price
    assert pricing.dollars_saved("claude-opus-5-5", 1_000_000, 1_000_000) == 4.2
    config.save({"pricing": {"gpt-5": [1.25, 0.125]}})
    assert pricing.price_for("gpt-5.3-codex") == (1.25, 0.125)


def test_repeat_items_counted_as_cached():
    text = "\n".join(f"INFO line {i} fine" for i in range(3000)) + "\nERROR boom\n"
    msgs = [
        {"role": "user", "content": "what broke"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]},
    ]
    first = compress(msgs, store=default_store())
    again = compress(msgs, store=default_store())
    assert first.fresh_saved == first.tokens_saved > 0 and first.repeat_saved == 0
    assert again.repeat_saved == again.tokens_saved and again.fresh_saved == 0


def test_proxy_records_dollars_and_unpriced_models():
    seen = []

    def upstream(request):
        seen.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    c = TestClient(app, base_url="http://127.0.0.1")
    text = "\n".join(f"INFO step {i} ok" for i in range(3000)) + "\nERROR x\n"
    convo = [
        {"role": "user", "content": "why"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]},
    ]
    c.post("/v1/messages", json={"model": "claude-opus-5-5", "messages": convo})
    c.post("/v1/messages", json={"model": "mystery-model", "messages": convo})
    s = default_store().stats()
    assert s["usd_saved"] > 0
    assert [m["model"] for m in s["unpriced_models"]] == ["mystery-model"]


def test_statusline_session_and_today(capsys, monkeypatch):
    monkeypatch.setenv("SIFTCTX_SESSION_START", "0")
    assert main(["statusline"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("siftctx") and "today" in out and "\n" not in out


def test_statusline_shows_claude_usage_and_limits():
    import time

    from siftctx.cli import _claude_usage

    soon = time.time() + 3600
    parts = _claude_usage(
        {
            "context_window": {"total_input_tokens": 45200, "context_window_size": 200000},
            "rate_limits": {
                "five_hour": {"used_percentage": 23.5, "resets_at": soon},
                "seven_day": {"used_percentage": 41.2, "resets_at": soon},
            },
        }
    )
    assert parts[0] == "context 45.2K/200K"
    assert parts[1].startswith("5h 76% left (resets ")
    assert parts[2].startswith("week 59% left (resets ")
    assert _claude_usage({}) == []  # API-key users and shells get no limits


def test_statusline_colours_follow_what_is_left():
    from siftctx.cli import _claude_usage

    def colour(pct):
        data = {"rate_limits": {"five_hour": {"used_percentage": pct}}}
        return _claude_usage(data, color=True)[0][:5]

    assert colour(10) == "\033[32m"  # 90% left: green
    assert colour(70) == "\033[33m"  # 30% left: yellow
    assert colour(95) == "\033[31m"  # 5% left: red
    assert "\033" not in _claude_usage({"rate_limits": {"five_hour": {"used_percentage": 95}}})[0]


def test_wrapper_adds_claude_statusline(monkeypatch, tmp_path):
    from siftctx import wrap

    monkeypatch.setattr(wrap, "_require", lambda *a: "claude")
    monkeypatch.setattr(wrap, "_claude_has_statusline", lambda *_: False)
    cmd, _ = wrap.claude_command(8787, [], {})
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert "statusline" in settings["statusLine"]["command"]
    assert settings["bashOutputMaxChars"] == 128000
    monkeypatch.setattr(wrap, "_claude_has_statusline", lambda *_: True)
    cmd, _ = wrap.claude_command(8787, [], {})
    assert "statusLine" not in json.loads(cmd[cmd.index("--settings") + 1])


def test_dashboard_defaults_to_today_like_the_tray():
    """The dashboard's default range and the tray both start at local midnight."""
    data = _client().get("/siftctx/api/dashboard").json()
    now = time.time()
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    assert data["range"] == "today"
    assert abs(data["since"] - midnight) < 1
    assert _client().get("/siftctx/api/dashboard?range=bogus").json()["range"] == "today"


def test_version_matches_pyproject():
    from pathlib import Path

    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib

    import siftctx

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert siftctx.__version__ == tomllib.loads(pyproject.read_text())["project"]["version"]


def test_status_api_for_editor_status_bars():
    data = _client().get("/siftctx/api/status").json()
    assert {"usd", "usd_today", "tokens_saved"} <= set(data["money"])
    assert set(data["today"]) == {"tokens_saved", "usd_saved"}
    assert data["version"]
    assert _client(host="evil.example").get("/siftctx/api/status").status_code == 403


def test_popover_page_is_local_only_and_has_no_token():
    ok = _client().get("/siftctx/popover")
    assert ok.status_code == 200 and "Tokens saved today" in ok.text
    assert dashboard_api.dashboard_token() not in ok.text
    assert _client(host="evil.example").get("/siftctx/popover").status_code == 403


def test_macos_tray_uses_the_popover(monkeypatch):
    from siftctx import tray, tray_mac

    calls = []
    monkeypatch.setattr(tray.sys, "platform", "darwin")
    monkeypatch.setattr(tray_mac, "available", lambda: True)
    monkeypatch.setattr(tray_mac, "run", lambda port: calls.append(port))
    tray.run(9001)
    assert calls == [9001]


def test_dashboard_can_be_installed_as_an_app():
    c = _client()
    m = c.get("/siftctx/manifest.webmanifest").json()
    assert m["start_url"] == "/siftctx" and m["display"] == "standalone"
    icon = c.get("/siftctx/app-icon.png")
    assert icon.status_code == 200 and icon.content[:4] == b"\x89PNG"
    # The icon URL changes with the icon, so installed apps pick up a new logo.
    import hashlib

    src = m["icons"][0]["src"]
    assert src == "/siftctx/app-icon.png?v=" + hashlib.sha256(icon.content).hexdigest()[:12]
    assert c.get(src).content == icon.content
    assert m["id"] == "/siftctx"
    assert 'rel="manifest"' in c.get("/siftctx").text
    assert _client(host="evil.example").get("/siftctx/manifest.webmanifest").status_code == 403


def test_hidden_elements_stay_hidden():
    # A class with `display: flex` overrides the `hidden` attribute unless a rule
    # says otherwise: the empty limit-alert bar and "Install app" showed for everyone.
    import re
    from importlib import resources

    html = resources.files("siftctx").joinpath("dashboard.html").read_text("utf-8")
    assert re.search(r"\[hidden\]\s*\{\s*display:\s*none\s*!important", html)
