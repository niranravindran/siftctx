"""Setup wizard, dashboard management API, live settings, caching, CLI home."""

import json
import time

import httpx
from starlette.testclient import TestClient

from slimctx import config, dashboard_api, learn, memory, setup
from slimctx.cli import main
from slimctx.pipeline import Settings, compress
from slimctx.proxy import build_app
from slimctx.store import default_store


def _client(host="127.0.0.1"):
    def upstream(request):
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    return TestClient(app, base_url=f"http://{host}")


def _auth():
    return {"x-slimctx-token": dashboard_api.dashboard_token()}


def test_dashboard_page_embeds_token():
    page = _client().get("/slimctx").text
    assert dashboard_api.dashboard_token() in page
    assert "__SLIMCTX_TOKEN__" not in page


def test_memory_api_round_trip():
    c = _client()
    r = c.post(
        "/slimctx/api/memories", json={"text": "Use pnpm", "kind": "decision"}, headers=_auth()
    )
    assert r.status_code == 200
    rows = c.get("/slimctx/api/memories").json()["memories"]
    assert rows[0]["text"] == "Use pnpm" and rows[0]["kind"] == "decision"
    assert c.get("/slimctx/api/memories?q=pnpm").json()["memories"]
    assert c.delete(f"/slimctx/api/memories/{rows[0]['id']}", headers=_auth()).json()["deleted"]
    assert c.get("/slimctx/api/memories").json()["memories"] == []


def test_writes_need_token_and_local_origin():
    c = _client()
    assert c.post("/slimctx/api/memories", json={"text": "x"}).status_code == 403
    bad = {**_auth(), "origin": "https://evil.example"}
    assert c.post("/slimctx/api/memories", json={"text": "x"}, headers=bad).status_code == 403
    ok = {**_auth(), "origin": "http://127.0.0.1:8787"}
    assert c.post("/slimctx/api/memories", json={"text": "x"}, headers=ok).status_code == 200


def test_rebinding_host_is_refused():
    c = _client(host="attacker.example")
    assert c.get("/slimctx/api/memories").status_code == 403
    assert c.get("/slimctx/api/dashboard?range=24h").status_code == 403
    assert c.get("/slimctx").status_code == 403  # page holds the token
    assert c.get("/slimctx/health").status_code == 200


def test_corrections_api_keep_and_dismiss():
    learn.record("Don't use mocks in these tests.", project="p", agent="claude")
    learn.record("Always run the linter first.", project="p", agent="claude")
    c = _client()
    items = c.get("/slimctx/api/corrections").json()["corrections"]
    assert len(items) == 2
    keep, drop = items
    c.post(f"/slimctx/api/corrections/{keep['id']}", json={"action": "memory"}, headers=_auth())
    c.post(f"/slimctx/api/corrections/{drop['id']}", json={"action": "dismiss"}, headers=_auth())
    assert c.get("/slimctx/api/corrections").json()["corrections"] == []
    assert [m["text"] for m in memory.list_memories(None)] == [keep["text"]]


def test_settings_api_saves_and_validates():
    c = _client()
    data = c.get("/slimctx/api/settings").json()
    assert {s["key"] for s in data["settings"]} >= {"concise", "min_tokens"}
    r = c.post("/slimctx/api/settings", json={"concise": True, "min_tokens": 900}, headers=_auth())
    assert r.status_code == 200
    cfg = config.load()
    assert cfg.get("steering", "concise") is True
    assert cfg.get("compression", "min_tokens") == 900
    bad = c.post("/slimctx/api/settings", json={"min_tokens": -5}, headers=_auth())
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
    import tomllib

    data = tomllib.loads(path.read_text())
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
    assert "wrap claude'" in text and "wrap codex'" not in text
    assert setup.remove_block(text) == "export A=1\n"


def test_cli_home_screen(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "slimctx setup" in out and "slimctx wrap claude" in out
