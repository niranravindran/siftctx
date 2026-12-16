"""`siftctx service install|uninstall|status`: keep the proxy running in the background.

macOS uses a launchd user agent, Linux a systemd user service, Windows a value
under the per-user Run key (no admin rights needed). A proxy started this way
is shared by every `siftctx wrap` session and is never stopped by one.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from siftctx.store import home_dir

LABEL = "dev.siftctx.proxy"
WINDOWS_NAME = "siftctx-proxy"


def _launchd_path() -> Path:
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _systemd_path() -> Path:
    return Path.home() / ".config/systemd/user/siftctx.service"


def _command(port: int) -> list[str]:
    return [sys.executable, "-m", "siftctx", "proxy", "--port", str(port)]


def launchd_plist(port: int) -> str:
    args = "\n".join(f"    <string>{a}</string>" for a in _command(port))
    log = home_dir() / "proxy.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
"""


def systemd_unit(port: int) -> str:
    cmd = " ".join(_command(port))
    return f"""[Unit]
Description=Siftctx context-compression proxy
After=network-online.target

[Service]
ExecStart={cmd}
Restart=on-failure

[Install]
WantedBy=default.target
"""


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=False, capture_output=True)


def install(port: int = 8787) -> str:
    if sys.platform == "darwin":
        path = _launchd_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _run(["launchctl", "unload", str(path)])
        path.write_text(launchd_plist(port))
        _run(["launchctl", "load", "-w", str(path)])
        return f"Installed and started ({path})."
    if sys.platform.startswith("linux"):
        if not shutil.which("systemctl"):
            raise SystemExit("systemd isn't available; run `siftctx proxy` some other way.")
        path = _systemd_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(systemd_unit(port))
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", "--now", "siftctx.service"])
        return f"Installed and started ({path})."
    if sys.platform == "win32":
        from siftctx import oscompat, wrap

        args = ["proxy", "--port", str(port)]
        oscompat.stop_background("proxy")  # an earlier install, maybe on another port
        oscompat.set_login_item(WINDOWS_NAME, args)
        managed = wrap._pidfile(port)
        if wrap.proxy_healthy(port) and managed.exists():
            # A `siftctx wrap` session started this proxy and would stop it when the
            # last one exits. Adopt it so it keeps running.
            try:
                oscompat.record_pid("proxy", int(managed.read_text()))
            except ValueError:
                pass
            managed.unlink(missing_ok=True)
        elif not wrap.proxy_healthy(port):
            oscompat.start_background(args)
        return (
            "Starts at login and is running now "
            f"(HKCU\\{oscompat.RUN_KEY}\\{WINDOWS_NAME}; log: {home_dir() / 'proxy.log'})."
        )
    raise SystemExit("Background service install supports macOS, Linux and Windows.")


def uninstall() -> str:
    if sys.platform == "darwin":
        path = _launchd_path()
        if not path.exists():
            return "Not installed."
        _run(["launchctl", "unload", "-w", str(path)])
        path.unlink()
        return "Stopped and removed."
    if sys.platform.startswith("linux"):
        path = _systemd_path()
        if not path.exists():
            return "Not installed."
        _run(["systemctl", "--user", "disable", "--now", "siftctx.service"])
        path.unlink()
        _run(["systemctl", "--user", "daemon-reload"])
        return "Stopped and removed."
    if sys.platform == "win32":
        from siftctx import oscompat

        removed = oscompat.remove_login_item(WINDOWS_NAME)
        stopped = oscompat.stop_background("proxy")
        return "Stopped and removed." if removed or stopped else "Not installed."
    return "Not supported on this platform."


def status() -> str:
    if sys.platform == "win32":
        from siftctx import oscompat

        line = oscompat.login_item(WINDOWS_NAME)
        return f"installed (starts at login: {line})" if line else "not installed"
    path = _launchd_path() if sys.platform == "darwin" else _systemd_path()
    return f"installed ({path})" if path.exists() else "not installed"
