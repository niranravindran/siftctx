"""Small platform differences, mostly Windows.

On Windows, "start at login" is a value under the per-user Run key
(HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run), which needs no admin
rights. Programs started there run with pythonw.exe so no console window opens;
they write their output to a log file under ~/.siftctx and record their pid so
they can be stopped again.
"""

from __future__ import annotations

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
    """One command line for a shell: POSIX quoting, or Windows double quotes
    (which cmd, PowerShell and Git Bash all read)."""
    return subprocess.list2cmdline(args) if WINDOWS else shlex.join(args)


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

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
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


# ---------------------------------------------------------------- background processes


def pidfile(name: str) -> Path:
    return home_dir() / f"{name}.pid"


def detached_flags() -> dict:
    if WINDOWS:
        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
            | subprocess.DETACHED_PROCESS
        )
        return {"creationflags": flags}
    return {"start_new_session": True}


def start_background(args: list[str]) -> int:
    """Start `siftctx <args> --background` now, detached from this terminal."""
    proc = subprocess.Popen(
        login_command(args),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **detached_flags(),
    )
    return proc.pid


def stop_background(name: str) -> bool:
    """Stop a process started with --background, using the pid it recorded."""
    path = pidfile(name)
    try:
        pid = int(path.read_text())
    except (OSError, ValueError):
        return False
    path.unlink(missing_ok=True)
    try:
        os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
    except OSError:
        return False
    return True


def become_background(name: str) -> None:
    """For `--background`: send output to ~/.siftctx/<name>.log and record our pid.

    pythonw.exe has no stdout or stderr at all, so without this any log line or
    traceback would fail.
    """
    log = open(home_dir() / f"{name}.log", "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    sys.stdout = sys.stderr = log
    pidfile(name).write_text(str(os.getpid()))
