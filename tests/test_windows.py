"""Windows: `siftctx wrap` must not use POSIX-only signals or kill processes it checks."""

from __future__ import annotations

import signal

from siftctx import wrap


def test_run_agent_without_sighup(monkeypatch, tmp_path):
    monkeypatch.delattr(signal, "SIGHUP", raising=False)
    monkeypatch.setattr(wrap, "ensure_proxy", lambda port: None)
    monkeypatch.setattr(wrap, "_register", lambda port: tmp_path / "marker")
    monkeypatch.setattr(wrap, "_release", lambda port, marker: None)
    monkeypatch.setattr(wrap.subprocess, "call", lambda cmd, env: 0)
    old = signal.getsignal(signal.SIGTERM)
    try:
        assert wrap.run_agent(8787, ["agent"], {}, "Agent") == 0
    finally:
        signal.signal(signal.SIGTERM, old)


def test_pid_check_never_kills_on_windows(monkeypatch):
    def no_kill(*a):
        raise AssertionError("os.kill(pid, 0) terminates the process on Windows")

    monkeypatch.setattr(wrap, "WINDOWS", True)
    monkeypatch.setattr(wrap.os, "kill", no_kill)
    monkeypatch.setattr(wrap, "_win_pid_alive", lambda pid: pid == 42)
    assert wrap._pid_alive(42) and not wrap._pid_alive(7) and not wrap._pid_alive(-1)


def test_proxy_start_options(monkeypatch):
    monkeypatch.setattr(wrap, "WINDOWS", False)
    assert wrap._detached() == {"start_new_session": True}
    monkeypatch.setattr(wrap, "WINDOWS", True)
    monkeypatch.setattr(wrap.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(wrap.subprocess, "CREATE_NO_WINDOW", 0x8000000, raising=False)
    assert wrap._detached() == {"creationflags": 0x8000200}
