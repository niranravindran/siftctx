"""`siftctx connect` / `siftctx disconnect`: route agents through Siftctx all the time.

`siftctx wrap` affects one launch. `connect` changes the agent's own settings
so every session uses the proxy: in the terminal and in the IDE. The
Claude Code extension for VS Code and JetBrains reads ~/.claude/settings.json,
and the Codex IDE extension reads ~/.codex/config.toml.

Because the agent then depends on the proxy, `connect` also installs the
background service, and `siftctx doctor` warns if it isn't running.
Every change is recorded in ~/.siftctx/connected.json so `disconnect` can put
back exactly what was there before. A backup of each file is kept too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

from siftctx import service
from siftctx.store import home_dir

AGENTS = ("claude", "codex")
CODEX_START = "# >>> siftctx (added by `siftctx connect`; remove with `siftctx disconnect`) >>>"
CODEX_END = "# <<< siftctx <<<"
CODEX_TOP = "  # siftctx connect"


def _state_path() -> Path:
    return home_dir() / "connected.json"


def _state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    _state_path().write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _backup(path: Path) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".siftctx-backup"))


def claude_settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(base) / "settings.json" if base else Path.home() / ".claude" / "settings.json"


def codex_config_path() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"


# ---------------------------------------------------------------- Claude Code


def connect_claude(port: int, path: Path | None = None) -> str:
    path = path or claude_settings_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise SystemExit(f"{path} doesn't contain a JSON object; not editing it.")
    env = data.setdefault("env", {})
    url = f"http://127.0.0.1:{port}"
    current = env.get("ANTHROPIC_BASE_URL")
    if current and current != url:
        raise SystemExit(
            f"Claude Code already sends requests to {current} (env.ANTHROPIC_BASE_URL in "
            f"{path}). Siftctx won't replace it. To chain them, set "
            f"SIFTCTX_ANTHROPIC_UPSTREAM={current} for the service, then remove that entry."
        )
    # Record what we change, and its previous value, so disconnect can undo it.
    changes: dict[str, object] = {}

    def put(container: dict, key: str, value, record: str) -> None:
        if key not in container:
            changes[record] = None  # didn't exist before
            container[key] = value

    put(env, "ANTHROPIC_BASE_URL", url, "env.ANTHROPIC_BASE_URL")
    put(data, "bashOutputMaxChars", 128000, "bashOutputMaxChars")
    if "statusLine" not in data:
        put(
            data,
            "statusLine",
            {"type": "command", "command": f"{sys.executable} -m siftctx statusline --today"},
            "statusLine",
        )
    if not changes:
        return f"Claude Code was already connected ({path})."
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    state = _state()
    state["claude"] = {"path": str(path), "added": sorted(changes), "port": port}
    _save_state(state)
    return f"Claude Code (terminal and IDE extension) now uses Siftctx ({path})."


def _still_ours(key: str, value, port: int | None) -> bool:
    """Whether a setting still has the value `connect` gave it, not one set since."""
    if key == "env.ANTHROPIC_BASE_URL":
        start = "http://127.0.0.1:"
        return value == f"{start}{port}" if port else str(value).startswith(start)
    if key == "bashOutputMaxChars":
        return value == 128000
    return "siftctx" in json.dumps(value)  # statusLine


def disconnect_claude() -> str:
    state = _state()
    entry = state.pop("claude", None)
    if not entry:
        return "Claude Code wasn't connected."
    path = Path(entry["path"])
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in entry["added"]:
            holder = (data.get("env") or {}) if key.startswith("env.") else data
            name = key.removeprefix("env.")
            if name in holder and _still_ours(key, holder[name], entry.get("port")):
                del holder[name]
        if data.get("env") == {}:
            data.pop("env")
        _backup(path)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _save_state(state)
    return f"Claude Code no longer uses Siftctx ({path})."


def _statusline_command() -> str:
    from siftctx.oscompat import quote_command

    return quote_command([sys.executable, "-m", "siftctx", "statusline"])


def install_statusline() -> str:
    """Add only the status line to Claude Code (no traffic routing)."""
    path = claude_settings_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    existing = data.get("statusLine")
    if existing and "siftctx" not in json.dumps(existing):
        raise SystemExit(
            f"Claude Code already has a status line in {path}; Siftctx won't replace it. "
            "Add `siftctx statusline --today` to your own status line command instead."
        )
    _backup(path)
    data["statusLine"] = {"type": "command", "command": _statusline_command()}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"Claude Code's status bar now shows Siftctx savings ({path}). New sessions pick it up."


def uninstall_statusline() -> str:
    path = claude_settings_path()
    if not path.exists():
        return "No Siftctx status line found."
    data = json.loads(path.read_text(encoding="utf-8"))
    if "siftctx" not in json.dumps(data.get("statusLine", "")):
        return "No Siftctx status line found."
    _backup(path)
    data.pop("statusLine")
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    state = _state()
    if "claude" in state and "statusLine" in state["claude"].get("added", []):
        state["claude"]["added"].remove("statusLine")
        _save_state(state)
    return f"Removed the Siftctx status line from {path}."


# ---------------------------------------------------------------- Codex


def _codex_block(port: int) -> str:
    from siftctx.wrap import CODEX_TOOL_OUTPUT_LIMIT

    return "\n".join(
        [
            CODEX_START,
            "[model_providers.siftctx]",
            'name = "Siftctx"',
            f'base_url = "http://127.0.0.1:{port}/v1"',
            'wire_api = "responses"',
            "requires_openai_auth = true",
            CODEX_END,
            "",
        ]
    ), [
        f'model_provider = "siftctx"{CODEX_TOP}',
        f"tool_output_token_limit = {CODEX_TOOL_OUTPUT_LIMIT}{CODEX_TOP}",
    ]


def _top_level_keys(text: str) -> set[str]:
    keys = set()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            break  # first table: top-level keys are over
        m = re.match(r"([A-Za-z0-9_\-]+)\s*=", stripped)
        if m:
            keys.add(m.group(1))
    return keys


def connect_codex(port: int, path: Path | None = None) -> str:
    path = path or codex_config_path()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if CODEX_START in text:
        return f"Codex was already connected ({path})."
    top = _top_level_keys(text)
    if "model_provider" in top:
        raise SystemExit(
            f"Codex already chooses a model_provider in {path}; Siftctx won't replace it. "
            "Use `siftctx wrap codex` instead, or remove that line and run connect again."
        )
    block, top_lines = _codex_block(port)
    top_lines = [ln for ln in top_lines if ln.split(" ")[0] not in top]
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Top-level keys must come before the first [table].
    new = "\n".join(top_lines) + "\n" + text
    if not new.endswith("\n"):
        new += "\n"
    path.write_text(new + "\n" + block, encoding="utf-8")
    state = _state()
    state["codex"] = {"path": str(path), "port": port}
    _save_state(state)
    return f"Codex (terminal and IDE extension) now uses Siftctx ({path})."


def remove_codex_changes(text: str) -> str:
    lines = [ln for ln in text.splitlines() if not ln.endswith(CODEX_TOP)]
    out, skipping = [], False
    for ln in lines:
        if ln == CODEX_START:
            skipping = True
            continue
        if skipping and ln == CODEX_END:
            skipping = False
            continue
        if not skipping:
            out.append(ln)
    return "\n".join(out).rstrip("\n") + "\n" if any(s.strip() for s in out) else ""


def disconnect_codex() -> str:
    state = _state()
    entry = state.pop("codex", None)
    path = Path(entry["path"]) if entry else codex_config_path()
    if entry and not path.exists():
        _save_state(state)
        return f"Codex no longer uses Siftctx ({path} is gone)."
    if not path.exists() or (CODEX_START not in path.read_text(encoding="utf-8") and not entry):
        return "Codex wasn't connected."
    _backup(path)
    path.write_text(remove_codex_changes(path.read_text(encoding="utf-8")), encoding="utf-8")
    _save_state(state)
    return f"Codex no longer uses Siftctx ({path})."


# ---------------------------------------------------------------- entry points


def connected() -> list[str]:
    return sorted(_state())


def connect(
    agents: list[str],
    port: int = 8787,
    install_service: bool = True,
    paths: dict[str, Path] | None = None,
) -> list[str]:
    from siftctx import power

    messages = []
    if not power.is_on():  # connecting means you want it used
        power.set_flag(True)
        messages.append("Siftctx is on again.")
    if install_service:
        messages.append(service.install(port))
    for agent in agents:
        fn = {"claude": connect_claude, "codex": connect_codex}[agent]
        messages.append(fn(port, (paths or {}).get(agent)))
        power.forget(agent)
    return messages


def disconnect(agents: list[str] | None = None, remove_service: bool = True) -> list[str]:
    from siftctx import power

    agents = agents or list(AGENTS)
    messages = []
    for agent in agents:
        fn = {"claude": disconnect_claude, "codex": disconnect_codex}[agent]
        messages.append(fn())
        power.forget(agent)  # disconnected on purpose: `enable` leaves it alone
    if remove_service and not connected():
        messages.append(service.uninstall())
    return messages
