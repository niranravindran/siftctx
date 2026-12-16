"""`siftctx tray`: a menu-bar / system-tray icon showing today's savings.

Needs the `tray` extra (pystray and Pillow). The menu shows tokens saved in the
last 24 hours and opens the dashboard.
"""

from __future__ import annotations

import sys
import threading
import time
import webbrowser

from siftctx.pricing import money


def _icon_image():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(37, 125, 224, 255))
    # Three bars of decreasing length: sifted context.
    for i, w in enumerate((40, 30, 18)):
        y = 18 + i * 11
        d.rounded_rectangle((12, y, 12 + w, y + 6), radius=3, fill=(255, 255, 255, 255))
    return img


def _compact(n: int) -> str:
    for unit, size in (("M", 1_000_000), ("K", 1_000)):
        if abs(n) >= size:
            return f"{n / size:.1f}{unit}"
    return str(n)


LABEL = "dev.siftctx.tray"


def summary_text() -> tuple[str, str]:
    """(short text for the menu bar, longer line for the menu), from the local store."""
    from siftctx import savings
    from siftctx.store import default_store

    m = savings.overview(default_store())
    # Lead with the running total: the same figure the dashboard opens with.
    if m["usd"] >= 0.005:
        short = money(m["usd"])
    else:
        short = f"{_compact(m['tokens_saved'])} tok"
    detail = f"Saved so far (est. at API prices): {money(m['usd'])} · today {money(m['usd_today'])}"
    if m["month_estimate"] is not None:
        detail += f" · ≈{money(m['month_estimate'])}/month at this rate"
    return short, detail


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
    try:
        import pystray
    except ImportError as exc:
        raise SystemExit(
            "The menu-bar icon needs the 'tray' extra: pip install 'siftctx[tray]'"
        ) from exc

    state = {"label": "Siftctx: starting…"}
    url = f"http://127.0.0.1:{port}/siftctx"

    def refresh(icon):
        while True:
            try:
                short, state["label"] = summary_text()
            except Exception:
                short, state["label"] = "", "Siftctx: no data yet"
            label = state["label"]

            def apply(short=short, label=label):
                icon.title = f"Siftctx · {label}"
                _set_menu_bar_text(icon, short)
                icon.update_menu()

            _on_main_thread(apply)
            time.sleep(15)

    menu = pystray.Menu(
        pystray.MenuItem(lambda _item: state["label"], None, enabled=False),
        pystray.MenuItem("Open dashboard", lambda: webbrowser.open(url)),
        pystray.MenuItem("Quit", lambda icon: icon.stop()),
    )
    icon = pystray.Icon("siftctx", _icon_image(), "Siftctx", menu)

    def setup(ic):
        ic.visible = True
        threading.Thread(target=refresh, args=(ic,), daemon=True).start()

    icon.run(setup)


# ---------------------------------------------------------------- start at login


def _plist_path():
    from pathlib import Path

    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


WINDOWS_NAME = "siftctx-tray"


def install_login_item(port: int = 8787) -> str:
    """Start the menu-bar (macOS) or system-tray (Windows) icon at login, and now."""
    import subprocess
    import sys

    if sys.platform == "win32":
        from siftctx import oscompat

        try:
            import pystray  # noqa: F401
        except ImportError as exc:
            raise SystemExit(
                "The tray icon needs the 'tray' extra: pip install 'siftctx[tray]'"
            ) from exc
        args = ["tray", "--port", str(port)]
        oscompat.stop_background("tray")
        oscompat.set_login_item(WINDOWS_NAME, args)
        oscompat.start_background(args)
        return "System-tray icon starts at login, and is running now."
    if sys.platform != "darwin":
        raise SystemExit("Starting the tray at login is supported on macOS and Windows.")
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

    path = _plist_path()
    if not path.exists():
        return "Menu-bar icon wasn't set to start at login."
    subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
    path.unlink()
    return "Menu-bar icon removed from login items and stopped."
