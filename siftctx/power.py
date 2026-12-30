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
import tempfile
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
        found = json.loads(_paused_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {a: found[a] for a in connect.AGENTS if isinstance(found.get(a), dict)}


def _set_paused(agents: dict[str, dict]) -> None:
    if agents:
        _paused_path().write_text(json.dumps(agents, indent=2) + "\n", encoding="utf-8")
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


def _disconnect_all() -> list[str]:
    """Give every agent its own settings back, or leave all of them connected and
    return what went wrong."""
    from siftctx import connect

    problems, before = [], connect._state()
    for agent in connect.connected():
        try:
            connect.disconnect([agent], remove_service=False)
        except (OSError, ValueError, AttributeError) as exc:
            problems.append(f"Couldn't change {agent}'s settings: {exc}")
    if problems:
        for agent in set(before) - set(connect.connected()):
            entry = before[agent]
            port, paths = entry.get("port") or 8787, {agent: Path(entry["path"])}
            try:
                connect.connect([agent], port, install_service=False, paths=paths)
            except (SystemExit, OSError, ValueError, AttributeError) as exc:
                problems.append(f"{agent} is disconnected and couldn't be connected again: {exc}")
    return problems


def _outside_service(cmd: list[str], env: dict[str, str], log: str = "") -> list[str] | None:
    """`cmd` so that it outlives the background service, or None if it can't. systemd
    stops everything a service started; launchd leaves a new session alone."""
    from siftctx import update

    if not sys.platform.startswith("linux") or not update._running_as_service():
        return cmd
    runner = shutil.which("systemd-run")
    if not runner:
        return None
    keep = [f"--setenv={k}={env[k]}" for k in ("PATH", "SHELL", "SIFTCTX_HOME") if env.get(k)]
    out = [f"--property=Standard{s}=append:{log}" for s in ("Output", "Error")] if log else []
    return [runner, "--user", "--collect", "--quiet", *out, *keep, *cmd]


def can_uninstall_here() -> bool:
    """Whether the dashboard can remove Siftctx itself, or a terminal has to."""
    return remove_command()[1] and _outside_service([], {}) is not None


def purge_folder() -> Path | None:
    """The data folder `--purge` deletes; None for one the user chose, which can hold
    other things."""
    home = home_dir()
    return None if os.environ.get("SIFTCTX_HOME") or home.name != ".siftctx" else home


def start_uninstall(purge: bool = False) -> str:
    """The dashboard's Uninstall: a separate process, as this one is about to be
    stopped and removed. Returns the path of its log. Raises RuntimeError with nothing
    removed if it can't be done."""
    from siftctx import oscompat

    if not can_uninstall_here():
        raise RuntimeError("Run this in a terminal: siftctx uninstall")
    problems = _disconnect_all()
    if problems:
        raise RuntimeError(" ".join(problems) + " Nothing was uninstalled.")
    env = oscompat.tool_env()
    cmd = [sys.executable, "-m", "siftctx", "uninstall", "--yes"] + ["--purge"] * purge
    # Not in the data folder, which --purge deletes.
    fd, log = tempfile.mkstemp(prefix="siftctx-uninstall-", suffix=".log")
    run = _outside_service(cmd, env, log)
    with os.fdopen(fd, "wb") as out:
        proc = subprocess.Popen(
            run,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            env=env,
            cwd=str(Path.home()),
            start_new_session=True,
        )
    if run != cmd and proc.wait(timeout=30):  # systemd-run returns once it has started
        raise RuntimeError(
            "Couldn't start the uninstall. Your agents have their own settings back; to "
            "finish, run in a terminal: siftctx uninstall"
        )
    return log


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
    problems = _disconnect_all()
    if problems:  # an agent would be left pointing at a proxy that is gone
        for msg in problems:
            ui.fail(msg)
        print("   Nothing was removed. Fix that file, then run this again.")
        return 1
    setup.undo(keep_note=not purge)
    wrap.stop_managed()
    _paused_path().unlink(missing_ok=True)

    cmd, can_run = remove_command()
    if purge:
        if purge_folder() is None:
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
