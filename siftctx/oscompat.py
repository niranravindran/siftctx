"""Small platform differences, mostly Windows.

On Windows, "start at login" is a value under the per-user Run key
(HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run), which needs no admin
rights. Programs started there run with pythonw.exe so no console window opens;
they write their output to a log file under ~/.siftctx and record their pid
(with the process's start time, so a reused pid is never mistaken for ours) so
they can be stopped again.
"""

from __future__ import annotations

import atexit
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path

from siftctx.store import home_dir

WINDOWS = sys.platform == "win32"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def quote_command(args: list[str]) -> str:
    """One command line for a shell.

    On Windows the program path is double-quoted with forward slashes, which
    Git Bash (what Claude Code runs commands with), cmd and CreateProcess all
    read the same way. Backslashes would be eaten by bash.
    """
    if not WINDOWS:
        return shlex.join(args)
    exe = '"' + str(args[0]).replace("\\", "/") + '"'
    return " ".join([exe, *args[1:]]) if args[1:] else exe


def pythonw() -> str:
    """pythonw.exe next to the running Python on Windows (no console window)."""
    if WINDOWS:
        candidate = Path(sys.executable).with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return sys.executable


# ---------------------------------------------------------------- Run key


def _reg_set(name: str, value: str) -> None:
    import winreg

    # CreateKeyEx: a fresh account may not have a Run key yet.
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def _reg_get(name: str) -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None


def _reg_delete(name: str) -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
        return True
    except FileNotFoundError:
        return False


def login_command(args: list[str]) -> list[str]:
    return [pythonw(), "-m", "siftctx", *args, "--background"]


def set_login_item(name: str, args: list[str]) -> str:
    """Run `siftctx <args>` at login. Returns the command line stored."""
    line = subprocess.list2cmdline(login_command(args))
    _reg_set(name, line)
    return line


def login_item(name: str) -> str | None:
    return _reg_get(name)


def remove_login_item(name: str) -> bool:
    return _reg_delete(name)


# ---------------------------------------------------------------- process identity


def _win_start_time(pid: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, ex, kern, user = (wintypes.FILETIME() for _ in range(4))
        ok = kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(ex), ctypes.byref(kern), ctypes.byref(user)
        )
        return f"{created.dwHighDateTime}:{created.dwLowDateTime}" if ok else None
    finally:
        kernel32.CloseHandle(handle)


def process_start_time(pid: int) -> str | None:
    """When a process started, as an opaque string; None if it isn't running."""
    if pid <= 0:
        return None
    if WINDOWS:
        return _win_start_time(pid)
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out or None


# ---------------------------------------------------------------- background processes


def pidfile(name: str) -> Path:
    return home_dir() / f"{name}.pid"


def record_pid(name: str, pid: int) -> None:
    """Remember a process as ours: its pid and start time."""
    pidfile(name).write_text(f"{pid}\n{process_start_time(pid) or ''}")


def detached_flags(breakaway: bool = True) -> dict:
    if WINDOWS:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        if breakaway:  # outlive a terminal or IDE that kills its job on close
            flags |= 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
        return {"creationflags": flags}
    return {"start_new_session": True}


def start_background(args: list[str]) -> int:
    """Start `siftctx <args> --background` now, detached from this terminal.

    It runs from ~/.siftctx so it doesn't lock the current folder or import
    modules from it.
    """
    kwargs = dict(
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(home_dir()),
    )
    try:
        proc = subprocess.Popen(login_command(args), **kwargs, **detached_flags())
    except OSError:  # the job doesn't allow breakaway
        proc = subprocess.Popen(login_command(args), **kwargs, **detached_flags(False))
    return proc.pid


def stop_background(name: str) -> bool:
    """Stop a process started with --background, only if it's still the same process."""
    path = pidfile(name)
    try:
        pid_line, _, started = path.read_text().partition("\n")
        pid = int(pid_line)
    except (OSError, ValueError):
        return False
    path.unlink(missing_ok=True)
    current = process_start_time(pid)
    if not current or not started or current != started:
        return False  # exited, or the pid now belongs to another program
    try:
        os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
    except OSError:
        return False
    return True


def become_background(name: str) -> None:
    """For `--background`: send output to ~/.siftctx/<name>.log and record our pid.

    pythonw.exe has no stdout or stderr at all, so without this any log line or
    traceback would be lost.
    """
    log = open(home_dir() / f"{name}.log", "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    sys.stdout = sys.stderr = log
    record_pid(name, os.getpid())

    def _forget() -> None:
        path = pidfile(name)
        try:
            if path.read_text().split("\n", 1)[0] == str(os.getpid()):
                path.unlink()
        except OSError:
            pass

    atexit.register(_forget)
