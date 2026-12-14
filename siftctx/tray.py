"""`siftctx tray`: a menu-bar / system-tray icon showing today's savings.

Needs the `tray` extra (pystray and Pillow). The menu shows tokens saved in the
last 24 hours and opens the dashboard.
"""

from __future__ import annotations

import threading
import time
import webbrowser

import httpx

from siftctx.pricing import money


def _icon_image():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(37, 125, 224, 255))
    # Three bars of decreasing length: "slimmed" context.
    for i, w in enumerate((40, 30, 18)):
        y = 18 + i * 11
        d.rounded_rectangle((12, y, 12 + w, y + 6), radius=3, fill=(255, 255, 255, 255))
    return img


def _compact(n: int) -> str:
    for unit, size in (("M", 1_000_000), ("K", 1_000)):
        if abs(n) >= size:
            return f"{n / size:.1f}{unit}"
    return str(n)


def run(port: int = 8787) -> None:
    try:
        import pystray
    except ImportError as exc:
        raise SystemExit(
            "The tray icon needs the 'tray' extra: pip install 'siftctx[tray]'"
        ) from exc

    state = {"label": "Siftctx: starting…"}
    url = f"http://127.0.0.1:{port}/siftctx"

    def refresh(icon):
        while icon.visible or state["label"].endswith("starting…"):
            try:
                data = httpx.get(f"{url}/api/dashboard?range=24h", timeout=2).json()
                s = data["summary"]
                state["label"] = (
                    f"Saved today: {money(s['usd_saved'])} · "
                    f"{_compact(s['tokens_saved'])} tokens ({s['percent_saved']}%)"
                )
            except (httpx.HTTPError, ValueError, KeyError):
                state["label"] = "Siftctx proxy not running"
            icon.update_menu()
            time.sleep(10)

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
