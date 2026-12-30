"""`siftctx mcp install|uninstall|status`: register the Siftctx MCP server with agents.

This is the permanent alternative to `siftctx wrap`'s per-launch setup, and the
only way for agents Siftctx can't wrap (Cursor, VS Code, Antigravity). It uses
each agent's own `mcp add` command where there is one, and otherwise edits the
agent's MCP JSON file (a backup is written next to it first).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from siftctx import oscompat

NAME = "siftctx"


def _server() -> tuple[str, list[str]]:
    args = ["-m", "siftctx", "mcp"]
    # Agents such as Codex start MCP servers with only a few environment
    # variables, so a custom data folder has to travel on the command line.
    if os.environ.get("SIFTCTX_HOME"):
        args += ["--home", os.environ["SIFTCTX_HOME"]]
    return sys.executable, args


@dataclass
class JsonTarget:
    path: Path
    key: str  # top-level key holding the servers
    style: str  # "mcpServers" | "vscode" | "copilot" | "opencode"

    def entry(self) -> dict:
        command, args = _server()
        if self.style == "vscode":
            return {"type": "stdio", "command": command, "args": args}
        if self.style == "copilot":
            return {"type": "local", "command": command, "args": args, "tools": ["*"]}
        if self.style == "opencode":
            return {"type": "local", "command": [command, *args], "enabled": True}
        return {"command": command, "args": args}


def _vscode_user_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Code/User"
    if sys.platform.startswith("win"):
        import os

        return Path(os.environ.get("APPDATA", Path.home())) / "Code/User"
    return Path.home() / ".config/Code/User"


# Agents with an `mcp add` command of their own.
CLI_AGENTS = {
    "claude": (
        "claude",
        lambda c, a: ["mcp", "add", "--scope", "user", NAME, "--", c, *a],
        ["mcp", "remove", "--scope", "user", NAME],
    ),
    "codex": ("codex", lambda c, a: ["mcp", "add", NAME, "--", c, *a], ["mcp", "remove", NAME]),
    "gemini": (
        "gemini",
        lambda c, a: ["mcp", "add", "--scope", "user", NAME, c, *a],
        ["mcp", "remove", "--scope", "user", NAME],
    ),
}


def json_targets() -> dict[str, JsonTarget]:
    home = Path.home()
    return {
        "cursor": JsonTarget(home / ".cursor/mcp.json", "mcpServers", "mcpServers"),
        "antigravity": JsonTarget(
            home / ".gemini/antigravity/mcp_config.json", "mcpServers", "mcpServers"
        ),
        "copilot": JsonTarget(home / ".copilot/mcp-config.json", "mcpServers", "copilot"),
        "vscode": JsonTarget(_vscode_user_dir() / "mcp.json", "servers", "vscode"),
        "opencode": JsonTarget(home / ".config/opencode/opencode.json", "mcp", "opencode"),
        "windsurf": JsonTarget(
            home / ".codeium/windsurf/mcp_config.json", "mcpServers", "mcpServers"
        ),
    }


ALL_AGENTS = sorted(
    set(CLI_AGENTS) | {"cursor", "antigravity", "copilot", "vscode", "opencode", "windsurf"}
)


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SystemExit(
            f"{path} isn't plain JSON (it may contain comments), so Siftctx won't edit it. "
            f"Add this server by hand: {json.dumps({NAME: JsonTarget(path, '', '').entry()})}"
        ) from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{path} doesn't contain a JSON object; not editing it.")
    return data


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".siftctx-backup"))
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def install(agent: str) -> str:
    command, args = _server()
    if agent in CLI_AGENTS:
        binary, add, _ = CLI_AGENTS[agent]
        exe = oscompat.which(binary)
        if not exe:
            raise SystemExit(f"'{binary}' isn't on PATH, so it can't be configured.")
        subprocess.run([exe, *CLI_AGENTS[agent][2]], capture_output=True)  # replace if present
        done = subprocess.run([exe, *add(command, args)], capture_output=True, text=True)
        if done.returncode != 0:
            raise SystemExit(
                f"{binary} mcp add failed: {done.stderr.strip() or done.stdout.strip()}"
            )
        return f"Registered with {agent} (via `{binary} mcp add`)."
    target = json_targets()[agent]
    data = _load(target.path)
    servers = data.setdefault(target.key, {})
    servers[NAME] = target.entry()
    _save(target.path, data)
    return f"Registered with {agent} in {target.path}."


def uninstall(agent: str) -> str:
    if agent in CLI_AGENTS:
        binary, _, remove = CLI_AGENTS[agent]
        exe = oscompat.which(binary)
        if not exe:
            raise SystemExit(f"'{binary}' isn't on PATH.")
        subprocess.run([exe, *remove], capture_output=True)
        return f"Removed from {agent}."
    target = json_targets()[agent]
    data = _load(target.path)
    if NAME not in data.get(target.key, {}):
        return f"Not registered with {agent}."
    del data[target.key][NAME]
    _save(target.path, data)
    return f"Removed from {agent} ({target.path})."


def status() -> dict[str, str]:
    out: dict[str, str] = {}
    for agent in ALL_AGENTS:
        if agent in CLI_AGENTS:
            binary = CLI_AGENTS[agent][0]
            exe = oscompat.which(binary)
            if not exe:
                out[agent] = "not installed"
                continue
            try:
                res = subprocess.run(
                    [exe, "mcp", "list"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env=oscompat.tool_env(),
                )
            except subprocess.TimeoutExpired:
                out[agent] = "couldn't check (timed out)"
                continue
            except OSError as exc:
                out[agent] = f"couldn't check ({exc.strerror or exc})"
                continue
            out[agent] = "registered" if NAME in res.stdout else "not registered"
        else:
            target = json_targets()[agent]
            try:
                data = _load(target.path)
            except SystemExit:
                out[agent] = f"can't read {target.path}"
                continue
            out[agent] = "registered" if NAME in data.get(target.key, {}) else "not registered"
    return out
