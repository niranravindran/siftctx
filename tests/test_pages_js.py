"""The dashboard and popover scripts parse: a syntax error leaves the page stuck on "Loading…"."""

from __future__ import annotations

import json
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


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_dashboard_limits_follow_the_server_rule(tmp_path):
    html = (ROOT / "siftctx/dashboard.html").read_text("utf-8")
    start = html.index("const LIMIT_CLAIMS")
    js = html[start : html.index("function limitCell")]
    js += """
    const left = (w, lim = {}) => limitView(w, lim).left;
    console.log(JSON.stringify([
      left({ key: "5h", used: 0.4 }), left({ key: "5h", used: 0.996 }),
      left({ key: "5h", used: 1 }),
      left({ key: "5h", used: 0.97 }, { status: "rejected", claim: "five_hour" }),
      left({ key: "7d", used: 0.2 }, { status: "rejected", claim: "five_hour" }),
      limitAccounts({ default_usage: { claude: {} }, accounts: [
        { agent: "codex", name: "c" }, { agent: "claude", name: "work" }] }).map((a) => a.name),
      limitAccounts({}),
      [0.4, 0.8, 1].map((used) => limitView({ key: "5h", used }, {}).level),
      [0.996, 1].map(usedPct),
      [{ status: "rejected", claim: "other" }, { status: "allowed" }, null].map(limitBlocked),
    ]));
    """
    f = tmp_path / "limits.js"
    f.write_text(js, "utf-8")
    r = subprocess.run([NODE, str(f)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [
        "60% left",
        "1% left",
        "Limit reached",
        "Limit reached",
        "80% left",
        ["Normal login", "work"],
        [],
        ["", "high", "reached"],
        [99, 100],
        [True, False, False],
    ]
    # `.full` elsewhere in the page has a margin that pushed the bar's fill out of view
    assert ".limit-bar span.reached {" in html
    assert "pctUsed = usedPct(a.used)" in html
