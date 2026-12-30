"""The tray comes with the base install and `siftctx setup` turns it on."""

from __future__ import annotations

import subprocess
import sys

import pytest

from siftctx import connect, mcp_install, oscompat, service, setup, tray

ENV = ("CI", "DISPLAY", "WAYLAND_DISPLAY", "SSH_CONNECTION", "SSH_TTY")
WSL_ENV = ("WSL_DISTRO_NAME", "WSL_INTEROP")


def _local_desktop_env(monkeypatch):
    """A machine that isn't CI, SSH, a container or WSL, whatever runs the tests."""
    for var in ENV + WSL_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(tray, "_in_container", lambda: False)
    monkeypatch.setattr(tray, "_proc_version", lambda: "Linux version 6.8.0-generic")


@pytest.fixture
def quiet_setup(monkeypatch):
    """setup.run() with no agents, no shell rc and a fake tray login item."""
    calls: list[tuple[str, int | None]] = []
    monkeypatch.setattr(setup, "detect", lambda: ([], []))
    monkeypatch.setattr(setup, "shell_rcs", lambda: [])
    monkeypatch.setattr(setup, "editors_to_offer", lambda: [])  # never the real editors
    monkeypatch.setattr(setup, "_remove_editor_extension", lambda: None)
    _local_desktop_env(monkeypatch)

    def install(port):
        calls.append(("install", port))
        return "Menu-bar icon starts at login."

    def uninstall():
        calls.append(("uninstall", None))
        return "Menu-bar icon removed from login items and stopped."

    monkeypatch.setattr(tray, "install_login_item", install)
    monkeypatch.setattr(tray, "uninstall_login_item", uninstall)
    return calls


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_setup_installs_the_tray_by_default(quiet_setup, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    assert setup.run(port=8791) == 0  # stdin isn't a terminal: every default is taken
    assert quiet_setup == [("install", 8791)]


@pytest.mark.parametrize("var", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_setup_installs_the_tray_on_a_linux_desktop(quiet_setup, monkeypatch, var):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv(var, ":0")
    setup.run()
    assert quiet_setup == [("install", 8787)]


def test_setup_installs_the_tray_with_yes(quiet_setup, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "darwin")
    setup.run(yes=True)
    assert quiet_setup == [("install", 8787)]
    assert "menu bar" in capsys.readouterr().out


def test_setup_skips_the_tray_on_headless_linux(quiet_setup, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    setup.run(yes=True)
    assert quiet_setup == []
    assert "Savings in" not in capsys.readouterr().out


def test_setup_skips_the_tray_in_ci_and_containers(quiet_setup, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(tray, "_in_container", lambda: True)
    setup.run(yes=True)
    monkeypatch.setattr(tray, "_in_container", lambda: False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("CI", "true")
    setup.run(yes=True)
    assert quiet_setup == []


def test_setup_numbers_the_steps_it_shows(quiet_setup, monkeypatch, capsys):
    """Headless Linux, no agents: the tools and tray steps are hidden, no gaps."""
    monkeypatch.setattr(sys, "platform", "linux")
    setup.run(yes=True)
    out = capsys.readouterr().out
    for title in ("1. Agents on this machine", "2. Always on", "3. Preferences"):
        assert title in out
    assert "4. " not in out


@pytest.mark.parametrize(
    "platform,var", [("darwin", "SSH_CONNECTION"), ("win32", "SSH_TTY"), ("linux", "SSH_TTY")]
)
def test_setup_skips_the_tray_over_ssh(quiet_setup, monkeypatch, platform, var):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("DISPLAY", "localhost:10.0")  # X forwarding
    monkeypatch.setenv(var, "10.0.0.2 51000 10.0.0.1 22")
    setup.run(yes=True)
    assert quiet_setup == []


@pytest.mark.parametrize("var", WSL_ENV)
def test_no_desktop_session_in_wsl(monkeypatch, var):
    _local_desktop_env(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")  # WSLg sets both
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert tray.desktop_session()
    monkeypatch.setenv(var, "Ubuntu")
    assert not tray.desktop_session()


def test_no_desktop_session_in_wsl_by_kernel(monkeypatch):
    _local_desktop_env(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(
        tray, "_proc_version", lambda: "Linux version 5.15.167.4-microsoft-standard-WSL2"
    )
    assert not tray.desktop_session()


def test_setup_continues_when_the_tray_fails(quiet_setup, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "win32")

    def broken(port):
        raise SystemExit("no tray here")

    monkeypatch.setattr(tray, "install_login_item", broken)
    assert setup.run(yes=True) == 0
    out = capsys.readouterr().out
    assert "no tray here" in out and "Saved preferences" in out


def test_setup_undo_removes_the_tray(quiet_setup, monkeypatch):
    monkeypatch.setattr(connect, "disconnect", lambda agents, remove_service=False: [])
    monkeypatch.setattr(mcp_install, "uninstall", lambda a: "Not registered")
    monkeypatch.setattr(service, "uninstall", lambda: "not installed")
    monkeypatch.setattr(setup, "remove_aliases", lambda: [])
    assert setup.undo() == 0
    assert quiet_setup == [("uninstall", None)]


@pytest.fixture
def fake_linux(monkeypatch, tmp_path):
    started: list[list[str]] = []
    monkeypatch.setattr(sys, "platform", "linux")
    _local_desktop_env(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(oscompat, "pythonw", lambda: "/home/a b/.venv/bin/python")
    monkeypatch.setattr(oscompat, "start_background", lambda args: started.append(args) or 1)
    monkeypatch.setattr(oscompat, "stop_background", lambda name: False)
    monkeypatch.setitem(sys.modules, "pystray", object())
    return started


def test_tray_login_item_on_linux(fake_linux, tmp_path):
    assert "starts at login" in tray.install_login_item(8792)
    path = tmp_path / "config/autostart/siftctx-tray.desktop"
    text = path.read_text()
    assert 'Exec="/home/a b/.venv/bin/python" -m siftctx tray --port 8792 --background\n' in text
    assert fake_linux == [["tray", "--port", "8792"]]
    assert tray.login_item_installed()
    assert "removed" in tray.uninstall_login_item()
    assert not path.exists() and not tray.login_item_installed()
    assert "wasn't" in tray.uninstall_login_item()


def test_tray_login_item_without_a_display(fake_linux, monkeypatch, tmp_path):
    """Written for the next desktop login, but not started where nobody can see it."""
    monkeypatch.delenv("DISPLAY")
    assert "next desktop login" in tray.install_login_item(8787)
    assert tray.login_item_installed() and fake_linux == []


@pytest.fixture
def no_pystray_import(monkeypatch):
    """Records any `import pystray`: inside the proxy that would connect to the display."""
    import builtins

    imported: list[str] = []
    real = builtins.__import__

    def spy(name, *args, **kwargs):
        if name.split(".")[0] == "pystray":
            imported.append(name)
        return real(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "pystray", raising=False)
    monkeypatch.setattr(builtins, "__import__", spy)
    return imported


def test_linux_install_does_not_import_pystray(fake_linux, monkeypatch, no_pystray_import):
    monkeypatch.delitem(sys.modules, "pystray", raising=False)
    assert "starts at login" in tray.install_login_item(8787)
    assert no_pystray_import == [] and "pystray" not in sys.modules


def test_windows_install_does_not_import_pystray(monkeypatch, no_pystray_import):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(oscompat, "set_login_item", lambda name, args: "")
    monkeypatch.setattr(oscompat, "start_background", lambda args: 1)
    monkeypatch.setattr(oscompat, "stop_background", lambda name: False)
    assert "starts at login" in tray.install_login_item(8787)
    assert no_pystray_import == [] and "pystray" not in sys.modules


def test_desktop_exec_escapes():
    assert tray._desktop_exec(["/usr/bin/python", "-m"]) == "/usr/bin/python -m"
    assert tray._desktop_exec(['/a "b"/$x', "50%"]) == r'"/a \\"b\\"/\\$x" 50%%'


def _modules_after(code: str) -> set[str]:
    out = subprocess.run(
        [sys.executable, "-c", code + "\nimport sys\nprint(' '.join(sys.modules))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return set(out.split())


GUI_MODULES = {"pystray", "AppKit", "objc", "Xlib", "siftctx.tray_mac"}


def test_proxy_import_does_not_load_the_tray():
    """The proxy and the Docker image must run without a display."""
    loaded = _modules_after("import siftctx.proxy, siftctx.setup, siftctx.connections")
    assert not loaded & GUI_MODULES


def test_cli_help_does_not_load_the_tray():
    code = (
        "from siftctx.cli import main\n"
        "try:\n    main(['--help'])\nexcept SystemExit:\n    pass\n"
        "try:\n    main(['setup', '--help'])\nexcept SystemExit:\n    pass"
    )
    assert not _modules_after(code) & GUI_MODULES


def test_pystray_is_a_base_dependency():
    import tomllib
    from pathlib import Path

    meta = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    deps = meta["project"]["dependencies"]
    assert any(d.startswith("pystray") for d in deps)
    assert "pyobjc-framework-WebKit>=10; sys_platform == 'darwin'" in deps
    assert meta["project"]["optional-dependencies"]["tray"] == []


def test_settings_page_offers_the_tray_on_linux(fake_linux):
    from siftctx import connections

    assert connections._tray_state() == "off"  # was "unavailable" on Linux
    tray.install_login_item(8787)
    assert connections._tray_state() == "on"
