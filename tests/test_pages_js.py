"""The dashboard and popover scripts parse: a syntax error leaves the page stuck on "Loading…"."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="needs node")
@pytest.mark.parametrize("page", ["dashboard.html", "popover.html"])
def test_inline_scripts_parse(page, tmp_path):
    html = (ROOT / "siftctx" / page).read_text("utf-8")
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.S | re.I)
    assert scripts
    for i, js in enumerate(scripts):
        f = tmp_path / f"{i}.js"
        f.write_text(js, "utf-8")
        r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{page} script {i}: {r.stderr}"
