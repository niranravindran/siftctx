"""Windows: background service, tray at login, PowerShell shortcuts, status line."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from siftctx import connect, oscompat, service, setup, tray, wrap


@pytest.fixture
def fake_windows(monkeypatch, tmp_path):
    reg: dict[str, str] = {}
    started: list[list[str]] = []
    stopped: list[str] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(oscompat, "pythonw", lambda: r"C:\Py Tools\pythonw.exe")
    monkeypatch.setattr(oscompat, "_reg_set", lambda n, v: reg.__setitem__(n, v))
    monkeypatch.setattr(oscompat, "_reg_get", lambda n: reg.get(n))
    monkeypatch.setattr(oscompat, "_reg_delete", lambda n: reg.pop(n, None) is not None)
    monkeypatch.setattr(oscompat, "start_background", lambda args: started.append(args) or 1)
    monkeypatch.setattr(
        oscompat, "stop_background", lambda name: stopped.append(name) or name == "proxy"
    )
    monkeypatch.setattr(wrap, "proxy_healthy", lambda port: False)
    monkeypatch.setitem(sys.modules, "pystray", object())
    return reg, started, stopped


def test_service_on_windows(fake_windows):
    reg, started, stopped = fake_windows
    assert "Starts at login" in service.install(8790)
    line = reg[service.WINDOWS_NAME]
    assert line == r'"C:\Py Tools\pythonw.exe" -m siftctx proxy --port 8790 --background'
    assert started == [["proxy", "--port", "8790"]]
    assert service.status().startswith("installed")
    assert service.uninstall() == "Stopped and removed."
    assert service.status() == "not installed"


def test_service_adopts_a_proxy_started_by_wrap(fake_windows, monkeypatch):
    """Otherwise the last `siftctx wrap` to exit would stop the always-on proxy."""
    _, started, _ = fake_windows
    monkeypatch.setattr(wrap, "proxy_healthy", lambda port: True)
    monkeypatch.setattr(oscompat, "process_start_time", lambda pid: "t0")
    wrap._pidfile(8787).write_text("4242\nt0\n8787")
    service.install(8787)
    assert started == [] and not wrap._pidfile(8787).exists()
    assert oscompat.read_pid(oscompat.pidfile("proxy")) == (4242, "t0", "8787")


def test_service_wont_adopt_a_reused_pid(fake_windows, monkeypatch):
    monkeypatch.setattr(wrap, "proxy_healthy", lambda port: True)
    monkeypatch.setattr(oscompat, "process_start_time", lambda pid: "now someone else")
    wrap._pidfile(8787).write_text("4242\nt0\n8787")
    service.install(8787)
    assert not oscompat.pidfile("proxy").exists()


def test_reinstall_leaves_a_running_proxy_alone(fake_windows, monkeypatch):
    """Re-running setup or connect must not cut off agents mid-response."""
    _, started, stopped = fake_windows
    monkeypatch.setattr(wrap, "proxy_healthy", lambda port: True)
    oscompat.pidfile("proxy").write_text("4242\nt0\n8787")
    service.install(8787)
    assert stopped == [] and started == []
    service.install(8790)  # moved to another port: the old one is stopped
    assert stopped == ["proxy"]


def test_tray_login_item_on_windows(fake_windows):
    reg, started, _ = fake_windows
    assert "starts at login" in tray.install_login_item(8787)
    assert reg[tray.WINDOWS_NAME].endswith("-m siftctx tray --port 8787 --background")
    assert started == [["tray", "--port", "8787"]]
    assert "removed" in tray.uninstall_login_item()
    assert tray.WINDOWS_NAME not in reg


def test_tray_install_needs_the_extra(fake_windows, monkeypatch):
    reg, _, _ = fake_windows
    monkeypatch.setitem(sys.modules, "pystray", None)  # import fails
    with pytest.raises(SystemExit):
        tray.install_login_item(8787)
    assert tray.WINDOWS_NAME not in reg


def test_background_mode_logs_and_records_pid(monkeypatch, tmp_path):
    monkeypatch.setattr(oscompat, "home_dir", lambda: tmp_path)
    monkeypatch.setattr(oscompat.atexit, "register", lambda fn: None)
    out, err = sys.stdout, sys.stderr
    try:
        oscompat.become_background("proxy")
        print("hello from pythonw")
        sys.stdout.flush()
    finally:
        sys.stdout.close()
        sys.stdout, sys.stderr = out, err
    assert "hello from pythonw" in (tmp_path / "proxy.log").read_text()
    pid, _, started = (tmp_path / "proxy.pid").read_text().partition("\n")
    assert pid.isdigit() and started


def test_stop_never_kills_a_process_that_reused_the_pid(monkeypatch, tmp_path):
    monkeypatch.setattr(oscompat, "home_dir", lambda: tmp_path)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        time.sleep(0.2)
        (tmp_path / "proxy.pid").write_text(f"{other.pid}\nsome other start time")
        assert not oscompat.stop_background("proxy")
        assert other.poll() is None  # still running
        assert not (tmp_path / "proxy.pid").exists()
        oscompat.record_pid("proxy", other.pid)  # really ours: stopped
        import threading

        threading.Thread(target=other.wait, daemon=True).start()  # reap, as Windows would
        assert oscompat.stop_background("proxy")
        other.wait(timeout=10)
    finally:
        if other.poll() is None:
            other.kill()


def test_powershell_shortcuts_keep_encoding(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.shutil, "which", lambda name: r"C:\Users\Chris O'Neil\siftctx.exe")
    monkeypatch.setattr(setup, "_state_path", lambda: tmp_path / "state.txt")
    bom = tmp_path / "bom.ps1"
    bom.write_bytes("\ufeffSet-Alias ll ls # José\n".encode("utf-8"))
    utf16 = tmp_path / "utf16.ps1"
    utf16.write_bytes("Set-Alias ll ls\n".encode("utf-16"))  # what `>` makes in PowerShell 5.1
    new = tmp_path / "new" / "profile.ps1"
    for rc in (bom, utf16, new):
        setup.write_aliases(rc, ["claude", "codex"])
        setup.write_aliases(rc, ["claude"])  # rewriting replaces, never duplicates
    assert bom.read_bytes().startswith(b"\xef\xbb\xbf")
    text = bom.read_bytes().decode("utf-8-sig")
    assert text.startswith("Set-Alias ll ls # José")
    line = "function claude { & 'C:\\Users\\Chris O''Neil\\siftctx.exe' wrap claude @args }"
    assert text.count("function claude") == 1 and line in text
    assert utf16.read_bytes()[:2] in (b"\xff\xfe", b"\xfe\xff") and line in utf16.read_text(
        "utf-16"
    )
    assert new.read_bytes().startswith(b"\xef\xbb\xbf")  # 5.1 needs a BOM to read UTF-8

    monkeypatch.setattr(setup, "shell_rcs", lambda: [])  # shell changed since setup
    assert set(setup.remove_aliases()) == {bom, utf16, new}
    assert bom.read_bytes().decode("utf-8-sig") == "Set-Alias ll ls # José\n"
    assert utf16.read_text("utf-16") == "Set-Alias ll ls\n"


def test_profile_in_an_unknown_encoding_round_trips(monkeypatch, tmp_path):
    """A cp1252 profile read with a UTF-8 fallback must come back byte for byte."""
    import locale

    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "utf-8")
    monkeypatch.setattr(setup, "_state_path", lambda: tmp_path / "state.txt")
    rc = tmp_path / "old.ps1"
    original = b"# caf\xe9\n"  # cp1252 "café"
    rc.write_bytes(original)
    setup.write_aliases(rc, ["claude"])
    assert rc.read_bytes().startswith(original)
    setup.remove_aliases()
    assert rc.read_bytes() == original


def test_powershell_profiles_for_both_versions(monkeypatch):
    paths = {
        "powershell": "C:\\Users\\José\\Documents\\WindowsPowerShell\\profile.ps1",
        "pwsh": "C:\\Users\\José\\Documents\\PowerShell\\profile.ps1",
    }
    monkeypatch.setattr(setup.shutil, "which", lambda name: name)

    def fake_run(cmd, **kw):
        assert "UTF8" in cmd[-1]
        return subprocess.CompletedProcess(cmd, 0, stdout=(paths[cmd[0]] + "\r\n").encode())

    monkeypatch.setattr(setup.subprocess, "run", fake_run)
    assert [str(p) for p in setup.powershell_profiles()] == list(paths.values())


def test_git_bash_alias_keeps_windows_path(monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setattr(setup.shutil, "which", lambda name: r"C:\Users\me\.local\bin\siftctx.exe")
    block = setup.alias_block(["claude"])
    assert 'alias claude="C:/Users/me/.local/bin/siftctx.exe wrap claude"' in block
    monkeypatch.setattr(setup.shutil, "which", lambda name: r"C:\Program Files\x\siftctx.exe")
    assert "alias claude=\"'C:/Program Files/x/siftctx.exe' wrap claude\"" in setup.alias_block(
        ["claude"]
    )


def test_windows_status_line_quoting(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    for exe, want in (
        (r"C:\Users\me\.venv\Scripts\python.exe", '"C:/Users/me/.venv/Scripts/python.exe"'),
        (r"C:\Program Files\Python\python.exe", '"C:/Program Files/Python/python.exe"'),
    ):
        monkeypatch.setattr(sys, "executable", exe)
        assert connect._statusline_command() == want + " -m siftctx statusline"
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    monkeypatch.setattr(sys, "executable", "/opt/my py/python")
    assert connect._statusline_command() == "'/opt/my py/python' -m siftctx statusline"


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="real Windows APIs")


@windows_only
def test_real_run_key_round_trip():
    import os

    name = f"siftctx-test-{os.getpid()}"
    try:
        oscompat._reg_set(name, "x")
        assert oscompat._reg_get(name) == "x"
    finally:
        assert oscompat._reg_delete(name)
    assert oscompat._reg_get(name) is None and not oscompat._reg_delete(name)


@windows_only
def test_real_pid_check_and_pythonw():
    import os
    import subprocess

    from siftctx import wrap

    assert wrap._win_pid_alive(os.getpid())
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not wrap._win_pid_alive(proc.pid)
    assert oscompat.pythonw().lower().endswith(("pythonw.exe", "python.exe"))


@windows_only
def test_real_background_start_and_stop(tmp_path, monkeypatch):
    """A detached `siftctx proxy --background` starts, records its pid, and stops."""
    import httpx

    monkeypatch.setenv("SIFTCTX_HOME", str(tmp_path))
    monkeypatch.setattr(oscompat, "home_dir", lambda: tmp_path)
    oscompat.start_background(["proxy", "--port", "8797"])
    try:
        for _ in range(100):
            try:
                if httpx.get("http://127.0.0.1:8797/siftctx/health", timeout=0.5).is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            pytest.fail("background proxy didn't start: " + (tmp_path / "proxy.log").read_text())
    finally:
        assert oscompat.stop_background("proxy")


def test_which_finds_programs_outside_the_services_bare_path(monkeypatch, tmp_path):
    from pathlib import Path

    from siftctx import oscompat

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    import os
    import sys

    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))  # launchd's bare PATH
    suffix = ".exe" if sys.platform == "win32" else ""
    tool = tmp_path / f".local/bin/uv-test-tool{suffix}"
    tool.parent.mkdir(parents=True)
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    found = oscompat.which("uv-test-tool")
    assert found and os.path.normcase(found) == os.path.normcase(str(tool))
    assert oscompat.which("no-such-tool-anywhere") is None


def test_doctor_flags_an_agent_that_does_not_start(monkeypatch):
    from siftctx import doctor

    monkeypatch.setattr(doctor.oscompat, "which", lambda b: f"/bin/{b}")
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda cmd, **kw: doctor.subprocess.CompletedProcess(
            cmd, 127, "", "env: node: No such file or directory"
        ),
    )
    checks = {c.name: c for c in doctor.run_checks(network=False)}
    assert checks["Claude Code"].status == "warn"
    assert "didn't start" in checks["Claude Code"].detail


def test_mcp_status_survives_a_hanging_agent(monkeypatch):
    from siftctx import mcp_install

    def hang(cmd, **kw):
        raise mcp_install.subprocess.TimeoutExpired(cmd, 20)

    monkeypatch.setattr(mcp_install.oscompat, "which", lambda b: f"/bin/{b}")
    monkeypatch.setattr(mcp_install.subprocess, "run", hang)
    got = mcp_install.status()
    assert got and all(
        v == "couldn't check (timed out)" for k, v in got.items() if k in mcp_install.CLI_AGENTS
    )


def test_tool_env_adds_install_folders_to_path(monkeypatch, tmp_path):
    from pathlib import Path

    from siftctx import oscompat

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    import os

    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
    (tmp_path / ".nvm/versions/node/v22.1.0/bin").mkdir(parents=True)
    path = oscompat.tool_env()["PATH"].split(os.pathsep)
    assert path[:2] == ["/usr/bin", "/bin"]
    assert str(tmp_path / ".nvm/versions/node/v22.1.0/bin") in path


def test_tray_icon_text_fits_a_tray_icon():
    from siftctx.tray import _icon_image, icon_text

    cases = {
        0: "0",
        950: "950",
        9_999: "10K",
        12_345: "12K",
        999_999: "1.0M",
        6_712_000: "6.7M",
        9_960_000: "10M",
        23_000_000: "23M",
    }
    assert {n: icon_text(n) for n in cases} == cases
    assert _icon_image("6.7M").size == (64, 64)


def test_details_panel_opens_as_a_small_app_window(monkeypatch):
    from siftctx import tray

    monkeypatch.setattr(tray, "_app_browser", lambda: "/usr/bin/msedge")
    monkeypatch.setattr(tray, "_work_area", lambda: (0, 0, 1920, 1040))
    cmd = tray.panel_command(8787)
    assert cmd[1] == "--app=http://127.0.0.1:8787/siftctx/popover"
    assert "--window-position=1528,428" in cmd


def test_notifications_pass_text_as_arguments(monkeypatch):
    from siftctx import notify

    seen = []
    monkeypatch.setattr(notify.subprocess, "run", lambda cmd, **kw: seen.append(cmd))
    monkeypatch.setattr(notify.sys, "platform", "darwin")
    notify.send('a "quoted" title', "body; rm -rf ~")
    assert seen[-1][0] == "osascript" and seen[-1][-2:] == ['a "quoted" title', "body; rm -rf ~"]


def test_finds_only_this_installs_mcp_servers(monkeypatch):
    root = r"C:\Users\A B\AppData\Roaming\uv\tools\siftctx"
    venv, base = root + r"\Scripts\python.exe", r"C:\Python312\python.exe"

    def proc(pid, parent, exe, line):
        return {
            "ProcessId": pid, "ParentProcessId": parent, "ExecutablePath": exe, "CommandLine": line
        }  # fmt: skip

    procs = [
        proc(1, 0, venv, f'"{venv}" -m siftctx mcp'),
        proc(2, 1, base, f'"{base}" -m siftctx mcp --home C:\\x'),  # the real Python
        proc(3, 0, venv, f'"{venv}" "C:\\bin\\siftctx.exe" wrap claude'),
        proc(4, 3, r"C:\claude.exe", "claude"),
        proc(5, 0, venv, f'"{venv}" -m siftctx proxy --port 8787'),
        proc(6, 0, r"C:\other\python.exe", "python -m siftctx mcp"),  # another install
        proc(8, 0, None, None),
        proc(9, 0, venv, f'"{venv}" "C:\\bin\\siftctx.exe" claude work'),  # short for wrap
        proc(10, 0, venv, f'"{venv}" -m siftctx codex'),
        # What an agent is asked must not look like a command of ours.
        proc(11, 0, venv, f'"{venv}" -m siftctx wrap claude -p "run python -m siftctx mcp"'),
        proc(12, 0, venv, f'"{venv}" -m siftctx wrap claude -p siftctx mcp'),
    ]
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(oscompat, "_win_processes", lambda: procs)
    assert oscompat.siftctx_processes("mcp", prefix=root) == [1, 2]
    monkeypatch.setattr(sys, "prefix", root.upper())
    assert oscompat.wrapped_sessions() == [3, 9, 10, 11, 12]


def test_windows_update_stops_mcp_servers_and_updates_the_extension(
    fake_windows, monkeypatch, tmp_path
):
    from siftctx import update

    monkeypatch.setattr(update, "home_dir", lambda: tmp_path)
    monkeypatch.setattr(update, "_siftctx_base", lambda: ["siftctx"])
    monkeypatch.setattr(oscompat, "detached_flags", lambda breakaway=True: {})
    monkeypatch.setattr(update.subprocess, "Popen", lambda *a, **k: None)
    update.launch_windows_update(update.Plan("uv-tool", ["uv", "tool", "upgrade", "siftctx"]))
    script = (tmp_path / "update.cmd").read_text(encoding="utf-8")
    stop, upgrade = script.index("-EncodedCommand"), script.index("tool upgrade siftctx")
    assert stop < upgrade < script.index("update --extensions")


@windows_only
def test_real_mcp_server_is_found_and_stopped():
    import subprocess
    import time

    proc = subprocess.Popen(
        [sys.executable, "-m", "siftctx", "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        found = []
        for _ in range(10):
            found = oscompat.siftctx_processes("mcp")
            if proc.pid in found:
                break
            time.sleep(1)
        assert proc.pid in found
        assert oscompat.stop_mcp_servers() >= 1
        proc.wait(timeout=20)
    finally:
        proc.kill()


@windows_only
def test_real_update_script_stops_servers_retries_and_continues(tmp_path):
    import subprocess

    from siftctx import update

    # Fails the first time, as when a file is still in use.
    fake = tmp_path / "upgrade.py"
    fake.write_text(
        "import pathlib, sys\n"
        "p = pathlib.Path(__file__).with_name('tries.txt')\n"
        "n = len(p.read_text()) if p.exists() else 0\n"
        "p.write_text('x' * (n + 1))\n"
        "sys.exit(0 if n else 1)\n"
    )
    after = tmp_path / "after.cmd"
    after.write_text("@echo off\r\necho %1>>after.txt\r\n")
    server = subprocess.Popen(
        [sys.executable, "-m", "siftctx", "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    try:
        script = tmp_path / "update.cmd"
        plan = update.Plan("uv-tool", [sys.executable, str(fake)])
        restart = [[str(after), "one"], [str(after), "two"]]
        script.write_text(update._windows_script(plan, restart, gone.pid), encoding="utf-8")
        subprocess.run(["cmd", "/c", str(script)], cwd=tmp_path, timeout=120, check=False)
        assert (tmp_path / "tries.txt").read_text() == "xx"
        assert (tmp_path / "after.txt").read_text().split() == ["one", "two"]
        server.wait(timeout=20)
    finally:
        server.kill()
