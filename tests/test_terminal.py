import json
import re
import shlex
import sys

import pytest

from siftctx import accounts, terminal


@pytest.fixture
def home(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".claude").mkdir()
    return tmp_path


def test_macos_writes_a_quoted_script_and_opens_it(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(terminal.sys, "platform", "darwin")
    monkeypatch.setattr(terminal.subprocess, "run", lambda argv, **kw: calls.append(argv))
    folder = tmp_path / "my project; rm -rf ~"
    folder.mkdir()
    note = terminal.open_window("claude", "work", folder)
    script = calls[0][1]
    assert calls[0][0] == "open" and "start-claude-work-" in script and script.endswith(".command")
    text = open(script).read()
    assert f"cd {shlex.quote(str(folder))} || exit 1" in text
    assert text.rstrip().endswith(
        f"exec {shlex.join([sys.executable, '-m', 'siftctx', 'claude', 'work'])}"
    )
    assert "terminal window" in note
    terminal.open_window("claude", "work", tmp_path)
    assert calls[1][1] != script  # a second click gets its own file


def test_windows_opens_a_new_console(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(
        terminal.subprocess, "Popen", lambda argv, **kw: seen.update(argv=argv, **kw)
    )
    terminal.open_window("codex", "", tmp_path)
    assert seen["argv"][-2:] == ["siftctx", "codex"] and seen["cwd"] == tmp_path
    assert seen["creationflags"]


def test_windows_service_uses_python_not_pythonw(monkeypatch, tmp_path):
    (tmp_path / "pythonw.exe").write_text("")
    (tmp_path / "python.exe").write_text("")
    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(terminal.sys, "executable", str(tmp_path / "pythonw.exe"))
    assert terminal.command("claude", "work")[0] == str(tmp_path / "python.exe")


def test_linux_without_a_desktop_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(terminal.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(terminal.shutil, "which", lambda name: "/usr/bin/xterm")
    with pytest.raises(terminal.TerminalError, match="desktop"):
        terminal.open_window("claude", "", tmp_path)


def test_linux_without_a_terminal_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(terminal.sys, "platform", "linux")
    monkeypatch.setattr(terminal.shutil, "which", lambda name: None)
    with pytest.raises(terminal.TerminalError):
        terminal.open_window("claude", "", tmp_path)


def test_folder_must_exist(tmp_path):
    with pytest.raises(terminal.TerminalError):
        terminal.open_window("claude", "", tmp_path / "missing")
    with pytest.raises(terminal.TerminalError):
        terminal.open_window("claude", "", "relative/path")


def test_recent_folders_most_recent_first(home):
    import os

    a, b = home / "a", home / "b"
    a.mkdir()
    b.mkdir()
    (home / ".claude.json").write_text(
        json.dumps({"projects": {str(a): {}, str(b): {}, str(home / "gone"): {}, "rel": {}}})
    )
    for path, t in ((a, 100), (b, 200)):
        d = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(path))
        d.mkdir(parents=True)
        os.utime(d, (t, t))
    assert accounts.recent_folders() == [str(b), str(a), str(home)]


def test_dashboard_switch_only_opens_real_accounts(home, monkeypatch):
    from tests.test_ux import _auth, _client

    opened = []
    monkeypatch.setattr(
        terminal, "open_window", lambda agent, name, folder: opened.append((agent, name)) or "ok"
    )
    c = _client()
    body = {"action": "open", "agent": "claude", "name": "work", "folder": str(home)}
    assert c.post("/siftctx/api/accounts", json=body).status_code == 403  # needs the page token
    assert c.post("/siftctx/api/accounts", headers=_auth(), json=body).status_code == 400
    accounts.create("claude", "work")
    r = c.post("/siftctx/api/accounts", headers=_auth(), json=body)
    assert r.json() == {"ok": True, "note": "ok"}
    r = c.post("/siftctx/api/accounts", headers=_auth(), json={**body, "name": ""})
    assert r.status_code == 200
    assert opened == [("claude", "work"), ("claude", "")]
    bad = {**body, "folder": 5}
    assert c.post("/siftctx/api/accounts", headers=_auth(), json=bad).status_code == 400
