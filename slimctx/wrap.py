"""`slimctx wrap <agent>`: run a coding agent through the local proxy.

Nothing in the agent's own config files is changed: the proxy address and the
retrieval MCP server are passed as environment variables and command-line
options for that one launch only.

One proxy is shared by every wrapped session. It is started by the first
`slimctx wrap` and stopped when the last wrapped session exits. A proxy you
started yourself with `slimctx proxy` is never stopped by a wrapper.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from slimctx.store import home_dir

# ---------------------------------------------------------------- shared proxy


def proxy_healthy(port: int) -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/slimctx/health", timeout=0.5)
        return r.status_code == 200 and r.json().get("service") == "slimctx"
    except (httpx.HTTPError, ValueError):
        return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _sessions_dir() -> Path:
    path = home_dir() / "sessions"
    path.mkdir(exist_ok=True)
    return path


def _pidfile(port: int) -> Path:
    return home_dir() / f"proxy-{port}.pid"


def ensure_proxy(port: int) -> None:
    """Make sure a proxy is answering on `port`, starting a managed one if needed."""
    if proxy_healthy(port):
        return
    log = open(home_dir() / "proxy.log", "ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "slimctx", "proxy", "--port", str(port)],
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        start_new_session=True,  # keeps running if this terminal gets Ctrl-C
    )
    _pidfile(port).write_text(str(proc.pid))
    for _ in range(150):
        if proxy_healthy(port):
            return
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    proc.terminate()
    _pidfile(port).unlink(missing_ok=True)
    raise SystemExit(f"slimctx proxy did not start; see {home_dir() / 'proxy.log'}")


def _register(port: int) -> Path:
    marker = _sessions_dir() / f"{port}-{os.getpid()}"
    marker.write_text(str(os.getpid()))
    return marker


def _release(port: int, marker: Path) -> None:
    marker.unlink(missing_ok=True)
    live = 0
    for other in _sessions_dir().glob(f"{port}-*"):
        try:
            pid = int(other.read_text())
        except ValueError:
            pid = -1
        if _pid_alive(pid):
            live += 1
        else:
            other.unlink(missing_ok=True)
    pidfile = _pidfile(port)
    if live or not pidfile.exists():
        return
    try:
        os.kill(int(pidfile.read_text()), signal.SIGTERM)
    except (ValueError, ProcessLookupError):
        pass
    pidfile.unlink(missing_ok=True)


def _mcp_available() -> bool:
    return importlib.util.find_spec("mcp") is not None


def _mcp_command() -> tuple[str, list[str]]:
    return sys.executable, ["-m", "slimctx", "mcp"]


def run_agent(port: int, cmd: list[str], env: dict[str, str], label: str) -> int:
    ensure_proxy(port)
    marker = _register(port)
    print(
        f"slimctx: {label} -> proxy on port {port} (dashboard: http://127.0.0.1:{port}/slimctx)",
        file=sys.stderr,
    )
    if not _mcp_available():
        print("slimctx: 'mcp' not installed, so retrieval of originals is off.", file=sys.stderr)

    # Turn SIGTERM/SIGHUP (terminal closed, `kill`) into a normal exit so the
    # finally block runs and a managed proxy isn't left behind.
    def _exit(signum, _frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _exit)
    try:
        return subprocess.call(cmd, env=env)
    except KeyboardInterrupt:
        return 130
    finally:
        _release(port, marker)


def _require(binary: str, hint: str) -> str:
    path = shutil.which(binary)
    if not path:
        raise SystemExit(f"'{binary}' was not found on PATH. {hint}")
    return path


# ---------------------------------------------------------------- Claude Code


def claude_command(port: int, extra: list[str]) -> tuple[list[str], dict[str, str]]:
    cmd = [_require("claude", "Install Claude Code: https://claude.com/claude-code")]
    if _mcp_available():
        path = home_dir() / "mcp-claude.json"
        command, args = _mcp_command()
        path.write_text(
            json.dumps({"mcpServers": {"slimctx": {"command": command, "args": args}}}, indent=2)
        )
        cmd += ["--mcp-config", str(path)]
    env = dict(os.environ, ANTHROPIC_BASE_URL=f"http://127.0.0.1:{port}")
    return cmd + extra, env


# ---------------------------------------------------------------- Codex


CODEX_TOOL_OUTPUT_LIMIT = int(os.environ.get("SLIMCTX_CODEX_TOOL_OUTPUT_LIMIT", "40000"))


def _toml_str(value: str) -> str:
    return json.dumps(value)  # a JSON string is a valid TOML basic string


def codex_command(port: int, extra: list[str]) -> tuple[list[str], dict[str, str]]:
    """Codex reads `-c key=value` overrides (TOML values) for one launch.

    We add a provider that points at the proxy and select it. With
    `requires_openai_auth`, Codex keeps using your own login (ChatGPT or API key
    from `codex login`); the proxy sends ChatGPT-signed-in traffic to the ChatGPT
    Codex backend and API-key traffic to api.openai.com.
    """
    cmd = [_require("codex", "Install Codex: npm install -g @openai/codex")]
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    base = _toml_str(f"http://127.0.0.1:{port}/v1")
    if (codex_home / "auth.json").exists() or not os.environ.get("OPENAI_API_KEY"):
        auth = "requires_openai_auth=true"
    else:
        auth = 'env_key="OPENAI_API_KEY"'
    provider = f'{{name="Slimctx",base_url={base},wire_api="responses",{auth}}}'
    cmd += ["-c", f"model_providers.slimctx={provider}", "-c", 'model_provider="slimctx"']
    # Codex cuts long tool output to its first and last lines before sending,
    # which drops errors in the middle. Let the full output through so the proxy
    # can keep the important lines (and store the rest for retrieval).
    cmd += ["-c", f"tool_output_token_limit={CODEX_TOOL_OUTPUT_LIMIT}"]
    if _mcp_available():
        command, args = _mcp_command()
        server = f"{{command={_toml_str(command)},args={json.dumps(args)}}}"
        cmd += ["-c", f"mcp_servers.slimctx={server}"]
    return cmd + extra, dict(os.environ)


# ---------------------------------------------------------------- Copilot CLI

COPILOT_BYOK_VARS = (
    "COPILOT_PROVIDER_BASE_URL",
    "COPILOT_PROVIDER_TYPE",
    "COPILOT_PROVIDER_API_KEY",
    "COPILOT_PROVIDER_BEARER_TOKEN",
    "COPILOT_PROVIDER_WIRE_API",
)


def copilot_command(port: int, extra: list[str]) -> tuple[list[str], dict[str, str]]:
    """Copilot CLI reads COPILOT_API_URL as the base for its own hosted API.

    It keeps using your GitHub sign-in and Copilot seat; the proxy forwards to
    https://api.githubcopilot.com (override with SLIMCTX_COPILOT_UPSTREAM, e.g.
    for an Enterprise or data-residency host).
    """
    cmd = [_require("copilot", "Install GitHub Copilot CLI: npm install -g @github/copilot")]
    if _mcp_available():
        path = home_dir() / "mcp-copilot.json"
        command, args = _mcp_command()
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "slimctx": {
                            "type": "local",
                            "command": command,
                            "args": args,
                            "tools": ["*"],
                        }
                    }
                },
                indent=2,
            )
        )
        cmd += ["--additional-mcp-config", f"@{path}"]
    env = {k: v for k, v in os.environ.items() if k not in COPILOT_BYOK_VARS}
    env["COPILOT_API_URL"] = f"http://127.0.0.1:{port}/copilot"
    return cmd + extra, env


AGENTS = {
    "claude": ("Claude Code", claude_command),
    "codex": ("Codex", codex_command),
    "copilot": ("Copilot CLI", copilot_command),
}


def wrap(agent: str, port: int, extra: list[str]) -> int:
    label, build = AGENTS[agent]
    cmd, env = build(port, extra)
    return run_agent(port, cmd, env, label)
