"""What the dashboard's Settings > Connections section shows and changes: which agents
send every session through Siftctx, the background service, the tray icon and the
Claude Code status line. Each item wraps the same function its CLI command uses.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass


class IntegrationError(Exception):
    """A problem to show the user as is."""


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    help: str
    command_on: str
    command_off: str


ITEMS = [
    Item(
        "power",
        "Siftctx",
        "The main switch. Off gives your agents their own settings back, so new sessions go "
        "straight to the provider, and requests from sessions already open pass through "
        "unchanged. On connects the same agents again.",
        "siftctx enable",
        "siftctx disable",
    ),
    Item(
        "connect_claude",
        "Claude Code: every session",
        "Routes all Claude Code sessions through Siftctx, including the VS Code and JetBrains "
        "extensions, by editing ~/.claude/settings.json (a backup is kept). Also starts the "
        "proxy at login. Off restores your previous settings.",
        "siftctx connect claude",
        "siftctx disconnect claude",
    ),
    Item(
        "connect_codex",
        "Codex: every session",
        "Routes all Codex sessions through Siftctx by adding a provider to "
        "~/.codex/config.toml (a backup is kept). Also starts the proxy at login. Off removes "
        "only what Siftctx added and leaves the proxy running.",
        "siftctx connect codex",
        "siftctx disconnect codex",
    ),
    Item(
        "service",
        "Start the proxy at login",
        "Keeps Siftctx running in the background so connected agents and this dashboard "
        "always work. Without it, siftctx wrap starts the proxy when you need it.",
        "siftctx service install",
        "siftctx service uninstall",
    ),
    Item(
        "tray",
        "Savings in the menu bar or system tray",
        "Shows tokens saved today in the macOS menu bar (click for details) or the Windows"
        " or Linux system tray, starting at login.",
        "siftctx tray --install",
        "siftctx tray --uninstall",
    ),
    Item(
        "statusline",
        "Savings in Claude Code's status bar",
        "Shows what Siftctx saved under Claude Code's prompt. Won't replace a status line you "
        "already have.",
        "siftctx statusline --install",
        "siftctx statusline --uninstall",
    ),
]


def _tray_state() -> str:
    from siftctx import tray

    if not (sys.platform in ("darwin", "win32") or sys.platform.startswith("linux")):
        return "unavailable"
    if tray.login_item_installed():
        return "on"
    return "off" if tray.pystray_installed() else "unavailable"


def _statusline_state() -> str:
    from siftctx import connect

    path = connect.claude_settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return "off"
    line = data.get("statusLine")
    if not line:
        return "off"
    return "on" if "siftctx" in json.dumps(line) else "other"


def status() -> list[dict]:
    from siftctx import connect, power, service

    connected = connect.connected()
    states = {
        "power": "on" if power.is_on() else "off",
        "connect_claude": "on" if "claude" in connected else "off",
        "connect_codex": "on" if "codex" in connected else "off",
        "service": "on" if service.status().startswith("installed") else "off",
        "tray": _tray_state(),
        "statusline": _statusline_state(),
    }
    out = []
    for item in ITEMS:
        state = states[item.key]
        note = ""
        # The command that flips the switch; none while it can't be flipped.
        command = item.command_off if state == "on" else item.command_on
        if item.key == "service" and state == "on" and connected:
            command = ""
            note = "Needed by the connected agents; disconnect them first to turn this off."
        elif item.key == "tray" and state == "unavailable":
            note = (
                "This install is missing pystray; reinstall siftctx."
                if sys.platform in ("darwin", "win32") or sys.platform.startswith("linux")
                else "Available on macOS, Windows and Linux."
            )
        elif item.key == "statusline" and state == "other":
            note = "You already have a status line; Siftctx leaves it alone."
        out.append(
            {
                "key": item.key,
                "label": item.label,
                "help": item.help,
                "state": state,
                "note": note,
                "command": command,
            }
        )
    return out


def _is_service() -> bool:
    from siftctx import update

    return update._running_as_service()


def change(key: str, on: bool, port: int = 8787) -> str:
    """Turn one item on or off; returns the message the CLI would print.

    Never stops or reinstalls the background service from inside it: launchd and
    systemd would kill this process mid-change, leaving agents pointing at a proxy
    that isn't running.
    """
    from siftctx import connect, power, service, tray

    installed = service.status().startswith("installed")
    if key == "power":
        done, problems = power.turn_on() if on else power.turn_off()
        if problems:
            raise IntegrationError(" ".join(problems))
        return " ".join(done)
    try:
        if key in ("connect_claude", "connect_codex"):
            agent = key.split("_", 1)[1]
            if not on:
                return " ".join(connect.disconnect([agent], remove_service=False))
            if installed and not _is_service():
                raise IntegrationError(
                    "The background proxy is installed; open its dashboard "
                    "(http://127.0.0.1:8787/siftctx) to connect agents, so they use it."
                )
            msgs = connect.connect([agent], port, install_service=False)  # checks first
            if not installed:
                msgs.append(service.install(port))
            return " ".join(msgs)
        if key == "service":
            if on:
                if installed:
                    return "The proxy already starts at login."
                return service.install(port)
            if connect.connected():
                raise IntegrationError(
                    "Connected agents need the proxy. Disconnect them first, or they stop working."
                )
            if _is_service():
                raise IntegrationError(
                    "This page is served by that background proxy, so it can't stop itself. "
                    "Run in a terminal: siftctx service uninstall"
                )
            return service.uninstall()
        if key == "tray":
            return tray.install_login_item(port) if on else tray.uninstall_login_item()
        if key == "statusline":
            return connect.install_statusline() if on else connect.uninstall_statusline()
    except SystemExit as exc:  # the CLI functions report problems this way
        raise IntegrationError(str(exc)) from None
    except (ValueError, OSError, AttributeError) as exc:
        raise IntegrationError(
            f"Couldn't change the agent's settings file ({type(exc).__name__}: {exc}). "
            "Check that it's valid JSON or TOML."
        ) from None
    raise IntegrationError(f"Unknown item {key!r}")
