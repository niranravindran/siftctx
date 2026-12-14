"""`siftctx service install|uninstall|status`: keep the proxy running in the background.

macOS uses a launchd user agent, Linux a systemd user service. A proxy started
this way is shared by every `siftctx wrap` session and is never stopped by one.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from siftctx.store import home_dir

LABEL = "dev.siftctx.proxy"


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
    raise SystemExit("Background service install supports macOS and Linux.")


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
    return "Not supported on this platform."


def status() -> str:
    path = _launchd_path() if sys.platform == "darwin" else _systemd_path()
    return f"installed ({path})" if path.exists() else "not installed"
