"""CI smoke test for the tray on a real Windows or Linux desktop session.

Starts the proxy and the tray as separate processes, checks both stay up,
then checks what the tray needs on this system: the number icon renders,
a browser for the details panel is found (Edge on Windows) and the panel
page loads. Run by .github/workflows/ci.yml (tray-smoke job).
"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request

PORT = 8799


def main() -> int:
    proxy = subprocess.Popen([sys.executable, "-m", "siftctx", "proxy", "--port", str(PORT)])
    tray = subprocess.Popen([sys.executable, "-m", "siftctx", "tray", "--port", str(PORT)])
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/siftctx/health", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        else:
            print("proxy didn't start")
            return 1
        time.sleep(12)  # the tray draws its icon and polls the proxy every 15 s
        if tray.poll() is not None:
            print(f"tray exited early with code {tray.returncode}")
            return 1
        print("tray running")

        from siftctx import tray as t

        img = t._icon_image(t.icon_text(6_712_000))
        assert img.size == (64, 64)
        print("icon text:", t.icon_text(6_712_000), "font:", t._font("6.7M"))
        cmd = t.panel_command(PORT)
        print("panel command:", cmd)
        if sys.platform == "win32":
            assert cmd and ("msedge" in cmd[0].lower() or "chrome" in cmd[0].lower()), cmd
            assert any(a.startswith("--window-position=") for a in cmd), cmd
        page = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/siftctx/popover", timeout=5)
        assert b"Tokens saved today" in page.read()
        print("panel page loads")
        status = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/siftctx/api/status", timeout=5)
        print("status:", status.read()[:200])
        return 0
    finally:
        for p in (tray, proxy):
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main())
