"""`siftctx connect` / `disconnect` edit agent settings reversibly."""

import json

import pytest

from siftctx import config, connect


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(connect.service, "install", lambda port=8787: "service installed")
    monkeypatch.setattr(connect.service, "uninstall", lambda: "service removed")
    (tmp_path / "claude").mkdir()
    (tmp_path / "codex").mkdir()
    return tmp_path


def test_claude_connect_and_exact_undo(homes):
    path = homes / "claude" / "settings.json"
    original = {
        "model": "opus",
        "env": {"FOO": "1"},
        "statusLine": {"type": "command", "command": "mine"},
    }
    path.write_text(json.dumps(original))
    connect.connect(["claude"])
    data = json.loads(path.read_text())
    assert data["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8787"
    assert data["bashOutputMaxChars"] == 128000
    assert data["statusLine"]["command"] == "mine"  # yours is kept
    assert connect.connected() == ["claude"]
    connect.disconnect(["claude"])
    assert json.loads(path.read_text()) == original
    assert connect.connected() == []


def test_claude_refuses_existing_gateway(homes):
    path = homes / "claude" / "settings.json"
    path.write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://gw.example"}}))
    with pytest.raises(SystemExit, match="won't replace"):
        connect.connect_claude(8787)
    assert "gw.example" in path.read_text()


def test_codex_connect_keeps_valid_toml_and_undoes(homes):
    path = homes / "codex" / "config.toml"
    original = 'model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "x"\n'
    path.write_text(original)
    connect.connect(["codex"])
    data = config.tomllib.loads(path.read_text())
    assert data["model_provider"] == "siftctx"
    assert data["model"] == "gpt-5"
    assert data["model_providers"]["siftctx"]["base_url"] == "http://127.0.0.1:8787/v1"
    assert data["mcp_servers"]["other"]["command"] == "x"
    assert "connected" in connect.connect_codex(8787)  # second run is a no-op
    connect.disconnect(["codex"])
    assert path.read_text() == original


def test_codex_refuses_existing_provider(homes):
    path = homes / "codex" / "config.toml"
    path.write_text('model_provider = "azure"\n')
    with pytest.raises(SystemExit, match="won't replace"):
        connect.connect_codex(8787)


def test_codex_connect_on_empty_config(homes):
    connect.connect(["codex"])
    data = config.tomllib.loads((homes / "codex" / "config.toml").read_text())
    assert data["model_provider"] == "siftctx"
    connect.disconnect(["codex"])
    assert (homes / "codex" / "config.toml").read_text() == ""


def test_doctor_fails_when_connected_proxy_is_down(homes):
    from siftctx import doctor

    connect.connect(["claude"])
    checks = {c.name: c for c in doctor.run_checks(port=1, network=False)}
    assert checks["Proxy"].status == doctor.FAIL
