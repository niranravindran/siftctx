"""`siftctx update`: upgrade Siftctx the way it was installed, then restart what runs
in the background so the new version is the one serving requests.

Automatic updates (`[updates] auto`, on by default) are done only by the
background service (`siftctx service install`) and only for installs Siftctx owns
(uv tool or pipx). Once a day it requests https://pypi.org/pypi/siftctx/json;
PyPI sees your IP address, as with any download, and nothing else is sent. When
a newer version is out, it waits until no agent request is in progress, installs
it and restarts. Off with `[updates] auto = false`, SIFTCTX_AUTO_UPDATE=0 or
SIFTCTX_OFFLINE=1.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from siftctx import __version__, oscompat
from siftctx.store import home_dir

PYPI_URL = "https://pypi.org/pypi/siftctx/json"


# ---------------------------------------------------------------- versions


def _key(version: str) -> tuple:
    """Sortable form of a version like 0.3.0, 0.3.1rc1 or 0.0.0+unknown."""
    m = re.match(r"(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?", version.strip())
    if not m:
        return ((0,), 0, 0)
    nums = tuple(int(x) for x in m.group(1).split("."))
    nums += (0,) * (3 - len(nums))
    pre = {"a": -3, "b": -2, "rc": -1}.get(m.group(2) or "", 0)
    return (nums, pre, int(m.group(3) or 0))


def is_newer(latest: str, installed: str) -> bool:
    return _key(latest) > _key(installed)


def latest_version(timeout: float = 5.0) -> str:
    r = httpx.get(PYPI_URL, timeout=timeout, headers={"User-Agent": "siftctx"})
    r.raise_for_status()
    return r.json()["info"]["version"]


def check(timeout: float = 5.0) -> dict:
    """What's installed, what's on PyPI, and the command that updates it."""
    plan = make_plan()
    out = {
        "installed": __version__,
        "latest": None,
        "update_available": False,
        "method": plan.method,
        "command": plan.display,
        "error": None,
    }
    try:
        out["latest"] = latest_version(timeout)
        out["update_available"] = is_newer(out["latest"], __version__)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        out["error"] = f"Couldn't reach PyPI ({type(exc).__name__})"
    return out


# ---------------------------------------------------------------- how it's installed


@dataclass
class Plan:
    method: str  # uv-tool | pipx | pip | uv-pip | docker | unknown
    command: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def display(self) -> str:
        from siftctx.oscompat import quote_command

        return quote_command(self.command) if self.command else self.note


def make_plan(prefix: str | None = None, executable: str | None = None) -> Plan:
    prefix_path = Path(prefix or sys.prefix)
    exe = executable or sys.executable
    parts = [p.lower() for p in prefix_path.parts]
    if prefix is None and (Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()):
        return Plan(
            "docker", note="Rebuild the image from the new release: docker build -t siftctx ."
        )
    if prefix is None and _local_source():
        return Plan(
            "local",
            note="Installed from a local folder (editable or a checkout): update that folder.",
        )
    if prefix_path.parent.name.lower() == "tools" and "uv" in parts:
        try:
            receipt = (prefix_path / "uv-receipt.toml").read_text()
        except OSError:
            receipt = ""
        if "directory =" in receipt or "editable =" in receipt:
            return Plan(
                "local",
                note="Installed from a local folder: update that folder, then "
                "reinstall from it (uv tool install --force --reinstall <folder>).",
            )
        uv = oscompat.which("uv") or "uv"
        return Plan("uv-tool", [uv, "tool", "upgrade", "siftctx"])
    if prefix_path.parent.name.lower() == "venvs" and "pipx" in parts:
        pipx = oscompat.which("pipx") or "pipx"
        return Plan("pipx", [pipx, "upgrade", "siftctx"])
    if _has_pip(exe):
        return Plan("pip", [exe, "-m", "pip", "install", "--upgrade", "siftctx"])
    if oscompat.which("uv"):
        return Plan(
            "uv-pip",
            [oscompat.which("uv"), "pip", "install", "--upgrade", "--python", exe, "siftctx"],
        )
    return Plan("unknown", note="Upgrade siftctx with the tool you installed it with.")


def _local_source() -> bool:
    """Installed from a folder (pip install -e ., uv run in a checkout)?"""
    import json
    from importlib import metadata

    try:
        raw = metadata.distribution("siftctx").read_text("direct_url.json")
        info = json.loads(raw) if raw else {}
    except (metadata.PackageNotFoundError, ValueError):
        return False
    return bool(info.get("dir_info", {}).get("editable")) or info.get("url", "").startswith("file:")


def _has_pip(exe: str) -> bool:
    try:
        return (
            subprocess.run(
                [exe, "-m", "pip", "--version"], capture_output=True, timeout=20
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------- background processes


def _restart_posix() -> list[str]:
    """Restart the launchd/systemd services so they load the new code. The proxy goes
    last and without waiting: when the proxy itself calls this, it is the one killed."""
    from siftctx import service, tray

    done = []
    if sys.platform == "darwin":
        uid = os.getuid()
        if tray._plist_path().exists():
            subprocess.run(
                ["launchctl", "kickstart", "-k", f"gui/{uid}/{tray.LABEL}"], capture_output=True
            )
            done.append("tray")
        if service._launchd_path().exists():
            subprocess.Popen(
                ["launchctl", "kickstart", "-k", f"gui/{uid}/{service.LABEL}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            done.append("proxy")
    elif sys.platform.startswith("linux") and service._systemd_path().exists():
        subprocess.run(
            ["systemctl", "--user", "--no-block", "restart", "siftctx.service"],
            capture_output=True,
        )
        done.append("proxy")
    return done


def _bat(cmd: list[str]) -> str:
    line = subprocess.list2cmdline(cmd).replace("%", "%%")
    if cmd[0].lower().endswith((".cmd", ".bat")):
        # Without `call`, the script would end here. `call` reads % a second time.
        return "call " + line.replace("%", "%%")
    return line


def _windows_script(plan: Plan, restart: list[list[str]], wait_pid: int) -> str:
    """A batch file that waits for `wait_pid` to exit (Windows locks the running
    siftctx.exe and python.exe), upgrades, then starts things again. Agents can start
    their MCP server again at any moment, so it's stopped right before each attempt."""
    from siftctx import oscompat

    pid = str(wait_pid)
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "set PYTHONIOENCODING=utf-8",
        "set tries=0",
        ":wait",
        f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && '
        "(ping -n 2 127.0.0.1 >nul & goto wait)",
        ":upgrade",
        "set /a tries+=1",
        _bat(oscompat.stop_mcp_command()),
        "ping -n 3 127.0.0.1 >nul",
        _bat(plan.command),
        "if %errorlevel%==0 goto done",
        "if %tries% lss 4 goto upgrade",
        "echo The update failed. Close all agents and editors, then run: siftctx update",
        ":done",
    ]
    lines += [_bat(cmd) for cmd in restart]
    return "\r\n".join(lines) + "\r\n"


def _siftctx_base() -> list[str]:
    exe = oscompat.which("siftctx")
    return [exe] if exe else [sys.executable, "-m", "siftctx"]


def launch_windows_update(plan: Plan, stop_self: bool = False) -> Path:
    """Start a helper that upgrades after this process exits, then stop the proxy and
    tray so their files can be replaced; the helper starts them again. The helper is
    started first, so a failed start leaves everything running."""
    from siftctx import oscompat, service, tray

    restart = []
    has_proxy = bool(oscompat.login_item(service.WINDOWS_NAME))
    has_tray = bool(oscompat.login_item(tray.WINDOWS_NAME))
    if has_proxy:
        restart.append([*_siftctx_base(), "service", "install"])
    if has_tray:
        restart.append([*_siftctx_base(), "tray", "--install"])
    restart.append([*_siftctx_base(), "update", "--extensions"])
    script = home_dir() / "update.cmd"
    script.write_text(_windows_script(plan, restart, os.getpid()), encoding="utf-8")
    log_path = home_dir() / "update.log"
    with open(log_path, "a", encoding="utf-8") as log:
        kwargs = dict(stdout=log, stderr=log, stdin=subprocess.DEVNULL, cwd=str(home_dir()))
        try:
            subprocess.Popen(["cmd", "/c", str(script)], **kwargs, **oscompat.detached_flags())
        except OSError:  # inside a job that forbids breakaway
            subprocess.Popen(
                ["cmd", "/c", str(script)], **kwargs, **oscompat.detached_flags(breakaway=False)
            )
    if has_proxy and not stop_self:
        oscompat.stop_background("proxy")
    if has_tray:
        oscompat.stop_background("tray")
    return log_path


def installed_version() -> str | None:
    """The version now on disk (this process still has the old one loaded)."""
    code = "import importlib.metadata as m; print(m.version('siftctx'))"
    try:
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


WRAPPED_NOTE = (
    "Close the agents you started with `siftctx wrap` first: Windows can't replace "
    "Siftctx's files while they run."
)


def _windows_blocker(automatic: bool) -> str:
    """Why an unattended update can't start now on Windows, or ""."""
    from siftctx import oscompat

    try:
        if oscompat.wrapped_sessions():
            return WRAPPED_NOTE
        # Stopping an open agent's tools unasked would break its session.
        if automatic and oscompat.siftctx_processes("mcp"):
            return "agents are open; will try again"
    except OSError as exc:
        return f"{exc}. Close your agents and run `siftctx update` in a terminal."
    return ""


def update_extensions() -> int:
    """Update the editor extension wherever an older copy is installed."""
    from siftctx import editors, ui

    results = editors.update_installed()
    for worked, message in results:
        (ui.ok if worked else ui.warn)(message)
    return 0 if all(worked for worked, _ in results) else 1


def run(yes: bool = False) -> int:
    from siftctx import ui

    info = check()
    if info["error"]:
        ui.warn(info["error"])
        return 1
    if not info["update_available"]:
        ui.ok(f"Siftctx {info['installed']} is the latest version.")
        return update_extensions()
    print(f"Siftctx {info['installed']} → {info['latest']} is available.")
    plan = make_plan()
    if not plan.command:
        print(plan.note)
        return 1
    print(f"Update command: {plan.display}")
    if not ui.ask("Update now?", True, True if yes else None):
        return 0
    with _lock() as got:
        if not got:
            ui.warn("Another update is already running.")
            return 1
        if sys.platform == "win32":
            from siftctx import oscompat

            try:
                if oscompat.wrapped_sessions():
                    ui.warn(WRAPPED_NOTE)
                    return 1
            except OSError:
                ui.warn("Couldn't check which programs are open. Close all agents first.")
                if not ui.ask("Are they closed?", False, True if yes else None):
                    return 1
            log = launch_windows_update(plan)
            ui.ok(f"Updating in the background; it takes a minute. Log: {log}")
            print(
                "Open agents lose the Siftctx tools until you restart them. If the update "
                "fails because files are in use, close them and run `siftctx update` again."
            )
            return 0
        result = subprocess.run(plan.command)
    if result.returncode != 0:
        ui.warn(f"The update command failed (exit {result.returncode}).")
        return result.returncode
    now = installed_version()
    if now and not is_newer(now, info["installed"]):
        ui.warn(
            f"The update command finished but {now} is still installed (is the version pinned?)."
        )
        return 1
    restarted = _restart_posix()
    ui.ok(f"Updated to {now or info['latest']}.")
    if restarted:
        ui.ok(f"Restarted: {', '.join(restarted)}.")
    # In a new process, so it runs the version just installed.
    subprocess.run([*_siftctx_base(), "update", "--extensions"])
    print("Agents started with `siftctx wrap` keep the old version until they exit.")
    return 0


# ---------------------------------------------------------------- automatic updates

CHECK_EVERY = 86400  # seconds between PyPI checks
QUIET_FOR = 120  # seconds with no request in flight before updating
GIVE_UP_AFTER = 6 * 3600  # stop waiting for a quiet moment; try again tomorrow
AUTO_METHODS = ("uv-tool", "pipx")  # environments that belong to Siftctx alone


def _state_path() -> Path:
    return home_dir() / "update-state.json"


def _load_state() -> dict:
    import json

    try:
        return json.loads(_state_path().read_text())
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    import json

    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, _state_path())


@contextlib.contextmanager
def _lock():
    """Yield True if we hold the update lock, False if another process does."""
    f = open(home_dir() / "update.lock", "a+b")  # noqa: SIM115
    try:
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        f.close()  # releases the lock


def auto_enabled() -> bool:
    from siftctx import config

    if os.environ.get("SIFTCTX_OFFLINE"):
        return False
    if os.environ.get("SIFTCTX_AUTO_UPDATE", "").lower() in ("0", "false", "off", "no"):
        return False
    try:
        cfg = config.load()  # fresh: hand edits count even with no traffic
    except Exception:
        cfg = config.current()
    return bool(cfg.get("updates", "auto", True))


def _running_as_service() -> bool:
    """Is this the launchd/systemd/Windows background service (restarted on the new
    version), rather than a proxy started by `wrap` or by hand?"""
    from siftctx import service

    if sys.platform == "darwin":
        return os.environ.get("XPC_SERVICE_NAME") == service.LABEL
    if sys.platform.startswith("linux"):
        try:
            return "siftctx.service" in Path("/proc/self/cgroup").read_text()
        except OSError:
            return False
    if sys.platform == "win32":
        from siftctx import oscompat

        found = oscompat.read_pid(oscompat.pidfile("proxy"))
        return bool(found and found[0] == os.getpid())
    return False


FORCE_QUIET_FOR = 10
FORCE_GIVE_UP_AFTER = 300


def _wait_quiet(activity, sleep, force: bool = False) -> bool:
    """Wait until no request has been in flight for QUIET_FOR seconds.

    For the dashboard's Update now (`force`): 10 quiet seconds, giving up after 5 minutes.
    """
    import time

    quiet_for = FORCE_QUIET_FOR if force else QUIET_FOR
    give_up = FORCE_GIVE_UP_AFTER if force else GIVE_UP_AFTER
    waited = 0.0
    while True:
        active, last_done = activity()
        if active == 0 and time.time() - last_done >= quiet_for:
            return True
        if waited >= give_up or (not force and not auto_enabled()):
            return False
        sleep(15)
        waited += 15


def auto_update_once(activity, now: float | None = None, sleep=None, force: bool = False) -> str:
    """One pass of the automatic updater. Returns what it did (for logs and tests).

    `activity()` returns (requests in flight, time the last one finished).
    `force` is the dashboard's "Update now": it runs even with automatic
    updates off and checks PyPI now instead of once a day.
    """
    import logging
    import time

    log = logging.getLogger("siftctx.update")
    now = time.time() if now is None else now
    sleep = sleep or time.sleep
    if not force and not auto_enabled():
        return "off"
    if not _running_as_service():
        return "not the background service"  # it would keep running the old code
    plan = make_plan()
    if plan.method not in AUTO_METHODS:
        return "can't update this install"  # no PyPI request either
    with _lock() as got:
        if not got:
            return "another update is running"
        state = _load_state()
        recent = now - state.get("last_check", 0) < CHECK_EVERY
        waiting = state.get("waiting", "")  # a version that couldn't be installed yet
        if recent and not force and not waiting:
            return "checked recently"
        if recent and not force:  # look for open agents again, without asking PyPI again
            info = {
                "installed": __version__,
                "latest": waiting,
                "update_available": is_newer(waiting, __version__),
                "error": None,
            }
        else:
            state["last_check"] = now
            info = check()
        state.pop("waiting", None)
        _save_state(state)
        if info["error"]:
            return "check failed"
        if not info["update_available"]:
            return "up to date"
        if force:
            NOW["result"] = "waiting for agent requests to finish"
        if not _wait_quiet(activity, sleep, force):
            return (
                "agents stayed busy; try again in a quiet moment"
                if force
                else "busy; will try again"
            )
        if sys.platform == "win32":
            blocker = _windows_blocker(automatic=not force)
            if blocker:
                state["waiting"] = info["latest"]
                _save_state(state)
                return blocker
        if force:
            NOW["result"] = f"installing {info['latest']}"
        log.warning("updating Siftctx %s -> %s", info["installed"], info["latest"])
        if sys.platform == "win32":
            launch_windows_update(plan, stop_self=True)
            os._exit(0)  # let the helper replace our files; it starts us again
        result = subprocess.run(plan.command, capture_output=True, text=True)
        with open(home_dir() / "update.log", "a", encoding="utf-8") as f:
            f.write(result.stdout + result.stderr)
        if result.returncode != 0:
            log.warning("automatic update failed (exit %s); see update.log", result.returncode)
            return "failed"
        new = installed_version()
        if not new or not is_newer(new, info["installed"]):
            return "no change"  # e.g. a pinned version; don't restart for nothing
        state["updated_to"] = new
        _save_state(state)
        _wait_quiet(activity, sleep, force)  # requests may have started during the install
        _restart_posix()  # restarts this process on the new version
        return f"updated to {new}"


NOW = {"state": "idle", "result": ""}


def can_update_now() -> str:
    """Empty if the dashboard's Update now button can work, else why not (and what to run)."""
    if os.environ.get("SIFTCTX_OFFLINE") == "1":
        return "SIFTCTX_OFFLINE=1 is set, so Siftctx doesn't contact PyPI."
    if not _running_as_service():
        return "Only the background service can update itself. Run: siftctx update"
    plan = make_plan()
    if plan.method not in AUTO_METHODS:
        return plan.note or "This install can't update itself. Run: siftctx update"
    return ""


def update_now(activity) -> None:
    """Start an update in the background (the dashboard's Update now button)."""
    import threading

    if NOW["state"] == "running":
        return
    NOW.update(state="running", result="")

    def work() -> None:
        try:
            NOW["result"] = auto_update_once(activity, force=True)
        except Exception as exc:  # shown in the dashboard
            NOW["result"] = f"failed: {exc}"
        NOW["state"] = "done"

    threading.Thread(target=work, daemon=True, name="siftctx-update-now").start()


def auto_update_extensions() -> None:
    """After the service starts, on a new version for example: update the editor extension."""
    import logging

    if not auto_enabled() or not _running_as_service():
        return
    from siftctx import editors

    for worked, message in editors.update_installed():
        log = logging.getLogger("siftctx.update")
        (log.info if worked else log.warning)("editor extension: %s", message)


def start_auto_updater(activity) -> None:
    """Run the automatic updater in a background thread of the proxy."""
    import logging
    import threading
    import time

    def loop() -> None:
        time.sleep(60)  # let the proxy settle first
        try:
            auto_update_extensions()
        except Exception:
            logging.getLogger("siftctx.update").exception("editor extension update failed")
        while True:
            try:
                result = auto_update_once(activity)
                if result not in ("off", "checked recently", "not the background service"):
                    logging.getLogger("siftctx.update").info("update check: %s", result)
            except Exception:
                logging.getLogger("siftctx.update").exception("automatic update check failed")
            time.sleep(1800)

    threading.Thread(target=loop, name="siftctx-auto-update", daemon=True).start()
