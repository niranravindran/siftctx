"""Windows: background service, tray at login, PowerShell shortcuts, status line."""

from __future__ import annotations

import sys

import pytest

from siftctx import connect, oscompat, service, setup, tray


@pytest.fixture
def fake_windows(monkeypatch):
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
    monkeypatch.setattr("siftctx.wrap.proxy_healthy", lambda port: False)
    return reg, started, stopped


def test_service_on_windows(fake_windows):
    reg, started, stopped = fake_windows
    assert "Starts at login" in service.install(8790)
    line = reg[service.WINDOWS_NAME]
    assert line == r'"C:\Py Tools\pythonw.exe" -m siftctx proxy --port 8790 --background'
    assert started == [["proxy", "--port", "8790"]]
    assert service.status().startswith("installed")
    assert service.uninstall() == "Stopped and removed."
    assert service.status() == "not installed" and stopped == ["proxy"]


def test_tray_login_item_on_windows(fake_windows):
    reg, started, _ = fake_windows
    assert "starts at login" in tray.install_login_item(8787)
    assert reg[tray.WINDOWS_NAME].endswith("-m siftctx tray --port 8787 --background")
    assert started == [["tray", "--port", "8787"]]
    assert "removed" in tray.uninstall_login_item()
    assert tray.WINDOWS_NAME not in reg


def test_background_mode_logs_and_records_pid(monkeypatch, tmp_path):
    monkeypatch.setattr(oscompat, "home_dir", lambda: tmp_path)
    out, err = sys.stdout, sys.stderr
    try:
        oscompat.become_background("proxy")
        print("hello from pythonw")
        sys.stdout.flush()
    finally:
        sys.stdout.close()
        sys.stdout, sys.stderr = out, err
    assert "hello from pythonw" in (tmp_path / "proxy.log").read_text()
    assert (tmp_path / "proxy.pid").read_text().isdigit()


def test_powershell_shortcuts(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.shutil, "which", lambda name: r"C:\Users\Chris O'Neil\siftctx.exe")
    profile = tmp_path / "profile.ps1"
    profile.write_text("\ufeffSet-Alias ll ls\n", encoding="utf-8")  # BOM, as Windows editors save
    setup.write_aliases(profile, ["claude", "codex"])
    text = profile.read_text(encoding="utf-8")
    assert "function claude { & 'C:\\Users\\Chris O''Neil\\siftctx.exe' wrap claude @args }" in text
    assert text.startswith("Set-Alias ll ls")
    setup.write_aliases(profile, ["claude"])  # rewriting replaces, never duplicates
    assert profile.read_text(encoding="utf-8").count("function claude") == 1


def test_windows_status_line_uses_double_quotes(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\Python\python.exe")
    assert connect._statusline_command() == (
        r'"C:\Program Files\Python\python.exe" -m siftctx statusline'
    )
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert connect._statusline_command() == (
        "'C:\\Program Files\\Python\\python.exe' -m siftctx statusline"
    )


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
    import time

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
                time.sleep(0.2)
        else:
            pytest.fail("background proxy didn't start: " + (tmp_path / "proxy.log").read_text())
    finally:
        assert oscompat.stop_background("proxy")
