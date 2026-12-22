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
import base64
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from siftctx.store import home_dir

WINDOWS = sys.platform == "win32"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashing up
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


def write_pid(path: Path, pid: int, port: int | None = None) -> None:
    """Remember a process as ours: pid, start time, and the port it serves."""
    path.write_text(f"{pid}\n{process_start_time(pid) or ''}\n{port or ''}")


def read_pid(path: Path) -> tuple[int, str, str] | None:
    """(pid, start time, port) from a pid file; None if missing or unreadable."""
    try:
        lines = path.read_text().split("\n") + ["", ""]
        return int(lines[0]), lines[1], lines[2]
    except (OSError, ValueError):
        return None


def is_same_process(pid: int, started: str) -> bool:
    """True only if pid is still the process that was recorded (not a reused pid)."""
    return bool(started) and process_start_time(pid) == started


def record_pid(name: str, pid: int, port: int | None = None) -> None:
    write_pid(pidfile(name), pid, port)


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
    found = read_pid(path)
    if found is None:
        return False
    pid, started, _ = found
    path.unlink(missing_ok=True)
    if not is_same_process(pid, started):
        return False  # exited, or the pid now belongs to another program
    try:
        os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
    except OSError:
        return False
    # TerminateProcess returns before the process is gone; wait so its port is free.
    for _ in range(50):
        if not is_same_process(pid, started):
            break
        time.sleep(0.1)
    return True


# Base64, because a process without a console can't choose PowerShell's output encoding.
_LIST_PROCESSES = (
    "$p = @(Get-CimInstance Win32_Process | "
    "Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine); "
    "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("
    "(ConvertTo-Json -Compress -InputObject $p)))"
)


def _win_processes() -> list[dict]:
    """Every process on Windows. OSError if they can't be listed (PowerShell blocked)."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _LIST_PROCESSES],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        ).stdout
        found = json.loads(base64.b64decode(out))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise OSError(f"couldn't list running programs: {exc}") from exc
    if not isinstance(found, list) or not found:
        raise OSError("couldn't list running programs")
    return found


def _siftctx_command(line: str) -> str:
    """The word after `python -m siftctx` or `siftctx.exe` in a command line, or ""."""
    words = [w.replace('"', "") for w in re.findall(r'(?:"[^"]*"|[^\s"])+', line)]
    for i, word in enumerate(words[:-1]):
        if word == "-m":  # the first -m decides: later ones belong to the program
            return words[i + 2] if words[i + 1] == "siftctx" and len(words) > i + 2 else ""
        if re.split(r"[\\/]", word)[-1].lower() in ("siftctx", "siftctx.exe"):
            return words[i + 1]
    return ""


def siftctx_processes(*commands: str, prefix: str | None = None) -> list[int]:
    """Pids running `siftctx <command>` from this install (Windows only).

    Windows can't replace files these have open. A virtual environment's python.exe
    starts the real Python as a child, so both are returned. OSError if unknown.
    """
    if not WINDOWS:
        return []
    root = (prefix or sys.prefix).replace("/", "\\").rstrip("\\").lower() + "\\"
    procs = _win_processes()

    def inside(proc: dict) -> bool:
        exe = (proc.get("ExecutablePath") or "").replace("/", "\\").lower()
        return exe.startswith(root)

    ours = {p["ProcessId"] for p in procs if inside(p)}
    return [
        p["ProcessId"]
        for p in procs
        if (p["ProcessId"] in ours or p.get("ParentProcessId") in ours)
        and _siftctx_command(p.get("CommandLine") or "") in commands
        and p["ProcessId"] != os.getpid()
    ]


def wrapped_sessions() -> list[int]:
    """Agents started with `siftctx wrap claude` or its short form `siftctx claude`."""
    from siftctx import wrap

    return siftctx_processes("wrap", *wrap.PROFILE_AGENTS)


def stop_mcp_servers() -> int:
    """Stop the `siftctx mcp` servers agents started from this install (Windows only)."""
    stopped = 0
    for pid in siftctx_processes("mcp"):
        try:
            os.kill(pid, signal.SIGTERM)
            stopped += 1
        except OSError:  # already gone: it exits with its parent
            pass
    return stopped


def stop_mcp_command(prefix: str | None = None) -> list[str]:
    """The same as a command that doesn't use our Python, whose files an update replaces."""
    root = (prefix or sys.prefix).replace("/", "\\").rstrip("\\") + "\\"
    script = rf"""
$root = '{root.replace("'", "''")}'
$all = @(Get-CimInstance Win32_Process)
$ours = @($all | Where-Object {{ $_.ExecutablePath -and
  $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) }} |
  ForEach-Object {{ $_.ProcessId }})
$all | Where-Object {{
  (($ours -contains $_.ProcessId) -or ($ours -contains $_.ParentProcessId)) -and
  $_.CommandLine -match '^("[^"]*"|\S+)\s+-m\s+siftctx\s+mcp(\s|$)' }} |
  ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


def become_background(name: str) -> None:
    """For `--background`: send output to ~/.siftctx/<name>.log and record our pid.

    pythonw.exe has no stdout or stderr at all, so without this any log line or
    traceback would be lost.
    """
    log = open(home_dir() / f"{name}.log", "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    sys.stdout = sys.stderr = log
    argv = sys.argv
    port = argv[argv.index("--port") + 1] if "--port" in argv[:-1] else None
    record_pid(name, os.getpid(), int(port) if port and port.isdigit() else None)

    def _forget() -> None:
        path = pidfile(name)
        try:
            if path.read_text().split("\n", 1)[0] == str(os.getpid()):
                path.unlink()
        except OSError:
            pass

    atexit.register(_forget)


# ---------------------------------------------------------------- finding programs


def extra_bin_dirs() -> list[Path]:
    """Where agents, uv and pipx usually live. The background service starts with
    a bare PATH (launchd gives /usr/bin:/bin:/usr/sbin:/sbin), so look here too."""
    home = Path.home()
    dirs = [
        home / ".local/bin",
        home / ".claude/local",
        home / ".npm-global/bin",
        home / ".volta/bin",
        home / ".bun/bin",
        home / ".cargo/bin",
        home / "bin",
    ]
    nvm = home / ".nvm/versions/node"
    try:  # newest Node first
        dirs += sorted((d / "bin" for d in nvm.iterdir()), reverse=True)
    except OSError:
        pass
    if WINDOWS:
        for var, rel in (("APPDATA", "npm"), ("LOCALAPPDATA", "Programs/Python/Launcher")):
            if os.environ.get(var):
                dirs.append(Path(os.environ[var]) / rel)
    else:
        dirs += [
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
            Path("/home/linuxbrew/.linuxbrew/bin"),
        ]
    return dirs


def which(name: str) -> str | None:
    """shutil.which, falling back to the usual install folders."""
    import shutil

    found = shutil.which(name)
    if found:
        return found
    extra = os.pathsep.join(str(d) for d in extra_bin_dirs() if d.is_dir())
    return shutil.which(name, path=extra) if extra else None


def tool_env() -> dict[str, str]:
    """os.environ with the usual install folders on PATH, so npm-installed agents
    (`#!/usr/bin/env node`) can find node when the service's PATH is bare."""
    env = dict(os.environ)
    have = env.get("PATH", "").split(os.pathsep)
    extra = [str(d) for d in extra_bin_dirs() if d.is_dir() and str(d) not in have]
    env["PATH"] = os.pathsep.join([*have, *extra])
    return env
