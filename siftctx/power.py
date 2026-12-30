"""`siftctx disable`, `siftctx enable` and `siftctx uninstall`.

Off means two things. A proxy that is running forwards every request unchanged, so
sessions already open keep working. And connected agents get their own settings
back, so new sessions go straight to the provider and don't need Siftctx at all.
Nothing is removed: `enable` connects the same agents again.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from siftctx import config
from siftctx.store import home_dir


def is_on() -> bool:
    try:
        return bool(config.load().get("compression", "enabled", True))
    except (OSError, ValueError):  # config.toml can't be read: the default
        return True


def set_flag(on: bool) -> None:
    config.save({"compression": {"enabled": on}})


def _paused_path() -> Path:
    return home_dir() / "paused.json"


def paused() -> dict[str, dict]:
    """Agents `disable` disconnected, with the settings file and port to go back to."""
    from siftctx import connect

    try:
        found = json.loads(_paused_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {a: found[a] for a in connect.AGENTS if isinstance(found.get(a), dict)}


def _set_paused(agents: dict[str, dict]) -> None:
    if agents:
        _paused_path().write_text(json.dumps(agents, indent=2) + "\n")
    else:
        _paused_path().unlink(missing_ok=True)


def forget(agent: str) -> None:
    left = paused()
    if left.pop(agent, None) is not None:
        _set_paused(left)


def turn_off() -> tuple[list[str], list[str]]:
    """(what was done, what couldn't be done)."""
    from siftctx import connect

    done, problems = [], []
    before, freed = connect._state(), paused()
    # Agents first: that is what gets someone working again if Siftctx is broken.
    for agent in connect.connected():
        try:
            done += connect.disconnect([agent], remove_service=False)
        except (OSError, ValueError, AttributeError) as exc:
            problems.append(f"Couldn't change {agent}'s settings: {exc}")
            continue
        entry = before.get(agent) or {}
        freed[agent] = {k: entry[k] for k in ("path", "port") if k in entry}
    _set_paused(freed)
    try:
        set_flag(False)
        done.append("Siftctx is off. Requests from sessions already open pass through unchanged.")
    except (OSError, ValueError) as exc:
        problems.append(f"Couldn't save the setting in {config.config_path()}: {exc}")
    return done, problems


def _start_proxy(port: int) -> list[str]:
    """Make sure the background proxy answers before an agent is pointed at it."""
    from siftctx import service, wrap

    installed = service.status().startswith("installed")
    if installed and wrap.proxy_healthy(port):
        return []  # and it may be what's running this: leave it alone
    done = [service.install(port)]
    for _ in range(40):
        if wrap.proxy_healthy(port):
            return done
        time.sleep(0.25)
    raise OSError(f"the proxy isn't answering on port {port}; see {home_dir() / 'proxy.log'}")


def turn_on(port: int | None = None) -> tuple[list[str], list[str]]:
    from siftctx import connect

    done, problems = [], []
    try:
        set_flag(True)
    except (OSError, ValueError) as exc:
        return [], [f"Couldn't save the setting in {config.config_path()}: {exc}"]
    done.append("Siftctx is on.")
    for agent, entry in paused().items():
        use = port or entry.get("port") or 8787
        paths = {agent: Path(entry["path"])} if entry.get("path") else None
        try:
            done += _start_proxy(use)
            done += connect.connect([agent], use, install_service=False, paths=paths)
        except (SystemExit, OSError, ValueError, AttributeError) as exc:
            problems.append(f"Couldn't connect {agent}: {exc}")
    return done, problems


# ---------------------------------------------------------------- uninstall


def remove_command() -> tuple[list[str], bool]:
    """The command that removes the package, and whether we can run it ourselves."""
    from siftctx import oscompat

    prefix = Path(sys.prefix)
    parts = [p.lower() for p in prefix.parts]
    # Windows can't delete a program that is running.
    can_run = sys.platform != "win32"
    if prefix.parent.name.lower() == "tools" and "uv" in parts:
        return [oscompat.which("uv") or "uv", "tool", "uninstall", "siftctx"], can_run
    if prefix.parent.name.lower() == "venvs" and "pipx" in parts:
        return [oscompat.which("pipx") or "pipx", "uninstall", "siftctx"], can_run
    # Some environment of the user's own: theirs to change.
    return [sys.executable, "-m", "pip", "uninstall", "siftctx"], False


def uninstall(yes: bool = False, purge: bool = False) -> int:
    from siftctx import connect, setup, ui, wrap
    from siftctx.oscompat import quote_command

    home = home_dir()
    print(ui.bold("Uninstall Siftctx"))
    print("   Agents go back to their own settings, and the background proxy, tray icon,")
    print("   tools, editor extension and shortcuts that Siftctx added are removed.")
    if purge:
        print(f"   Your history, memories and settings in {home} are deleted too.")
    if not yes:
        if not sys.stdin or not sys.stdin.isatty():
            ui.fail("Nothing was removed. Add --yes to uninstall without being asked.")
            return 1
        if not ui.ask("Continue?", False):
            print("   Nothing was removed.")
            return 1
    open_sessions = bool(connect.connected()) or wrap.live_sessions() > 0
    setup.undo(keep_note=not purge)
    wrap.stop_managed()
    if connect.connected():
        names = ", ".join(connect.connected())
        ui.fail(f"Still connected: {names} (see above). The package was kept.")
        return 1
    _paused_path().unlink(missing_ok=True)

    cmd, can_run = remove_command()
    if purge:
        if os.environ.get("SIFTCTX_HOME") or home.name != ".siftctx":
            # A folder the user chose can hold other things.
            ui.warn(f"Delete your data folder yourself: {home}")
        else:
            shutil.rmtree(home, ignore_errors=True)
            (ui.warn if home.exists() else ui.ok)(
                f"Couldn't delete all of {home}" if home.exists() else f"Deleted {home}"
            )
    code = 0
    if can_run:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True)
            code, why = res.returncode, res.stderr.strip()
        except OSError as exc:
            code, why = 1, str(exc)
        if code:
            ui.fail(f"Couldn't remove the package: {why}")
            print(f"   Run: {ui.command(quote_command(cmd))}")
        else:
            ui.ok("Removed the siftctx command")
    else:
        print(f"   Last step, once your agents are closed: {ui.command(quote_command(cmd))}")
    if open_sessions:
        ui.warn(
            "Restart agents that are open now: they still send requests to the proxy, "
            "which has stopped."
        )
    return 1 if code else 0
