"""`siftctx tray`: a menu-bar / system-tray icon showing today's savings.

pystray and Pillow come with the base install but are imported only here, when
the tray starts, so the proxy never needs a display. On macOS the menu bar shows
"6.7M tokens" and a click opens a details popover (tray_mac.py). On Windows the
tray icon itself shows today's figure (like a battery percentage), its tooltip
has the details, a click opens the same details panel in a small window, and
right-click has a menu.

On Linux a pip/uv install has no PyGObject, so pystray uses its plain X11
backend (`_xorg`): the icon shows today's figure and a click opens the details
panel, but there is no menu and no pystray notifications. Usage-limit alerts go
through `notify-send` if it's installed; quit with `siftctx tray --uninstall`.
Plain GNOME shows the icon only with the AppIndicator extension.
"""

from __future__ import annotations

import sys
import threading
import time
import webbrowser

from siftctx.pricing import money


def _icon_image(text: str = ""):
    """The tray icon: the Siftctx mark, or today's figure ("6.7M") drawn large."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(37, 125, 224, 255))
    if text:
        font = _font(text)
        if font is not None:
            box = d.textbbox((0, 0), text, font=font)
            x = (64 - (box[2] - box[0])) / 2 - box[0]
            y = (64 - (box[3] - box[1])) / 2 - box[1]
            d.text((x, y), text, font=font, fill=(255, 255, 255, 255))
            return img
    # Three bars of decreasing length: sifted context.
    for i, w in enumerate((40, 30, 18)):
        y = 18 + i * 11
        d.rounded_rectangle((12, y, 12 + w, y + 6), radius=3, fill=(255, 255, 255, 255))
    return img


_FONTS = (
    "segoeuib.ttf",  # Windows
    "arialbd.ttf",
    "DejaVuSans-Bold.ttf",  # most Linux desktops
    "LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)


def _font(text: str):
    """The largest bold font that fits the text across the icon."""
    from PIL import ImageFont

    for size in (40, 36, 32, 28, 26, 24, 22, 20):
        for name in _FONTS:
            try:
                font = ImageFont.truetype(name, size)
            except OSError:
                continue
            left, _top, right, _bottom = font.getbbox(text)
            if right - left <= 58:
                return font
            break  # this font is too wide at this size; try smaller
    try:
        return ImageFont.load_default(size=22)
    except TypeError:  # Pillow < 10.1
        return None


def icon_text(n: int) -> str:
    """Today's figure, short enough for a 16-pixel tray icon: 950, 12K, 6.7M."""
    n = max(int(n), 0)
    if n < 1000:
        return str(n)
    for unit, size in (("K", 1_000), ("M", 1_000_000), ("B", 1_000_000_000)):
        v = n / size
        if round(v) < 1000 or unit == "B":
            return f"{v:.1f}{unit}" if round(v, 1) < 10 else f"{round(v)}{unit}"
    return str(n)


def _compact(n: int) -> str:
    for unit, size in (("M", 1_000_000), ("K", 1_000)):
        if abs(n) >= size:
            return f"{n / size:.1f}{unit}"
    return str(n)


LABEL = "dev.siftctx.tray"

# Older installs had the tray dependencies in an optional extra.
MISSING = "The tray icon needs pystray, which this install is missing; reinstall siftctx."


_LAST = {"today": 0}  # today's tokens from the last summary_text()


def summary_text() -> tuple[str, list[str]]:
    """(short text for the menu bar, lines for the menu), from the local store."""
    from siftctx import savings
    from siftctx.store import default_store

    m = savings.overview(default_store())
    _LAST["today"] = m["tokens_saved_today"]
    # Lead with tokens saved today: the same figure the popover opens with.
    short = f"{_compact(m['tokens_saved_today'])} tokens"
    lines = [
        f"Tokens saved today: {_compact(m['tokens_saved_today'])}",
        f"Tokens saved, all time: {_compact(m['tokens_saved'])}",
        f"≈ {money(m['usd_today'])} today · {money(m['usd'])} so far (est. at API prices)",
    ]
    if m["month_estimate"] is not None:
        lines.append(f"At this rate: ≈{money(m['month_estimate'])} a month")
    return short, lines


def _on_main_thread(fn) -> None:
    """Run fn on the UI thread. macOS ends the app if the menu bar is touched elsewhere."""
    if sys.platform != "darwin":
        fn()
        return
    from AppKit import NSOperationQueue

    def safe():
        try:
            fn()
        except Exception:
            pass

    NSOperationQueue.mainQueue().addOperationWithBlock_(safe)


def _set_menu_bar_text(icon, text: str) -> None:
    """On macOS, show text next to the icon in the menu bar (best effort)."""
    item = getattr(icon, "_status_item", None)
    if item is not None:
        item.button().setTitle_(" " + text)


def run(port: int = 8787) -> None:
    if sys.platform == "darwin":
        from siftctx import tray_mac

        if tray_mac.available():
            tray_mac.run(port)
            return
    try:
        import pystray
    except ImportError as exc:
        raise SystemExit(MISSING) from exc

    # The summary lines are clickable (they open the details): a disabled menu
    # item is drawn in faint grey on macOS and is hard to read.
    state = {"lines": ["Siftctx: starting…"], "text": None}
    url = f"http://127.0.0.1:{port}/siftctx"

    def refresh(icon):
        while True:
            try:
                short, state["lines"] = summary_text()
                number = icon_text(int(_LAST["today"]))
            except Exception:
                short, state["lines"], number = "", ["Siftctx: no data yet"], ""
            # Windows shows at most 127 characters in a tray tooltip.
            label = ("Siftctx · " + " · ".join(state["lines"]))[:127]

            def apply(short=short, label=label, number=number):
                icon.title = label
                if sys.platform != "darwin" and number != state["text"]:
                    state["text"] = number
                    icon.icon = _icon_image(number)
                _set_menu_bar_text(icon, short)
                icon.update_menu()

            _on_main_thread(apply)
            check_alerts(port, icon)
            time.sleep(15)

    def open_dashboard():
        webbrowser.open(url)

    def details():
        open_panel(port)

    def line(i):
        return pystray.MenuItem(
            lambda _item: state["lines"][i] if i < len(state["lines"]) else "",
            details,
            visible=lambda _item: i < len(state["lines"]),
        )

    menu = pystray.Menu(
        # default: what a left click does on Windows (and a double click elsewhere).
        pystray.MenuItem("Show details", details, default=True),
        line(0),
        line(1),
        line(2),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open dashboard", open_dashboard),
        pystray.MenuItem("Quit", lambda icon: icon.stop()),
    )
    icon = pystray.Icon("siftctx", _icon_image(), "Siftctx", menu)

    def setup(ic):
        ic.visible = True
        threading.Thread(target=refresh, args=(ic,), daemon=True).start()
        if sys.platform == "win32":
            threading.Thread(target=_windows_tip, args=(ic,), daemon=True).start()

    icon.run(setup)


def _windows_tip(icon) -> None:
    """Once: Windows 11 hides new tray icons under the ^ arrow."""
    from siftctx import notify

    time.sleep(5)
    if notify.once("tip:windows-tray"):
        notify.send(
            "Siftctx is in the system tray",
            "To keep it visible: Settings → Personalization → Taskbar → Other system "
            "tray icons → Siftctx: On. Or drag it from the ^ menu onto the taskbar.",
            icon,
        )


def check_alerts(port: int, icon=None) -> int:
    """Ask the proxy for usage-limit alerts and notify each new one once."""
    import httpx

    from siftctx import notify

    try:
        data = httpx.get(f"http://127.0.0.1:{port}/siftctx/api/status", timeout=3).json()
    except Exception:
        return 0
    return notify.limit_alerts(
        data.get("alerts") or [], icon, enabled=data.get("notify_limits", True)
    )


# ---------------------------------------------------------------- details panel

PANEL_W, PANEL_H = 380, 600


def _work_area() -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) of the desktop without the taskbar, on Windows."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        return None


def _app_browser() -> str | None:
    """A Chromium-based browser that can open a page as a small app window."""
    import os

    from siftctx import oscompat

    names = ["msedge", "chrome", "google-chrome", "chromium", "chromium-browser", "brave"]
    for name in names:
        found = oscompat.which(name)
        if found:
            return found
    if sys.platform == "win32":  # Edge ships with Windows 10 and 11
        for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(var)
            for rel in (
                r"Microsoft\Edge\Application\msedge.exe",
                r"Google\Chrome\Application\chrome.exe",
            ):
                if base and os.path.exists(os.path.join(base, rel)):
                    return os.path.join(base, rel)
    return None


def panel_command(port: int) -> list[str] | None:
    """How to open the details panel as a small window next to the tray."""
    browser = _app_browser()
    if not browser:
        return None
    cmd = [
        browser,
        f"--app=http://127.0.0.1:{port}/siftctx/popover",
        f"--window-size={PANEL_W},{PANEL_H}",
    ]
    area = _work_area()
    if area:
        cmd.append(f"--window-position={area[2] - PANEL_W - 12},{area[3] - PANEL_H - 12}")
    return cmd


def open_panel(port: int) -> None:
    """The same details as the macOS popover, in a small window (or the browser)."""
    import subprocess

    cmd = panel_command(port)
    if cmd:
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(f"http://127.0.0.1:{port}/siftctx/popover")


# ---------------------------------------------------------------- start at login


def _plist_path():
    from pathlib import Path

    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


WINDOWS_NAME = "siftctx-tray"


def install_login_item(port: int = 8787) -> str:
    """Start the menu-bar (macOS) or system-tray (Windows, Linux) icon at login, and now."""
    import subprocess
    import sys

    if sys.platform == "win32":
        from siftctx import oscompat

        # Checked without importing: this can run inside the proxy (dashboard Settings).
        if not pystray_installed():
            raise SystemExit(MISSING)
        args = ["tray", "--port", str(port)]
        oscompat.stop_background("tray")
        oscompat.set_login_item(WINDOWS_NAME, args)
        oscompat.start_background(args)
        return "System-tray icon starts at login, and is running now."
    if sys.platform.startswith("linux"):
        return _install_autostart(port)
    if sys.platform != "darwin":
        raise SystemExit("Starting the tray at login is supported on macOS, Windows and Linux.")
    from siftctx.store import home_dir

    log = home_dir() / "tray.log"
    args = "".join(
        f"<string>{a}</string>"
        for a in [sys.executable, "-m", "siftctx", "tray", "--port", str(port)]
    )
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>{args}</array>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict></plist>
"""
    path = _plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
    path.write_text(plist)
    subprocess.run(["launchctl", "load", str(path)], capture_output=True, check=True)
    return f"Menu-bar icon starts at login ({path})."


def uninstall_login_item() -> str:
    import subprocess
    import sys

    if sys.platform == "win32":
        from siftctx import oscompat

        removed = oscompat.remove_login_item(WINDOWS_NAME)
        stopped = oscompat.stop_background("tray")
        if not (removed or stopped):
            return "System-tray icon wasn't set to start at login."
        return "System-tray icon removed from login and stopped."
    if sys.platform.startswith("linux"):
        from siftctx import oscompat

        path = _autostart_path()
        existed = path.exists()
        path.unlink(missing_ok=True)
        stopped = oscompat.stop_background("tray")
        if not (existed or stopped):
            return "System-tray icon wasn't set to start at login."
        return "System-tray icon removed from login and stopped."

    path = _plist_path()
    if not path.exists():
        return "Menu-bar icon wasn't set to start at login."
    subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
    path.unlink()
    return "Menu-bar icon removed from login items and stopped."


def login_item_installed() -> bool:
    """Whether the tray is set to start at login on this system."""
    if sys.platform == "win32":
        from siftctx import oscompat

        return bool(oscompat.login_item(WINDOWS_NAME))
    if sys.platform == "darwin":
        return _plist_path().exists()
    if sys.platform.startswith("linux"):
        return _autostart_path().exists()
    return False


def pystray_installed() -> bool:
    """Without importing it: on Linux the import connects to the display."""
    import importlib.util

    if "pystray" in sys.modules:
        return sys.modules["pystray"] is not None
    return importlib.util.find_spec("pystray") is not None


def desktop_session() -> bool:
    """Whether a tray icon can be shown here: macOS and Windows, or Linux with a
    display. Never in CI, over SSH, in a container or in WSL, where nobody would
    see it (WSLg sets DISPLAY, but its tray icons don't reach the Windows taskbar)."""
    import os

    if any(os.environ.get(v) for v in ("CI", "SSH_CONNECTION", "SSH_TTY")):
        return False
    if sys.platform in ("darwin", "win32"):
        return True
    if not sys.platform.startswith("linux") or _in_container() or _in_wsl():
        return False
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _in_container() -> bool:
    import os
    from pathlib import Path

    if os.environ.get("container"):  # set by systemd-nspawn, Podman, Flatpak
        return True
    return any(Path(p).exists() for p in ("/.dockerenv", "/run/.containerenv"))


def _in_wsl() -> bool:
    import os

    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    return "microsoft" in _proc_version().lower()


def _proc_version() -> str:
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


# ---------------------------------------------------------------- Linux autostart


def _autostart_path():
    import os
    from pathlib import Path

    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / "siftctx-tray.desktop"


def _desktop_exec(args: list[str]) -> str:
    """An Exec= line: arguments with special characters double-quoted, as the
    Desktop Entry spec asks, and % doubled."""
    out = []
    for a in args:
        a = a.replace("%", "%%")
        if any(c in a for c in " \t\n\"'\\><~|&;$*?#()`"):
            a = '"' + "".join("\\" + c if c in '"`$\\' else c for c in a) + '"'
            # The file's own string escaping is undone before the quoting.
            a = a.replace("\\", "\\\\")
        out.append(a)
    return " ".join(out)


def _install_autostart(port: int) -> str:
    """Linux: start the tray when the desktop session starts (XDG autostart), and now."""
    from siftctx import oscompat

    # Checked without importing: on Linux the import connects to the display, and
    # this can run inside the proxy (dashboard Settings).
    if not pystray_installed():
        raise SystemExit(MISSING)
    args = ["tray", "--port", str(port)]
    path = _autostart_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Siftctx\n"
        "Comment=Tokens saved by Siftctx\n"
        f"Exec={_desktop_exec(oscompat.login_command(args))}\n"
        "Terminal=false\n"
        "NoDisplay=true\n"
        "X-GNOME-Autostart-enabled=true\n",
        encoding="utf-8",
    )
    oscompat.stop_background("tray")
    if not desktop_session():
        return f"System-tray icon starts at your next desktop login ({path})."
    oscompat.start_background(args)
    return f"System-tray icon starts at login ({path}), and is running now."
