"""Desktop notifications, told once each (usage-limit alerts, tips).

Sent by the menu-bar / tray process, which runs in the desktop session:
macOS uses `osascript`, Windows the tray icon's own notification, Linux
`notify-send`. Nothing is sent anywhere else.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

_lock = threading.Lock()
KEEP_FOR = 14 * 86400  # forget told keys after two weeks


def _path():
    from siftctx.store import home_dir

    return home_dir() / "notified.json"


def _told() -> dict[str, float]:
    try:
        data = json.loads(_path().read_text("utf-8"))
        return {k: float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def once(key: str, now: float | None = None) -> bool:
    """True the first time a key is seen (and remembers it), False after that."""
    now = time.time() if now is None else now
    with _lock:
        told = {k: t for k, t in _told().items() if now - t < KEEP_FOR}
        if key in told:
            return False
        told[key] = now
        try:
            path = _path()
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(told), "utf-8")
            tmp.replace(path)
        except OSError:
            pass
        return True


def send(title: str, body: str, icon=None) -> bool:
    """Show a desktop notification. `icon` is a pystray icon, used on Windows."""
    try:
        if icon is not None and getattr(icon, "HAS_NOTIFICATION", False):
            icon.notify(body, title)
            return True
        if sys.platform == "darwin":
            script = (
                "on run argv\n"
                "display notification (item 2 of argv) with title (item 1 of argv)\n"
                "end run"
            )
            subprocess.run(
                ["osascript", "-e", script, title, body], capture_output=True, timeout=10
            )
            return True
        if sys.platform.startswith("linux"):
            from siftctx import oscompat

            exe = oscompat.which("notify-send")
            if exe:
                subprocess.run(
                    [exe, "--app-name=Siftctx", "--", title, body], capture_output=True, timeout=10
                )
                return True
    except (OSError, subprocess.SubprocessError, NotImplementedError):
        pass
    return False


def limit_alerts(alerts: list[dict], icon=None, enabled: bool = True) -> int:
    """Notify each new usage-limit alert once; returns how many were shown."""
    from siftctx.limits import alert_text

    shown = 0
    for a in alerts:
        if enabled and once("limit:" + a["key"]):
            title, body = alert_text(a)
            shown += send(title, body, icon)
    return shown
