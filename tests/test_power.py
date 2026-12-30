"""Turning Siftctx off, on and removing it; and never leaving an agent waiting."""

from __future__ import annotations

import json
import sys
import threading
import time

import httpx
import pytest
from starlette.testclient import TestClient

from siftctx import cli, config, connect, power, proxy, service, setup, tokens, wrap
from siftctx.store import default_store, home_dir

LOG = "\n".join(f"INFO worker {i} heartbeat ok" for i in range(3000))
BODY = {
    "model": "claude-x",
    "messages": [
        {"role": "user", "content": "check the log"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "x"}}],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t", "content": LOG}],
        },
    ],
}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """Claude Code settings in a temp folder, and a service that only pretends."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    st = {"service": False}
    monkeypatch.setattr(service, "status", lambda: "installed" if st["service"] else "not")
    monkeypatch.setattr(service, "install", lambda port=8787: st.update(service=True) or "started")
    monkeypatch.setattr(service, "uninstall", lambda: st.update(service=False) or "stopped")
    monkeypatch.setattr(wrap, "proxy_healthy", lambda port: st["service"])
    monkeypatch.setattr(power.time, "sleep", lambda s: None)
    path = tmp_path / "claude" / "settings.json"
    path.parent.mkdir()
    path.write_text('{"model": "opus"}')
    return path


def send():
    """What reaches the provider when BODY is sent through the proxy."""
    seen = []

    def upstream(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = proxy.build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    with TestClient(app) as c:
        started = time.monotonic()
        assert c.post("/v1/messages", json=BODY).status_code == 200
        return seen[0], time.monotonic() - started


# ---------------------------------------------------------------- never blocking


@pytest.fixture
def fresh_tokenizer(monkeypatch):
    monkeypatch.setattr(tokens, "_loaded", [], raising=False)
    monkeypatch.delenv("TIKTOKEN_CACHE_DIR", raising=False)
    monkeypatch.delenv("DATA_GYM_CACHE_DIR", raising=False)
    tokens.clear_cache()
    yield monkeypatch
    tokens.clear_cache()


def test_stalled_tokenizer_download_does_not_hold_up_requests(fresh_tokenizer):
    tiktoken = pytest.importorskip("tiktoken")
    release = threading.Event()
    fresh_tokenizer.setattr(tiktoken, "get_encoding", lambda name: release.wait(8))
    fresh_tokenizer.setattr(tokens, "LOAD_WAIT", 0.2, raising=False)
    try:
        sent, took = send()
    finally:
        release.set()
    assert took < 5
    assert sent != BODY  # still compressed, with estimated counts
    assert not tokens.exact()  # and it doesn't switch method later


def test_tokenizer_vocabulary_is_kept_in_the_data_folder(fresh_tokenizer):
    """The temp folder is emptied by macOS updates and restarts."""
    import os

    tiktoken = pytest.importorskip("tiktoken")
    seen = []
    fresh_tokenizer.setattr(
        tiktoken, "get_encoding", lambda name: seen.append(os.environ.get("TIKTOKEN_CACHE_DIR"))
    )
    tokens._encoder()
    assert seen == [str(home_dir() / "tokenizer")]


def test_stuck_compression_sends_the_original_and_records_nothing(monkeypatch):
    release = threading.Event()
    real = proxy.process_request

    def slow(*args, **kwargs):
        release.wait(8)
        return real(*args, **kwargs)

    monkeypatch.setattr(proxy, "process_request", slow)
    monkeypatch.setattr(proxy, "COMPRESS_TIMEOUT", 0.2, raising=False)
    monkeypatch.setattr(tokens, "_encoder", lambda: None)  # no download in this test
    seen = []

    def upstream(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    store = default_store()
    app = proxy.build_app(store=store, transport=httpx.MockTransport(upstream))
    with TestClient(app) as c:
        try:
            started = time.monotonic()
            for _ in range(5):  # only the first one waits
                c.post("/v1/messages", json=BODY)
            assert time.monotonic() - started < 5
            assert seen == [BODY] * 5
        finally:
            release.set()
        # Once the stuck one ends, compression is back, and it claimed no savings.
        for _ in range(100):
            c.post("/v1/messages", json=BODY)
            if seen[-1] != BODY:
                break
            time.sleep(0.02)
        assert seen[-1] != BODY
    assert store.stats()["requests"] == 1


# ---------------------------------------------------------------- off and on


def test_off_passes_requests_through_and_on_compresses_again():
    assert send()[0] != BODY
    power.turn_off()
    assert send()[0] == BODY
    power.turn_on()
    assert send()[0] != BODY


def test_running_proxy_notices_the_switch():
    seen = []

    def upstream(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = proxy.build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    with TestClient(app) as c:
        c.post("/v1/messages", json=BODY)
        cfg = config.config_path()
        cfg.write_text("[compression]\nenabled = false\n")  # as another process does
        status = c.get("/siftctx/api/status", headers={"host": "127.0.0.1"}).json()
        c.post("/v1/messages", json=BODY)
    assert seen[0] != BODY and seen[1] == BODY
    assert status["enabled"] is False


def test_disable_frees_connected_agents_and_enable_reconnects_them(agent):
    before = json.loads(agent.read_text())
    connect.connect(["claude"])
    connected = json.loads(agent.read_text())
    assert connected["env"]["ANTHROPIC_BASE_URL"]

    assert cli.main(["disable"]) == 0
    assert json.loads(agent.read_text()) == before
    assert not power.is_on() and list(power.paused()) == ["claude"]
    assert cli.main(["disable"]) == 0  # twice doesn't forget the agent

    assert cli.main(["enable"]) == 0
    assert json.loads(agent.read_text()) == connected
    assert power.is_on() and not power.paused()


def test_disable_frees_agents_even_if_the_config_is_broken(agent):
    connect.connect(["claude"])
    config.config_path().write_text("not [ toml")
    assert cli.main(["disable"]) == 1  # says it couldn't save the switch
    assert "env" not in json.loads(agent.read_text())


def test_enable_keeps_an_agent_it_could_not_connect(agent):
    connect.connect(["claude"])
    power.turn_off()
    agent.write_text('{"env": {"ANTHROPIC_BASE_URL": "https://gateway.example"}}')
    _, problems = power.turn_on()
    assert problems and list(power.paused()) == ["claude"]
    assert "gateway.example" in agent.read_text()


def test_enable_uses_the_same_port_and_settings_file(agent, monkeypatch, tmp_path):
    connect.connect(["claude"], 9000)
    power.turn_off()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "other"))  # not set in the service
    assert power.turn_on()[1] == []
    assert json.loads(agent.read_text())["env"]["ANTHROPIC_BASE_URL"].endswith(":9000")
    assert not (tmp_path / "other").exists()


def test_enable_does_not_point_agents_at_a_dead_proxy(agent, monkeypatch):
    connect.connect(["claude"])
    power.turn_off()
    monkeypatch.setattr(wrap, "proxy_healthy", lambda port: False)
    assert power.turn_on()[1]
    assert "env" not in json.loads(agent.read_text())
    assert list(power.paused()) == ["claude"]


def test_disconnect_keeps_settings_changed_since_connecting(agent):
    connect.connect(["claude"])
    data = json.loads(agent.read_text())
    data["statusLine"] = {"type": "command", "command": "mine"}
    data["env"]["ANTHROPIC_BASE_URL"] = "https://gateway.example"
    agent.write_text(json.dumps(data))
    power.turn_off()
    after = json.loads(agent.read_text())
    assert after["statusLine"]["command"] == "mine"
    assert after["env"]["ANTHROPIC_BASE_URL"] == "https://gateway.example"
    assert "bashOutputMaxChars" not in after


def test_disconnecting_while_off_is_remembered(agent):
    connect.connect(["claude"])
    power.turn_off()
    connect.disconnect(["claude"])
    power.turn_on()
    assert "env" not in json.loads(agent.read_text())


def test_codex_disconnects_when_its_config_was_deleted(agent):
    connect.connect(["codex"])
    connect.codex_config_path().unlink()
    connect.disconnect(["codex"])
    assert connect.connected() == []


def test_undo_goes_on_after_unreadable_settings(agent, monkeypatch):
    connect.connect(["claude", "codex"])
    agent.write_text("{broken")
    monkeypatch.setattr(setup.mcp_install, "ALL_AGENTS", [])
    monkeypatch.setattr(setup.tray, "uninstall_login_item", lambda: "wasn't")
    monkeypatch.setattr(setup, "_remove_editor_extension", lambda: None)
    monkeypatch.setattr(setup, "shell_rcs", lambda: [])
    monkeypatch.setattr(setup.oscompat, "stop_mcp_servers", lambda: 0)
    setup.undo()
    assert connect.connected() == ["claude"]
    assert service.status() == "not"


def test_connecting_an_agent_turns_siftctx_on(agent):
    power.turn_off()
    connect.connect(["claude"])
    assert power.is_on()


# ---------------------------------------------------------------- wrap


@pytest.fixture
def launched(monkeypatch):
    calls = []
    monkeypatch.setattr(wrap, "_require", lambda binary, hint: binary)
    monkeypatch.setattr(wrap.subprocess, "call", lambda cmd, env: calls.append((cmd, env)) or 0)
    monkeypatch.setenv("SIFTCTX_WRAP_PORT", "8787")  # inside an outer wrap
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:8787")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:4000")  # the user's own gateway
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Mine: 1\nX-Siftctx-Project: p")
    return calls


def test_wrap_runs_the_agent_directly_when_off(launched):
    power.set_flag(False)
    assert wrap.wrap("claude", 8787, ["-p", "hi"]) == 0
    cmd, env = launched[0]
    assert cmd == ["claude", "-p", "hi"]
    assert "ANTHROPIC_BASE_URL" not in env
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:4000"
    assert env["ANTHROPIC_CUSTOM_HEADERS"] == "X-Mine: 1"


def no_proxy(port):
    raise SystemExit("siftctx proxy did not start")


def test_wrap_runs_the_agent_directly_when_the_proxy_cannot_start(launched, monkeypatch):
    monkeypatch.setattr(wrap, "ensure_proxy", no_proxy)
    assert wrap.wrap("claude", 8787, []) == 0
    assert launched[0][0] == ["claude"]


def test_wrap_says_how_to_turn_it_off_when_a_connected_agent_needs_the_proxy(
    agent, launched, monkeypatch
):
    connect.connect(["claude"])
    monkeypatch.setattr(wrap, "ensure_proxy", no_proxy)
    with pytest.raises(SystemExit, match="siftctx disable"):
        wrap.wrap("claude", 8787, [])
    assert not launched


# ---------------------------------------------------------------- uninstall


@pytest.fixture
def removal(agent, monkeypatch):
    runs = []

    class Done:
        returncode, stderr = 0, ""

    monkeypatch.setattr(power.subprocess, "run", lambda cmd, **k: runs.append(cmd) or Done())
    monkeypatch.setattr(power, "remove_command", lambda: (["uv", "tool", "uninstall", "x"], True))
    monkeypatch.setattr(setup, "undo", lambda **k: connect.disconnect() and 0)
    return runs


def test_uninstall_disconnects_agents_before_removing_the_package(agent, removal, capsys):
    connect.connect(["claude"])
    assert cli.main(["uninstall", "--yes"]) == 0
    assert json.loads(agent.read_text()) == {"model": "opus"}
    assert removal == [["uv", "tool", "uninstall", "x"]]
    assert "Restart agents" in capsys.readouterr().out


def test_uninstall_asks_first(agent, removal, monkeypatch):
    connect.connect(["claude"])
    monkeypatch.setattr(sys, "stdin", None)
    assert cli.main(["uninstall"]) == 1
    assert not removal and connect.connected() == ["claude"]


def test_uninstall_removes_nothing_if_an_agent_cannot_be_disconnected(agent, removal, monkeypatch):
    connect.connect(["claude"])
    agent.write_text("{broken")
    monkeypatch.setattr(setup, "undo", lambda **k: pytest.fail("went on"))
    assert cli.main(["uninstall", "--yes"]) == 1
    assert not removal and service.status() == "installed"


@pytest.fixture
def page(monkeypatch):
    from tests.test_ux import _auth, _client

    started = []
    monkeypatch.setattr(power.subprocess, "Popen", lambda cmd, **k: started.append((cmd, k)))
    monkeypatch.setattr(power, "remove_command", lambda: (["uv"], True))
    c = _client()
    return started, lambda body, **k: c.post(
        "/siftctx/api/uninstall", json=body, **{"headers": _auth(), **k}
    )


def test_dashboard_uninstall_disconnects_first_and_runs_on_its_own(agent, page):
    started, post = page
    connect.connect(["claude"])
    r = post({"purge": True})
    assert r.status_code == 200 and r.json()["log"]
    assert json.loads(agent.read_text()) == {"model": "opus"}
    cmd, options = started[0]
    assert cmd[-3:] == ["uninstall", "--yes", "--purge"]
    assert options["start_new_session"]


def test_dashboard_uninstall_is_refused_when_it_would_strand_an_agent(agent, page):
    started, post = page
    connect.connect(["claude"])
    agent.write_text("{broken")
    r = post({"purge": False})
    assert r.status_code == 400 and "Nothing was uninstalled" in r.json()["error"]
    assert not started


def test_dashboard_uninstall_needs_the_page_token_and_a_clear_choice(page):
    started, post = page
    assert post({"purge": False}, headers={}).status_code == 403
    assert post({}).status_code == 400
    assert not started


def test_dashboard_points_to_the_terminal_when_it_cannot_uninstall(page, monkeypatch):
    started, post = page
    monkeypatch.setattr(power, "remove_command", lambda: (["pip"], False))
    r = post({"purge": False})
    assert r.status_code == 400 and "siftctx uninstall" in r.json()["error"]
    assert not started


def test_failed_disconnect_leaves_every_agent_connected(agent, page):
    started, post = page
    connect.connect(["claude", "codex"])
    before = json.loads(agent.read_text())
    connect.codex_config_path().write_bytes(b"\xff\xfe broken")
    assert post({"purge": False}).status_code == 400
    assert connect.connected() == ["claude", "codex"]
    assert json.loads(agent.read_text()) == before


def test_dashboard_says_when_systemd_cannot_start_the_uninstall(page, monkeypatch):
    class Failed:
        def __init__(self, cmd, **k):
            assert any(a.startswith("--property=StandardOutput=append:") for a in cmd)

        def wait(self, timeout):
            return 1

    monkeypatch.setattr(power.subprocess, "Popen", Failed)
    monkeypatch.setattr(
        power,
        "_outside_service",
        lambda cmd, env, log="": ["systemd-run", f"--property=StandardOutput=append:{log}", *cmd],
    )
    r = page[1]({"purge": False})
    assert r.status_code == 400 and "siftctx uninstall" in r.json()["error"]


def test_dashboard_does_not_offer_to_delete_a_folder_the_user_chose(monkeypatch):
    assert power.purge_folder() is None  # tests set SIFTCTX_HOME
    monkeypatch.delenv("SIFTCTX_HOME")
    monkeypatch.setattr(power, "home_dir", lambda: power.Path("/h/.siftctx"))
    assert power.purge_folder() == power.Path("/h/.siftctx")


def test_uninstall_leaves_the_systemd_service_that_started_it(monkeypatch):
    from siftctx import update

    monkeypatch.setattr(power.sys, "platform", "linux")
    monkeypatch.setattr(update, "_running_as_service", lambda: True)
    monkeypatch.setattr(power.shutil, "which", lambda name: "/usr/bin/" + name)
    cmd = power._outside_service(["x"], {"PATH": "/bin"}, "/tmp/log")
    assert "--property=StandardOutput=append:/tmp/log" in cmd
    assert cmd[0] == "/usr/bin/systemd-run" and cmd[-2:] == ["--setenv=PATH=/bin", "x"]
    monkeypatch.setattr(power.shutil, "which", lambda name: None)
    assert power._outside_service(["x"], {}) is None


def test_purge_leaves_a_folder_the_user_chose(agent, removal, tmp_path):
    (tmp_path / "mine.txt").write_text("keep")  # SIFTCTX_HOME is tmp_path in tests
    assert cli.main(["uninstall", "--yes", "--purge"]) == 0
    assert (tmp_path / "mine.txt").exists()


@pytest.mark.parametrize(
    ("prefix", "tail", "ours"),
    [
        ("/h/.local/share/uv/tools/siftctx", ["tool", "uninstall", "siftctx"], True),
        ("/h/.local/pipx/venvs/siftctx", ["uninstall", "siftctx"], True),
        ("/h/project/.venv", ["pip", "uninstall", "siftctx"], False),
    ],
)
def test_remove_command_matches_the_install(monkeypatch, prefix, tail, ours):
    monkeypatch.setattr(power.sys, "prefix", prefix)
    monkeypatch.setattr(power.sys, "platform", "darwin")
    cmd, can_run = power.remove_command()
    assert cmd[-len(tail) :] == tail and can_run is ours


def test_agent_settings_are_utf8_whatever_the_system_encoding(agent):
    """Windows' default encoding turned "é" into "Ã©" when settings.json was rewritten."""
    connect.codex_config_path().parent.mkdir(exist_ok=True)
    connect.codex_config_path().write_text('name = "Zoë ”"\n', encoding="utf-8")
    agent.write_text('{"env": {"NAME": "Zoë ”"}}', encoding="utf-8")
    connect.connect(["claude", "codex"])
    connect.disconnect(["claude", "codex"])
    assert json.loads(agent.read_text(encoding="utf-8")) == {"env": {"NAME": "Zoë ”"}}
    assert 'name = "Zoë ”"' in connect.codex_config_path().read_text(encoding="utf-8")
