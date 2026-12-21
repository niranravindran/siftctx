"""Settings page: every setting type, validation, and the Connections switches."""

from __future__ import annotations

import pytest

from siftctx import config, connections, dashboard_api
from tests.test_ux import _auth, _client


def _post(c, body):
    return c.post("/siftctx/api/settings", headers=_auth(), json=body)


def test_all_types_round_trip():
    c = _client()
    d = _post(
        c,
        {
            "min_saving": 0.35,
            "protected_tools": "MyTool\n\nOther \nMyTool",
            "embeddings": True,
            "image_max_edge": 1024,
        },
    ).json()
    by_key = {s["key"]: s for s in d["settings"]}
    assert by_key["min_saving"]["value"] == 0.35 and by_key["min_saving"]["type"] == "float"
    assert by_key["protected_tools"]["value"] == ["MyTool", "Other"]
    assert by_key["embeddings"]["value"] is True and by_key["embeddings"]["advanced"]
    cfg = config.load()
    assert cfg.get("compression", "protected_tools") == ["MyTool", "Other"]
    assert cfg.get("retrieval", "embeddings") is True
    assert not by_key["concise"]["advanced"]


@pytest.mark.parametrize(
    "body",
    [
        {"min_saving": 2},
        {"image_max_edge": 10},
        {"min_tokens": -1},
        {"concise": "yes"},
        {"min_tokens": "lots"},
        {"protected_tools": 5},
    ],
)
def test_bad_values_are_refused(body):
    r = _post(_client(), body)
    assert r.status_code == 400 and r.json()["error"]


def test_settings_body_must_be_an_object():
    r = _client().post(
        "/siftctx/api/settings",
        headers={**_auth(), "content-type": "application/json"},
        content="[]",
    )
    assert r.status_code == 400


@pytest.fixture
def fake(monkeypatch):
    from siftctx import connect, service, tray

    st = {"connected": [], "service": False, "tray": False, "line": False}
    monkeypatch.setattr(connect, "connected", lambda: list(st["connected"]))

    def do_connect(agents, port=8787, install_service=True):
        st["connected"] += agents
        st["service"] = True
        return [f"connected {agents[0]} on {port}"]

    def do_disconnect(agents=None, remove_service=True):
        assert remove_service is False  # the dashboard never stops its own proxy this way
        for a in agents:
            st["connected"].remove(a)
        return ["disconnected"]

    monkeypatch.setattr(connect, "connect", do_connect)
    monkeypatch.setattr(connect, "disconnect", do_disconnect)
    monkeypatch.setattr(service, "status", lambda: "installed" if st["service"] else "x")
    monkeypatch.setattr(service, "install", lambda port: st.update(service=True) or "on")
    monkeypatch.setattr(service, "uninstall", lambda: st.update(service=False) or "off")
    monkeypatch.setattr(connections, "_tray_state", lambda: "on" if st["tray"] else "off")
    monkeypatch.setattr(tray, "install_login_item", lambda port: st.update(tray=True) or "tray")

    def no_tray():
        raise SystemExit("The tray icon needs pystray")

    monkeypatch.setattr(tray, "uninstall_login_item", no_tray)
    monkeypatch.setattr(connections, "_statusline_state", lambda: "off")
    return st


def _change(c, key, on):
    return c.post("/siftctx/api/integrations", headers=_auth(), json={"key": key, "on": on})


def test_connections(fake):
    c = _client()
    items = {i["key"]: i for i in c.get("/siftctx/api/integrations").json()["items"]}
    assert items["connect_claude"]["state"] == "off"
    assert items["connect_claude"]["command"] == "siftctx connect claude"

    r = _change(c, "connect_claude", True).json()
    assert "connected claude" in r["message"]
    items = {i["key"]: i for i in r["items"]}
    assert items["connect_claude"]["state"] == "on" and items["service"]["state"] == "on"
    assert items["connect_claude"]["command"] == "siftctx disconnect claude"
    assert "disconnect them first" in items["service"]["note"]
    # Locked on: no "uninstall" command next to a note saying it can't be turned off.
    assert items["service"]["command"] == ""

    r = _change(c, "service", False)  # would break the connected agent
    assert r.status_code == 400 and "Disconnect" in r.json()["error"]
    assert fake["service"]

    _change(c, "connect_claude", False)
    assert _change(c, "service", False).status_code == 200 and not fake["service"]


def test_connection_errors_are_shown_not_crashes(fake):
    c = _client()
    r = _change(c, "tray", False)
    assert r.status_code == 400 and "tray" in r.json()["error"]
    assert _change(c, "nope", True).status_code == 400
    assert (
        c.post("/siftctx/api/integrations", headers=_auth(), json={"key": "tray"}).status_code
        == 400
    )


def test_connections_need_the_token(fake):
    r = _client().post("/siftctx/api/integrations", json={"key": "connect_claude", "on": True})
    assert r.status_code == 403 and fake["connected"] == []


def test_every_item_has_a_matching_cli_command():
    from siftctx.cli import build_parser

    parser = build_parser()
    for item in connections.ITEMS:
        for cmd in (item.command_on, item.command_off):
            parser.parse_args(cmd.split()[1:])  # raises SystemExit if not a real command


def test_settings_types_are_known():
    assert {k.__name__ for *_, k, _ in dashboard_api.EDITABLE} <= {"bool", "int", "float", "list"}


def test_control_characters_never_break_config():
    c = _client()
    assert _post(c, {"protected_tools": ["a\nb"]}).status_code in (200, 400)
    assert _post(c, {"protected_tools": ["x\u0001y"]}).status_code == 400
    config.save({"compression": {"note": 'line1\nline2\u0001"q"\\'}})
    assert config.load().get("compression", "note") == 'line1\nline2\u0001"q"\\'


@pytest.mark.parametrize("raw", ["true", "3000.7", "1e400", '"5"', "null", "NaN"])
def test_numbers_are_strict(raw):
    r = _client().post(
        "/siftctx/api/settings",
        content='{"image_max_edge": ' + raw + "}",
        headers={**_auth(), "content-type": "application/json"},
    )
    assert r.status_code == 400


def test_connecting_never_reinstalls_a_running_service(fake, monkeypatch):
    from siftctx import service

    fake["service"] = True
    monkeypatch.setattr(connections, "_is_service", lambda: True)
    monkeypatch.setattr(service, "install", lambda port: pytest.fail("restarted the service"))
    seen = {}

    def do_connect(agents, port=8787, install_service=True):
        seen.update(port=port, install_service=install_service)
        fake["connected"] += agents
        return ["ok"]

    from siftctx import connect

    monkeypatch.setattr(connect, "connect", do_connect)
    assert _change(_client(), "connect_codex", True).status_code == 200
    assert seen == {"port": 80, "install_service": False}  # the port this server listens on


def test_service_cant_stop_itself(fake, monkeypatch):
    fake["service"] = True
    monkeypatch.setattr(connections, "_is_service", lambda: True)
    r = _change(_client(), "service", False)
    assert r.status_code == 400 and "terminal" in r.json()["error"] and fake["service"]


def test_other_proxy_cant_connect_agents_when_service_runs(fake, monkeypatch):
    fake["service"] = True
    monkeypatch.setattr(connections, "_is_service", lambda: False)
    r = _change(_client(), "connect_claude", True)
    assert r.status_code == 400 and fake["connected"] == []


def test_broken_agent_settings_file_is_an_error_not_a_crash(fake, monkeypatch):
    from siftctx import connect

    def broken(*a, **k):
        raise ValueError("Expecting property name: line 3")

    monkeypatch.setattr(connect, "install_statusline", broken)
    r = _change(_client(), "statusline", True)
    assert r.status_code == 400 and "valid JSON" in r.json()["error"]


def test_writes_need_a_local_connection(monkeypatch):
    from starlette.requests import Request

    def req(client):
        return Request(
            {"type": "http", "headers": [(b"host", b"127.0.0.1:8787")], "client": (client, 5555)}
        )

    assert dashboard_api.page_ok(req("127.0.0.1")) and dashboard_api.page_ok(req("::1"))
    assert not dashboard_api.page_ok(req("192.168.1.20"))  # Host header faked from the LAN
    monkeypatch.setenv("SIFTCTX_DASHBOARD_ANY_CLIENT", "1")
    assert dashboard_api.page_ok(req("172.17.0.1"))


def test_saved_protected_tool_reaches_the_proxy():
    import httpx
    from starlette.testclient import TestClient

    from siftctx.proxy import build_app
    from siftctx.store import default_store

    sent = []

    def upstream(request):
        sent.append(request.content.decode())
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    c = TestClient(
        build_app(store=default_store(), transport=httpx.MockTransport(upstream)),
        base_url="http://127.0.0.1",
    )
    big = "\n".join(f"line {i}: some repeated log output here" for i in range(800))
    body = {
        "model": "claude-x",
        "messages": [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "MyTool", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": big}],
            },
            {"role": "user", "content": "next"},
        ],
    }
    c.post("/v1/messages", json=body)
    assert (
        c.post(
            "/siftctx/api/settings",
            headers=_auth(),
            json={"protected_tools": ["MyTool"], "protect_recent": 0},
        ).status_code
        == 200
    )
    c.post("/v1/messages", json=body)
    assert "line 400:" not in sent[0]  # compressed before the setting
    assert "line 799" in sent[-1] and "line 400:" in sent[-1]  # sent in full now
