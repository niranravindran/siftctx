"""`siftctx doctor`: check that everything Siftctx needs is in place."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from dataclasses import dataclass

import httpx

from siftctx import oscompat

OK, WARN, FAIL = "ok", "warn", "fail"
INFO = "info"  # an optional part that isn't there; not a problem


@dataclass
class Check:
    status: str
    name: str
    detail: str


# Pillow and pystray are in the base install; only older installs can lack them.
OPTIONAL = {
    "mcp": ("retrieval and memory tools for agents", "siftctx[mcp]"),
    "tiktoken": ("exact token counts (otherwise estimated)", "siftctx[tokens]"),
    "PIL": ("image compression", "reinstall siftctx"),
    "fastembed": ("semantic search over originals", "siftctx[embeddings]"),
    "llmlingua": ("model-based prose compression", "siftctx[prose]"),
    "pystray": ("tray icon", "reinstall siftctx"),
}

AGENT_BINARIES = {
    "claude": "Claude Code",
    "codex": "Codex",
    "copilot": "Copilot CLI",
    "gemini": "Gemini CLI",
    "opencode": "OpenCode",
}

UPSTREAMS = {
    "Anthropic": "https://api.anthropic.com",
    "OpenAI": "https://api.openai.com",
    "GitHub Copilot": "https://api.githubcopilot.com",
    "Gemini": "https://generativelanguage.googleapis.com",
}


def run_checks(port: int = 8787, network: bool = True, mcp: bool = False) -> list[Check]:
    from siftctx import __version__, config
    from siftctx.store import Store, home_dir

    checks: list[Check] = []
    py = sys.version_info
    checks.append(
        Check(
            OK if py >= (3, 10) else FAIL,
            "Python",
            f"{py.major}.{py.minor}.{py.micro} ({sys.executable})",
        )
    )
    checks.append(Check(OK, "Siftctx", __version__))

    try:
        home = home_dir()
        test = home / ".doctor-write-test"
        test.write_text("ok")
        test.unlink()
        Store(home / "store.db").stats()
        checks.append(Check(OK, "Data folder", str(home)))
    except Exception as exc:  # noqa: BLE001 - report anything
        checks.append(Check(FAIL, "Data folder", f"not writable: {exc}"))

    try:
        cfg = config.load()
        detail = str(cfg.path) if cfg.path and cfg.path.exists() else "none (using defaults)"
        checks.append(Check(OK, "Config", detail))
        from siftctx import rules

        checks += [Check(WARN, "Config", problem) for problem in rules.parse(cfg.rules)[1]]
    except Exception as exc:  # noqa: BLE001
        checks.append(Check(FAIL, "Config", f"can't parse: {exc}"))

    from siftctx import power

    if not power.is_on():
        checks.append(Check(WARN, "Switched off", "turn it on with `siftctx enable`"))

    for module, (what, extra) in OPTIONAL.items():
        if importlib.util.find_spec(module):
            checks.append(Check(OK, f"Optional: {module}", what))
        else:
            hint = extra if extra.startswith("reinstall") else f"install {extra}"
            checks.append(Check(WARN, f"Optional: {module}", f"missing - {what} ({hint})"))

    try:
        r = httpx.get(f"http://127.0.0.1:{port}/siftctx/health", timeout=1)
        info = r.json()
        version = info.get("version", "?")
        status = OK if version == __version__ else WARN
        extra = "" if status == OK else f" (this install is {__version__}; restart the proxy)"
        checks.append(Check(status, "Proxy", f"running on port {port}, version {version}{extra}"))
    except (httpx.HTTPError, ValueError):
        from siftctx import connect

        linked = connect.connected()
        if linked:
            # Connected agents send every request to the proxy: without it they fail.
            checks.append(
                Check(
                    FAIL,
                    "Proxy",
                    f"not running, but {', '.join(linked)} are connected to it. Start it with "
                    "`siftctx service install`, or undo with `siftctx disconnect`",
                )
            )
        else:
            checks.append(
                Check(
                    WARN,
                    "Proxy",
                    f"not running on port {port} (starts automatically with `siftctx wrap`)",
                )
            )
    from siftctx import connect as _connect

    if _connect.connected():
        checks.append(
            Check(OK, "Always on", f"{', '.join(_connect.connected())} (terminal and IDE)")
        )

    for binary, label in AGENT_BINARIES.items():
        path = oscompat.which(binary)
        if not path:
            checks.append(Check(WARN, label, "not installed"))
            continue
        try:
            out = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                env=oscompat.tool_env(),
            )
            first = (out.stdout or out.stderr).strip().splitlines()[0][:80]
        except subprocess.TimeoutExpired:
            checks.append(Check(WARN, label, f"{path} didn't answer --version"))
            continue
        except (OSError, IndexError):
            checks.append(Check(OK, label, f"installed ({path})"))
            continue
        if out.returncode != 0:
            checks.append(Check(WARN, label, f"installed but didn't start: {first}"))
        else:
            checks.append(Check(OK, label, first))

    checks.extend(editor_checks())

    if network and not os.environ.get("SIFTCTX_OFFLINE"):
        for name, url in UPSTREAMS.items():
            try:
                httpx.head(url, timeout=5)
                checks.append(Check(OK, f"Reach {name}", url))
            except httpx.HTTPError as exc:
                checks.append(Check(WARN, f"Reach {name}", f"{url}: {type(exc).__name__}"))

    if mcp:
        from siftctx.mcp_install import status

        for agent, state in status().items():
            if state == "not installed":
                continue
            checks.append(Check(OK if state == "registered" else WARN, f"MCP in {agent}", state))
    return checks


def editor_checks() -> list[Check]:
    """The Siftctx extension in each VS Code-style editor on this computer."""
    from siftctx import editors

    try:
        found = editors.status()["editors"]
    except (editors.EditorError, OSError):
        return []
    out = []
    hint = "install with `siftctx setup` or the dashboard (Settings > Editor extension)"
    manual = "no command-line launcher; install from the editor's extensions view"
    for e in found:
        name = f"Extension in {e['label']}"
        if e["state"] == "on":
            out.append(Check(OK, name, f"installed ({e['installed']})"))
        elif e["state"] == "update":
            how = hint if e["can"] else manual
            out.append(Check(WARN, name, f"{e['installed']} installed, newer bundled: {how}"))
        else:
            how = hint if e["can"] else manual
            out.append(Check(INFO, name, f"not installed (optional): {how}"))
    return out


def print_report(checks: list[Check]) -> int:
    from siftctx import ui

    marks = {OK: ui.green(ui.OK), WARN: ui.yellow(ui.WARN), FAIL: ui.red(ui.FAIL)}
    marks[INFO] = ui.dim("·")
    width = max(len(c.name) for c in checks)
    for c in checks:
        detail = c.detail if c.status not in (WARN, INFO) else ui.dim(c.detail)
        print(f" {marks[c.status]}  {c.name.ljust(width)}  {detail}")
    fails = sum(c.status == FAIL for c in checks)
    warns = sum(c.status == WARN for c in checks)
    summary = "Everything needed is in place." if not fails else f"{fails} problem(s) to fix."
    print(f"\n{ui.bold(summary)} {ui.dim(f'{warns} optional item(s) noted.')}")
    return 1 if fails else 0
