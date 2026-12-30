"""`siftctx wrap <agent>`: run a coding agent through the local proxy.

Nothing in the agent's own config files is changed: the proxy address and the
retrieval MCP server are passed as environment variables and command-line
options for that one launch only.

One proxy is shared by every wrapped session. It is started by the first
`siftctx wrap` and stopped when the last wrapped session exits. A proxy you
started yourself with `siftctx proxy` is never stopped by a wrapper.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from siftctx.oscompat import quote_command
from siftctx.store import home_dir

# ---------------------------------------------------------------- shared proxy


def proxy_healthy(port: int) -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/siftctx/health", timeout=0.5)
        return r.status_code == 200 and r.json().get("service") == "siftctx"
    except (httpx.HTTPError, ValueError):
        return False


WINDOWS = sys.platform == "win32"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if WINDOWS:
        # Never os.kill(pid, 0) on Windows: it calls TerminateProcess and ends the process.
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _win_pid_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # access denied: it exists, owned by someone else
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _detached() -> dict:
    """Popen options so the proxy outlives this terminal's Ctrl-C."""
    if WINDOWS:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        return {"creationflags": flags}
    return {"start_new_session": True}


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
        [sys.executable, "-m", "siftctx", "proxy", "--port", str(port)],
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        cwd=str(home_dir()),  # don't lock or import from the user's project folder
        **_detached(),
    )
    from siftctx.oscompat import write_pid

    write_pid(_pidfile(port), proc.pid, port)
    for _ in range(150):
        if proxy_healthy(port):
            return
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    proc.terminate()
    _pidfile(port).unlink(missing_ok=True)
    raise SystemExit(f"siftctx proxy did not start; see {home_dir() / 'proxy.log'}")


def _register(port: int) -> Path:
    marker = _sessions_dir() / f"{port}-{os.getpid()}"
    marker.write_text(str(os.getpid()), encoding="utf-8")
    return marker


def live_sessions() -> int:
    """Wrapped sessions running now, on any port."""
    live = 0
    for marker in _sessions_dir().glob("*-*"):
        try:
            live += _pid_alive(int(marker.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return live


def _release(port: int, marker: Path) -> None:
    marker.unlink(missing_ok=True)
    live = 0
    for other in _sessions_dir().glob(f"{port}-*"):
        try:
            pid = int(other.read_text(encoding="utf-8"))
        except ValueError:
            pid = -1
        if _pid_alive(pid):
            live += 1
        else:
            other.unlink(missing_ok=True)
    if not live:
        _stop_managed(_pidfile(port))


def stop_managed() -> None:
    """Stop every proxy `siftctx wrap` started, even with sessions open (uninstall)."""
    for pidfile in home_dir().glob("proxy-*.pid"):
        _stop_managed(pidfile)


def _stop_managed(pidfile: Path) -> None:
    if not pidfile.exists():
        return
    from siftctx.oscompat import is_same_process, read_pid

    found = read_pid(pidfile)
    # Older pid files have no start time: trust them as before.
    if found and (not found[1] or is_same_process(found[0], found[1])):
        try:
            os.kill(found[0], signal.SIGTERM)  # TerminateProcess on Windows
        except OSError:
            pass
    pidfile.unlink(missing_ok=True)


def _mcp_available() -> bool:
    return importlib.util.find_spec("mcp") is not None


def _mcp_command() -> tuple[str, list[str]]:
    return sys.executable, ["-m", "siftctx", "mcp"]


def _mcp_env() -> dict[str, str]:
    """Environment for the MCP server. Some agents (Codex) start MCP servers with
    only a few variables, so pass the data folder and project explicitly."""
    from siftctx.store import home_dir

    return {"SIFTCTX_HOME": str(home_dir()), "SIFTCTX_PROJECT": _project()}


def run_agent(port: int, cmd: list[str], env: dict[str, str], label: str) -> int:
    ensure_proxy(port)
    marker = _register(port)
    print(
        f"siftctx: {label} -> proxy on port {port} (dashboard: http://127.0.0.1:{port}/siftctx)",
        file=sys.stderr,
    )
    if not _mcp_available():
        print("siftctx: 'mcp' not installed, so retrieval of originals is off.", file=sys.stderr)

    # Turn SIGTERM/SIGHUP (terminal closed, `kill`) into a normal exit so the
    # finally block runs and a managed proxy isn't left behind. Windows has no
    # SIGHUP; closing a console window sends SIGBREAK there instead.
    def _exit(signum, _frame):
        raise SystemExit(128 + signum)

    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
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


# ---------------------------------------------------------------- profiles

PROFILE_HEADER = "X-Siftctx-Profile"
_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


def check_profile(name: str | None) -> str:
    """A profile name, or a clear error. Empty means the agent's normal login."""
    name = (name or "").strip()
    if name and not _PROFILE_NAME.fullmatch(name):
        raise SystemExit(
            f"Profile names use letters, numbers, - and _ (up to 32 characters): {name!r}"
        )
    return name


def profile_dir(agent: str, profile: str) -> Path:
    """Where a profile keeps its own login and settings: ~/.claude-<name>, ~/.codex-<name>.

    These are the agents' own folders (CLAUDE_CONFIG_DIR, CODEX_HOME), so the
    agent stores the login itself; Siftctx never sees or saves it.
    """
    return Path.home() / f".{agent}-{profile}"


PROFILE_MARKER = ".siftctx-profile"  # only folders Siftctx made are listed as profiles


def make_profile_dir(agent: str, profile: str) -> Path:
    path = profile_dir(agent, profile)
    if path.is_symlink():
        raise SystemExit(f"{path} is a link to another folder; Siftctx won't use it as an account.")
    if path.exists() and not (path / PROFILE_MARKER).is_file():
        raise SystemExit(f"{path} already exists and wasn't made by Siftctx; pick another name.")
    path.mkdir(mode=0o700, exist_ok=True)
    (path / PROFILE_MARKER).touch()
    return path


def list_profiles() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for agent in PROFILE_AGENTS:
        names = sorted(
            p.name[len(agent) + 2 :]
            for p in Path.home().glob(f".{agent}-*")
            if (p / PROFILE_MARKER).is_file() and _PROFILE_NAME.fullmatch(p.name[len(agent) + 2 :])
        )
        if names:
            found[agent] = names
    return found


PROFILE_AGENTS = ("claude", "codex", "gemini", "copilot")


# ---------------------------------------------------------------- Claude Code


def _project() -> str:
    from siftctx.memory import current_project

    return current_project()


def _claude_user_settings() -> Path:
    from siftctx.connect import claude_settings_path

    return claude_settings_path()


def _claude_has_statusline(config_dir: Path | None = None) -> bool:
    candidates = [
        (config_dir / "settings.json") if config_dir else _claude_user_settings(),
        Path.cwd() / ".claude" / "settings.json",
        Path.cwd() / ".claude" / "settings.local.json",
    ]
    for path in candidates:
        try:
            if "statusLine" in json.loads(path.read_text(encoding="utf-8")):
                return True
        except (OSError, ValueError, TypeError):
            continue
    return False


CLAUDE_BASH_OUTPUT_CHARS = int(os.environ.get("SIFTCTX_CLAUDE_BASH_OUTPUT_CHARS", "128000"))


def claude_command(
    port: int, extra: list[str], options: dict | None = None
) -> tuple[list[str], dict[str, str]]:
    cmd = [_require("claude", "Install Claude Code: https://claude.com/claude-code")]
    profile = check_profile((options or {}).get("profile"))
    config_dir = None
    if profile:
        config_dir = make_profile_dir("claude", profile)
    if _mcp_available():
        path = home_dir() / "mcp-claude.json"
        command, args = _mcp_command()
        path.write_text(
            json.dumps(
                {"mcpServers": {"siftctx": {"command": command, "args": args, "env": _mcp_env()}}},
                indent=2,
            ),
            encoding="utf-8",
        )
        cmd += ["--mcp-config", str(path)]
    url = f"http://127.0.0.1:{port}"
    if "--settings" not in extra:
        # An `env` block in settings.json (`siftctx connect` writes one) wins over
        # the process environment, so also pass the proxy address as --settings,
        # which outranks user and project settings:
        # https://code.claude.com/docs/en/settings#settings-precedence
        # Only the address goes on the command line; custom headers can hold
        # credentials, so they stay in the environment below.
        settings: dict = {"env": {"ANTHROPIC_BASE_URL": url}}
        # Claude Code keeps only the first ~30K characters of command output inline
        # and spills the rest to a file. Let more through so Siftctx can keep the
        # lines that matter instead (128K is Claude Code's maximum).
        if CLAUDE_BASH_OUTPUT_CHARS:
            settings["bashOutputMaxChars"] = CLAUDE_BASH_OUTPUT_CHARS
        # Show savings in Claude Code's status bar, unless you have your own.
        if not _claude_has_statusline(config_dir):
            command, args = _mcp_command()
            settings["statusLine"] = {
                "type": "command",
                "command": quote_command([command, "-m", "siftctx", "statusline"]),
            }
        cmd += ["--settings", json.dumps(settings)]
    env = dict(os.environ, ANTHROPIC_BASE_URL=url)
    # Tag requests with the project, for the dashboard and project memories.
    # Drop tags inherited from an outer wrap, so a nested one doesn't send stale ones.
    headers = [
        h
        for h in env.get("ANTHROPIC_CUSTOM_HEADERS", "").splitlines()
        if h.strip() and not h.lower().startswith("x-siftctx-")
    ]
    headers.append(f"X-Siftctx-Project: {_project()}")
    if profile:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        headers.append(f"{PROFILE_HEADER}: {profile}")
    env["ANTHROPIC_CUSTOM_HEADERS"] = "\n".join(headers)
    return cmd + extra, env


# ---------------------------------------------------------------- Codex


CODEX_TOOL_OUTPUT_LIMIT = int(os.environ.get("SIFTCTX_CODEX_TOOL_OUTPUT_LIMIT", "40000"))


def _toml_str(value: str) -> str:
    return json.dumps(value)  # a JSON string is a valid TOML basic string


def _toml_table(values: dict[str, str]) -> str:
    return "{" + ",".join(f"{k}={_toml_str(v)}" for k, v in values.items()) + "}"


def codex_command(
    port: int, extra: list[str], options: dict | None = None
) -> tuple[list[str], dict[str, str]]:
    """Codex reads `-c key=value` overrides (TOML values) for one launch.

    We add a provider that points at the proxy and select it. With
    `requires_openai_auth`, Codex keeps using your own login (ChatGPT or API key
    from `codex login`); the proxy sends ChatGPT-signed-in traffic to the ChatGPT
    Codex backend and API-key traffic to api.openai.com.
    """
    cmd = [_require("codex", "Install Codex: npm install -g @openai/codex")]
    profile = check_profile((options or {}).get("profile"))
    env = dict(os.environ)
    if profile:
        codex_home = make_profile_dir("codex", profile)
        env["CODEX_HOME"] = str(codex_home)
    else:
        codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    base = _toml_str(f"http://127.0.0.1:{port}/v1")
    # An account always uses its own login, even if OPENAI_API_KEY is set.
    if profile or (codex_home / "auth.json").exists() or not os.environ.get("OPENAI_API_KEY"):
        auth = "requires_openai_auth=true"
    else:
        auth = 'env_key="OPENAI_API_KEY"'
    tags = {"X-Siftctx-Project": _project()} | ({PROFILE_HEADER: profile} if profile else {})
    headers = (
        "http_headers={" + ",".join(f"{_toml_str(k)}={_toml_str(v)}" for k, v in tags.items()) + "}"
    )
    provider = f'{{name="Siftctx",base_url={base},wire_api="responses",{auth},{headers}}}'
    cmd += ["-c", f"model_providers.siftctx={provider}", "-c", 'model_provider="siftctx"']
    # Codex cuts long tool output to its first and last lines before sending,
    # which drops errors in the middle. Let the full output through so the proxy
    # can keep the important lines (and store the rest for retrieval).
    cmd += ["-c", f"tool_output_token_limit={CODEX_TOOL_OUTPUT_LIMIT}"]
    if _mcp_available():
        command, args = _mcp_command()
        # Siftctx's tools only read stored output or save a local note, so they
        # don't need a confirmation prompt (which non-interactive `codex exec` can't show).
        server = (
            f"{{command={_toml_str(command)},args={json.dumps(args)},"
            f'default_tools_approval_mode="approve",env={_toml_table(_mcp_env())}}}'
        )
        cmd += ["-c", f"mcp_servers.siftctx={server}"]
    return cmd + extra, env


# ---------------------------------------------------------------- Copilot CLI

COPILOT_BYOK_VARS = (
    "COPILOT_PROVIDER_BASE_URL",
    "COPILOT_PROVIDER_TYPE",
    "COPILOT_PROVIDER_API_KEY",
    "COPILOT_PROVIDER_BEARER_TOKEN",
    "COPILOT_PROVIDER_WIRE_API",
)


def copilot_command(
    port: int, extra: list[str], options: dict | None = None
) -> tuple[list[str], dict[str, str]]:
    """Two modes.

    Default (your Copilot seat): Copilot CLI reads COPILOT_API_URL as the base for
    its own hosted API and keeps using your GitHub sign-in; the proxy forwards to
    https://api.githubcopilot.com (override with SIFTCTX_COPILOT_UPSTREAM for an
    Enterprise or data-residency host).

    --byok anthropic|openai (your own API key): uses Copilot's bring-your-own-key
    provider settings, pointed at the proxy, with ANTHROPIC_API_KEY or
    OPENAI_API_KEY. Copilot then needs an explicit --model.
    """
    options = options or {}
    cmd = [_require("copilot", "Install GitHub Copilot CLI: npm install -g @github/copilot")]
    if _mcp_available():
        path = home_dir() / "mcp-copilot.json"
        command, args = _mcp_command()
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "siftctx": {
                            "type": "local",
                            "command": command,
                            "args": args,
                            "env": _mcp_env(),
                            "tools": ["*"],
                        }
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        cmd += ["--additional-mcp-config", f"@{path}"]
    env = {k: v for k, v in os.environ.items() if k not in COPILOT_BYOK_VARS}
    profile = check_profile(options.get("profile"))
    if profile:
        env["COPILOT_HOME"] = str(make_profile_dir("copilot", profile))
    byok = options.get("byok")
    if byok:
        key_var = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}[byok]
        if not os.environ.get(key_var):
            raise SystemExit(f"--byok {byok} needs {key_var} set in your environment.")
        if "--model" not in extra and not any(a.startswith("--model=") for a in extra):
            raise SystemExit("Copilot's own-key mode needs a model, e.g. -- --model <name>.")
        env["COPILOT_PROVIDER_TYPE"] = byok
        env["COPILOT_PROVIDER_API_KEY"] = os.environ[key_var]
        env["COPILOT_PROVIDER_BASE_URL"] = (
            f"http://127.0.0.1:{port}" if byok == "anthropic" else f"http://127.0.0.1:{port}/v1"
        )
    else:
        env["COPILOT_API_URL"] = f"http://127.0.0.1:{port}/copilot"
    return cmd + extra, env


# ---------------------------------------------------------------- Gemini CLI


def gemini_command(
    port: int, extra: list[str], options: dict | None = None
) -> tuple[list[str], dict[str, str]]:
    """Gemini CLI: API-key requests use GOOGLE_GEMINI_BASE_URL, Google-login
    (Code Assist) requests use CODE_ASSIST_ENDPOINT. Both point at the proxy.

    Gemini CLI has no per-launch MCP option; register the retrieval tool once
    with `siftctx mcp install --agent gemini`.
    """
    cmd = [_require("gemini", "Install Gemini CLI: npm install -g @google/gemini-cli")]
    env = dict(os.environ)
    profile = check_profile((options or {}).get("profile"))
    if profile:
        # GEMINI_CLI_HOME stands in for your home folder: Gemini keeps its login
        # and settings in $GEMINI_CLI_HOME/.gemini.
        home = make_profile_dir("gemini", profile)
        (home / ".gemini").mkdir(mode=0o700, exist_ok=True)
        env["GEMINI_CLI_HOME"] = str(home)
    env["GOOGLE_GEMINI_BASE_URL"] = f"http://127.0.0.1:{port}/gemini"
    env["CODE_ASSIST_ENDPOINT"] = f"http://127.0.0.1:{port}/gemini-code-assist"
    return cmd + extra, env


# ---------------------------------------------------------------- OpenCode


def opencode_command(
    port: int, extra: list[str], options: dict | None = None
) -> tuple[list[str], dict[str, str]]:
    """OpenCode's Anthropic and OpenAI providers read *_BASE_URL from the environment;
    extra config (the MCP server) is passed with OPENCODE_CONFIG_CONTENT."""
    cmd = [_require("opencode", "Install OpenCode: npm install -g opencode-ai")]
    env = dict(os.environ)
    env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
    env["OPENAI_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
    if _mcp_available():
        command, args = _mcp_command()
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            {
                "mcp": {
                    "siftctx": {
                        "type": "local",
                        "command": [command, *args],
                        "enabled": True,
                        "environment": _mcp_env(),
                    }
                }
            }
        )
    return cmd + extra, env


AGENTS = {
    "claude": ("Claude Code", claude_command),
    "codex": ("Codex", codex_command),
    "copilot": ("Copilot CLI", copilot_command),
    "gemini": ("Gemini CLI", gemini_command),
    "opencode": ("OpenCode", opencode_command),
}


PROFILE_VARS = {
    "claude": "CLAUDE_CONFIG_DIR",
    "codex": "CODEX_HOME",
    "copilot": "COPILOT_HOME",
    "gemini": "GEMINI_CLI_HOME",
}


def direct_command(
    agent: str, extra: list[str], options: dict | None = None
) -> tuple[list[str], dict[str, str]]:
    """The agent as it runs without Siftctx, keeping the chosen account."""
    options = options or {}
    if options.get("byok"):
        raise SystemExit("--byok needs Siftctx. Turn it on with `siftctx enable`.")
    # Leave out what an outer `siftctx wrap` set for its own session.
    # Any other local address is the user's own gateway and stays.
    outer = os.environ.get("SIFTCTX_WRAP_PORT")
    proxy = f"http://127.0.0.1:{outer}"
    env = {
        k: v
        for k, v in os.environ.items()
        if not (outer and (v == proxy or v.startswith(proxy + "/")))
    }
    headers = env.pop("ANTHROPIC_CUSTOM_HEADERS", "").splitlines()
    headers = [h for h in headers if h.strip() and not h.lower().startswith("x-siftctx-")]
    if headers:
        env["ANTHROPIC_CUSTOM_HEADERS"] = "\n".join(headers)
    profile = check_profile(options.get("profile"))
    if profile:
        env[PROFILE_VARS[agent]] = str(make_profile_dir(agent, profile))
    return [_require(agent, f"Install {AGENTS[agent][0]} first."), *extra], env


def _run_direct(agent: str, extra: list[str], options: dict | None, why: str) -> int:
    cmd, env = direct_command(agent, extra, options)
    print(f"siftctx: {why}; starting {AGENTS[agent][0]} without it.", file=sys.stderr)
    try:
        return subprocess.call(cmd, env=env)
    except KeyboardInterrupt:
        return 130


def wrap(agent: str, port: int, extra: list[str], options: dict | None = None) -> int:
    from siftctx import connect, power

    if not power.is_on():
        return _run_direct(agent, extra, options, "off (`siftctx enable` turns it on)")
    label, build = AGENTS[agent]
    try:
        ensure_proxy(port)
    except SystemExit as exc:
        # A connected agent's own settings point at the proxy, so it can't run without it.
        if agent in connect.connected() or (options or {}).get("byok"):
            raise SystemExit(f"{exc}\nTo work without Siftctx, run: siftctx disable") from None
        return _run_direct(agent, extra, options, str(exc))
    cmd, env = build(port, extra, options or {})
    env.setdefault("SIFTCTX_PROJECT", _project())
    env["SIFTCTX_WRAP_PORT"] = str(port)
    env["SIFTCTX_SESSION_START"] = str(time.time())  # for `siftctx statusline`
    return run_agent(port, cmd, env, label)
