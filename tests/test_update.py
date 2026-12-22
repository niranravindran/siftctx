"""`siftctx update` and automatic updates."""

from __future__ import annotations

import httpx
import pytest

from siftctx import config, update


def test_version_order():
    assert update.is_newer("0.3.1", "0.3.0")
    assert update.is_newer("0.10.0", "0.9.9")
    assert update.is_newer("0.3.0", "0.3.0rc1")
    assert not update.is_newer("0.3.0", "0.3.0")
    assert not update.is_newer("0.2.9", "0.3.0")
    assert update.is_newer("0.3.0", "0.0.0+unknown")


def test_install_method_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(update.oscompat, "which", lambda n: f"/bin/{n}")
    uv = tmp_path / "share/uv/tools/siftctx"
    uv.mkdir(parents=True)
    (uv / "uv-receipt.toml").write_text('requirements = [{ name = "siftctx" }]')
    assert update.make_plan(str(uv), "x").command == ["/bin/uv", "tool", "upgrade", "siftctx"]
    (uv / "uv-receipt.toml").write_text('requirements = [{ name = "siftctx", directory = "/src" }]')
    assert update.make_plan(str(uv), "x").method == "local"  # a dev checkout: never auto-updated
    pipx = tmp_path / ".local/pipx/venvs/siftctx"
    pipx.mkdir(parents=True)
    assert update.make_plan(str(pipx), "x").command == ["/bin/pipx", "upgrade", "siftctx"]
    monkeypatch.setattr(update, "_has_pip", lambda exe: True)
    plan = update.make_plan(str(tmp_path / "venv"), "/venv/bin/python")
    assert plan.command == ["/venv/bin/python", "-m", "pip", "install", "--upgrade", "siftctx"]


def _pypi(version):
    def handler(request):
        assert request.url.host == "pypi.org" and not request.url.query
        return httpx.Response(200, json={"info": {"version": version}})

    return httpx.MockTransport(handler)


@pytest.fixture
def pypi(monkeypatch):
    def use(version):
        real = httpx.get
        transport = _pypi(version)
        monkeypatch.setattr(
            update.httpx, "get", lambda url, **kw: httpx.Client(transport=transport).get(url)
        )
        return real

    return use


@pytest.fixture(autouse=True)
def no_pip_probe(monkeypatch):
    monkeypatch.setattr(update, "_has_pip", lambda exe: False)


def test_editable_install_is_local(monkeypatch):
    monkeypatch.setattr(update, "_local_source", lambda: True)
    assert update.make_plan().method == "local"


def test_local_source_reads_direct_url(monkeypatch):
    from importlib import metadata

    class Dist:
        def __init__(self, text):
            self.text = text

        def read_text(self, name):
            return self.text

    for text, local in (
        ('{"url": "file:///src/siftctx", "dir_info": {"editable": true}}', True),
        ('{"url": "file:///tmp/siftctx-0.3.0-py3-none-any.whl", "archive_info": {}}', True),
        (None, False),  # installed from PyPI
    ):
        monkeypatch.setattr(metadata, "distribution", lambda name, t=text: Dist(t))
        assert update._local_source() is local


def test_check(pypi, monkeypatch):
    monkeypatch.setattr(update, "__version__", "0.3.0")
    pypi("0.4.0")
    info = update.check()
    assert info["update_available"] and info["latest"] == "0.4.0" and info["error"] is None


def test_check_offline(monkeypatch):
    def fail(*a, **k):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(update.httpx, "get", fail)
    info = update.check()
    assert info["error"] and not info["update_available"]


@pytest.fixture
def auto(monkeypatch, pypi):
    monkeypatch.setattr(update, "__version__", "0.3.0")
    monkeypatch.setattr(update, "make_plan", lambda: update.Plan("uv-tool", ["uv", "up"]))
    monkeypatch.setattr(update, "installed_version", lambda: "0.4.0")
    ran, restarted = [], []
    monkeypatch.setattr(
        update.subprocess,
        "run",
        lambda cmd, **kw: ran.append(cmd) or update.subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    monkeypatch.setattr(update, "_restart_posix", lambda: restarted.append(1) or ["proxy"])
    monkeypatch.setattr(update, "_running_as_service", lambda: True)
    monkeypatch.setattr(update.sys, "platform", "darwin")
    pypi("0.4.0")
    return ran, restarted


def test_auto_update_on_by_default_and_restarts(auto):
    ran, restarted = auto
    assert update.auto_enabled()
    quiet = lambda: (0, 0.0)  # noqa: E731
    assert update.auto_update_once(quiet, now=1e9) == "updated to 0.4.0"
    assert ran == [["uv", "up"]] and restarted == [1]
    # Once a day at most.
    assert update.auto_update_once(quiet, now=1e9 + 3600) == "checked recently"


def test_auto_update_can_be_turned_off(auto, monkeypatch):
    config.current()  # cached before the hand edit: must not be used
    config.save({"updates": {"auto": False}})
    assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "off"
    config.save({"updates": {"auto": True}})
    monkeypatch.setenv("SIFTCTX_AUTO_UPDATE", "0")
    assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "off"
    monkeypatch.delenv("SIFTCTX_AUTO_UPDATE")
    monkeypatch.setenv("SIFTCTX_OFFLINE", "1")
    assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "off"
    assert auto[0] == []


def test_only_the_background_service_updates_and_others_stay_offline(auto, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("contacted PyPI")

    monkeypatch.setattr(update.httpx, "get", no_network)
    monkeypatch.setattr(update, "_running_as_service", lambda: False)
    assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "not the background service"
    monkeypatch.setattr(update, "_running_as_service", lambda: True)
    for method in ("pip", "uv-pip", "local", "docker"):  # not ours to change
        monkeypatch.setattr(update, "make_plan", lambda m=method: update.Plan(m, ["x"]))
        assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "can't update this install"
    assert auto[0] == []


def test_one_update_at_a_time(auto):
    with update._lock() as got:
        assert got
        assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "another update is running"
    assert auto[0] == []


def test_no_restart_when_the_version_did_not_change(auto, monkeypatch):
    monkeypatch.setattr(update, "installed_version", lambda: "0.3.0")  # pinned
    assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "no change"
    assert auto[1] == []


def test_restart_order_puts_the_proxy_last(monkeypatch, tmp_path):
    from siftctx import service, tray

    monkeypatch.setattr(update.sys, "platform", "darwin")
    monkeypatch.setattr(update.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(tray, "_plist_path", lambda: tmp_path)
    monkeypatch.setattr(service, "_launchd_path", lambda: tmp_path)
    calls = []
    monkeypatch.setattr(update.subprocess, "run", lambda cmd, **kw: calls.append(("run", cmd)))
    monkeypatch.setattr(update.subprocess, "Popen", lambda cmd, **kw: calls.append(("bg", cmd)))
    assert update._restart_posix() == ["tray", "proxy"]
    assert calls[0][0] == "run" and calls[0][1][-1].endswith(tray.LABEL)
    assert calls[1][0] == "bg" and calls[1][1][-1].endswith(service.LABEL)


def test_windows_script_waits_and_escapes():
    plan = update.Plan("uv-tool", ["C:/Users/a%b/uv.exe", "tool", "upgrade", "siftctx"])
    text = update._windows_script(plan, [["siftctx", "service", "install"]], 4242)
    assert "chcp 65001" in text and "PID eq 4242" in text and "goto wait" in text
    assert "timeout /t" not in text  # doesn't work with no console input
    assert "a%%b" in text and text.index("upgrade") < text.index("service install")


def test_auto_update_waits_until_no_request_is_in_flight(auto):
    ran, _ = auto
    # In flight, just finished, quiet; then a request starts during the install.
    busy = iter([(2, 0.0), (1, 0.0), (0, 1e18), (0, 0.0), (1, 0.0), (0, 0.0)])
    slept = []
    assert update.auto_update_once(lambda: next(busy), now=1e9, sleep=slept.append).startswith(
        "updated"
    )
    assert len(slept) == 4 and ran


def test_auto_update_gives_up_when_always_busy(auto, monkeypatch):
    monkeypatch.setattr(update, "GIVE_UP_AFTER", 30)
    assert update.auto_update_once(lambda: (1, 0.0), now=1e9, sleep=lambda s: None) == (
        "busy; will try again"
    )
    assert auto[0] == []


def test_auto_update_skips_local_installs(auto, monkeypatch):
    monkeypatch.setattr(update, "make_plan", lambda: update.Plan("local", note="x"))
    assert update.auto_update_once(lambda: (0, 0.0), now=1e9) == "can't update this install"


def _proxy_with(handler):
    from starlette.testclient import TestClient

    from siftctx import proxy

    app = proxy.build_app(transport=httpx.MockTransport(handler))
    return proxy, TestClient(app, raise_server_exceptions=False)


def test_proxy_counts_requests_in_flight():
    seen = []

    def handler(request):
        seen.append(proxy.activity()[0])
        return httpx.Response(200, json={"ok": True})

    proxy, client = _proxy_with(handler)
    proxy.ACTIVITY["active"] = 0
    client.post(
        "/v1/messages", json={"model": "c", "messages": [{"role": "user", "content": "hi"}]}
    )
    assert seen == [1] and proxy.activity()[0] == 0


def test_counter_and_upstream_released_when_stream_breaks():
    """A provider dropping the connection mid-stream must not block updates forever
    or leave the upstream connection open."""
    closed = []

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"data: one\n\n"
            raise httpx.ReadError("connection dropped")

        async def aclose(self):
            closed.append(True)

    proxy, client = _proxy_with(lambda request: httpx.Response(200, stream=Broken()))
    proxy.ACTIVITY["active"] = 0
    try:
        client.post("/v1/messages", json={"model": "c", "messages": []})
    except Exception:
        pass
    assert proxy.activity()[0] == 0 and closed


def test_version_api_is_offline_unless_asked(monkeypatch):
    from tests.test_ux import _client

    def no_network(*a, **k):
        raise AssertionError("contacted PyPI without being asked")

    monkeypatch.setattr(update.httpx, "get", no_network)
    assert "installed" in _client().get("/siftctx/api/version").json()


def test_update_check_command(pypi, monkeypatch, capsys):
    from siftctx.cli import main

    monkeypatch.setattr(update, "__version__", "0.3.0")
    pypi("0.3.0")
    assert main(["update", "--check"]) == 0
    assert "latest version" in capsys.readouterr().out


def test_update_now_runs_even_when_auto_is_off_or_checked_recently(auto):
    ran, restarted = auto
    config.save({"updates": {"auto": False}})
    import time

    recent = lambda: (0, time.time() - 30)  # noqa: E731  (quiet 30 s: enough for Update now only)
    assert update.auto_update_once(recent, now=1e9) == "off"
    assert update.auto_update_once(recent, now=1e9, force=True) == "updated to 0.4.0"
    assert ran == [["uv", "up"]] and restarted == [1]
    assert update.auto_update_once(recent, now=1e9 + 60, force=True) != "checked recently"


def test_update_now_gives_up_after_five_minutes_of_busy_agents(auto):
    waits = []
    busy = lambda: (1, 0.0)  # noqa: E731
    got = update.auto_update_once(busy, now=1e9, sleep=waits.append, force=True)
    assert got.startswith("agents stayed busy") and sum(waits) <= 300
    assert auto[0] == []


def test_update_now_reports_progress_and_failures(auto, monkeypatch):
    import time

    update.NOW.update(state="idle", result="")
    update.update_now(lambda: (0, 0.0))
    for _ in range(100):
        if update.NOW["state"] == "done":
            break
        time.sleep(0.02)
    assert update.NOW == {"state": "done", "result": "updated to 0.4.0"}

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(update, "auto_update_once", boom)
    update.update_now(lambda: (0, 0.0))
    for _ in range(100):
        if update.NOW["state"] == "done":
            break
        time.sleep(0.02)
    assert update.NOW["result"] == "failed: disk full"


def test_update_now_respects_offline(monkeypatch):
    monkeypatch.setenv("SIFTCTX_OFFLINE", "1")
    assert "OFFLINE" in update.can_update_now()


def test_version_api_reports_update_state():
    from tests.test_ux import _client

    v = _client().get("/siftctx/api/version").json()
    assert set(v) == {"installed", "now"} and set(v["now"]) == {"state", "result"}


def test_update_now_api_needs_the_token_and_the_service(monkeypatch):
    from tests.test_ux import _auth, _client

    c = _client()
    assert c.post("/siftctx/api/update").status_code == 403
    monkeypatch.setattr(update, "_running_as_service", lambda: False)
    r = c.post("/siftctx/api/update", headers=_auth())
    assert r.status_code == 400 and "siftctx update" in r.json()["error"]
    started = []
    monkeypatch.setattr(update, "can_update_now", lambda: "")
    monkeypatch.setattr(update, "update_now", lambda activity: started.append(activity))
    assert c.post("/siftctx/api/update", headers=_auth()).json() == {"ok": True}
    assert len(started) == 1


def test_service_updates_the_extension_unless_updates_are_off(auto, monkeypatch):
    from siftctx import editors

    calls = []
    monkeypatch.setattr(editors, "update_installed", lambda: calls.append(1) or [(True, "ok")])
    update.auto_update_extensions()
    assert calls == [1]
    config.save({"updates": {"auto": False}})
    update.auto_update_extensions()
    config.save({"updates": {"auto": True}})
    monkeypatch.setattr(update, "_running_as_service", lambda: False)
    update.auto_update_extensions()
    assert calls == [1]


def test_manual_update_also_updates_the_extension(auto, monkeypatch):
    monkeypatch.setattr(update, "_siftctx_base", lambda: ["siftctx"])
    assert update.run(yes=True) == 0
    assert auto[0] == [["uv", "up"], ["siftctx", "update", "--extensions"]]


@pytest.mark.parametrize(
    "running,force,launches",
    [("mcp", False, False), ("mcp", True, True), ("wrap", True, False), ("", False, True)],
)
def test_windows_update_waits_for_agents_using_siftctx(auto, monkeypatch, running, force, launches):
    from siftctx import oscompat

    class Exited(Exception):
        pass

    def leave(code):
        raise Exited

    launched = []
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(oscompat, "siftctx_processes", lambda *c: [7] if running in c else [])
    monkeypatch.setattr(update, "launch_windows_update", lambda *a, **k: launched.append(1))
    monkeypatch.setattr(update.os, "_exit", leave)
    quiet = lambda: (0, 0.0)  # noqa: E731
    if launches:
        with pytest.raises(Exited):
            update.auto_update_once(quiet, now=1e9, force=force)
    else:
        update.auto_update_once(quiet, now=1e9, force=force)
        # Not "checked recently" for a day: it looks again on the next pass.
        assert update.auto_update_once(quiet, now=1e9 + 1800) != "checked recently"
    assert bool(launched) == launches


def test_windows_manual_update_asks_to_close_wrapped_sessions(auto, monkeypatch, capsys):
    from siftctx import oscompat

    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(oscompat, "siftctx_processes", lambda *c: [7] if "claude" in c else [])
    monkeypatch.setattr(update, "launch_windows_update", lambda *a: pytest.fail("launched"))
    assert update.run(yes=True) == 1


def test_windows_waiting_update_does_not_ask_pypi_again(auto, monkeypatch):
    from siftctx import oscompat

    checks, real = [], update.check
    monkeypatch.setattr(update, "check", lambda: checks.append(1) or real())
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(oscompat, "siftctx_processes", lambda *c: [7] if "mcp" in c else [])
    monkeypatch.setattr(update, "launch_windows_update", lambda *a, **k: pytest.fail("launched"))
    quiet = lambda: (0, 0.0)  # noqa: E731
    for i in range(48):  # a day of half-hourly passes with an agent open
        assert "agents are open" in update.auto_update_once(quiet, now=1e9 + i * 1790)
    assert checks == [1]


def test_windows_update_does_not_start_when_programs_cannot_be_listed(auto, monkeypatch):
    from siftctx import oscompat

    def blocked(*c):
        raise OSError("couldn't list running programs")

    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(oscompat, "siftctx_processes", blocked)
    monkeypatch.setattr(update, "launch_windows_update", lambda *a, **k: pytest.fail("launched"))
    for force in (False, True):
        got = update.auto_update_once(lambda: (0, 0.0), now=1e9, force=force)
        assert "couldn't list" in got


def test_batch_shims_are_called_so_the_script_continues():
    assert update._bat([r"C:\a%b\pipx.cmd", "upgrade"]) == r"call C:\a%%%%b\pipx.cmd upgrade"
    assert update._bat([r"C:\a%b\uv.exe", "x"]) == r"C:\a%%b\uv.exe x"
