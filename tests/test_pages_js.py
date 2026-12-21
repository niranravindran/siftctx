"""The dashboard and popover scripts parse: a syntax error leaves the page stuck on "Loading…"."""

from __future__ import annotations

import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


class _Scripts(HTMLParser):
    """Collects the text of inline <script> elements."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[str] = []
        self._inside = False

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not dict(attrs).get("src"):
            self._inside = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self._inside = False

    def handle_data(self, data):
        if self._inside:
            self.scripts[-1] += data


@pytest.mark.skipif(NODE is None, reason="needs node")
@pytest.mark.parametrize("page", ["dashboard.html", "popover.html"])
def test_inline_scripts_parse(page, tmp_path):
    parser = _Scripts()
    parser.feed((ROOT / "siftctx" / page).read_text("utf-8"))
    assert parser.scripts
    for i, js in enumerate(parser.scripts):
        f = tmp_path / f"{i}.js"
        f.write_text(js, "utf-8")
        r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{page} script {i}: {r.stderr}"
