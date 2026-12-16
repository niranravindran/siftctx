"""Open a new terminal window running a siftctx command (the dashboard's Switch button).

macOS: writes a small .command file and opens it, so Terminal (or whatever
app opens .command files) runs it; no Apple Events permission is needed.
Windows: a new console window. Linux: the first terminal emulator found.
The command is always `python -m siftctx <agent> [account]` in a folder that
exists; nothing from the page is put into a shell line unquoted.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


class TerminalError(Exception):
    pass


LINUX_TERMINALS = (
    ("x-terminal-emulator", ["-e"]),
    ("gnome-terminal", ["--"]),
    ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]),
    ("kitty", []),
    ("alacritty", ["-e"]),
    ("xterm", ["-e"]),
)


def command(agent: str, name: str = "") -> list[str]:
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "pythonw.exe":
        # The login-started service runs windowless pythonw; a console needs python.exe.
        console = exe.with_name("python.exe")
        if console.exists():
            exe = console
    return [str(exe), "-m", "siftctx", agent, *([name] if name else [])]


def _script_path(agent: str, name: str) -> Path:
    """A new file per click (two quick clicks mustn't share one); old ones are cleared."""
    import tempfile
    import time

    from siftctx.store import home_dir

    folder = home_dir() / "run"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("start-*.command"):
        try:
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
        except OSError:
            pass
    fd, path = tempfile.mkstemp(
        prefix=f"start-{agent}-{name or 'normal'}-", suffix=".command", dir=folder
    )
    os.close(fd)
    return Path(path)


def open_window(agent: str, name: str, folder: Path) -> str:
    """Start the agent with that account in a new terminal window; returns a short note."""
    folder = Path(folder).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise TerminalError(f"{folder} isn't a folder on this computer.")
    argv = command(agent, name)
    if sys.platform == "darwin":
        script = _script_path(agent, name)
        title = f"{agent} {name}".strip()
        script.write_text(
            "#!/bin/sh\n"
            f"printf '\\033]0;%s\\007' {shlex.quote('siftctx ' + title)}\n"
            f"cd {shlex.quote(str(folder))} || exit 1\n"
            f"exec {shlex.join(argv)}\n",
            "utf-8",
        )
        script.chmod(0o700)
        subprocess.run(["open", str(script)], check=True, capture_output=True, timeout=15)
        return "Opened a new terminal window."
    if sys.platform == "win32":
        subprocess.Popen(
            argv, cwd=folder, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
        )
        return "Opened a new console window."
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise TerminalError(
            "Siftctx is running without a desktop session, so it can't open a window. "
            "Run the command in a terminal yourself."
        )
    for exe, flag in LINUX_TERMINALS:
        path = shutil.which(exe)
        if path:
            subprocess.Popen([path, *flag, *argv], cwd=folder, start_new_session=True)
            return f"Opened a new {exe} window."
    raise TerminalError("No terminal app found. Run the command in a terminal yourself.")
