"""Accounts: several logins for the same coding agent, side by side.

An account is the agent's own config folder, chosen with the agent's own setting
(CLAUDE_CONFIG_DIR, CODEX_HOME, GEMINI_CLI_HOME, COPILOT_HOME), so the agent
keeps the login there and Siftctx never reads or stores it.

Sharing puts links in the account folder that point at your normal folder
(~/.claude, ~/.codex, ~/.gemini), so instructions, settings or chat history are
the same whichever account you use. Siftctx only ever removes links it can see
point at your normal folder; it never deletes a real file there.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from siftctx import wrap


@dataclass(frozen=True)
class AgentSpec:
    label: str
    env: str  # the agent's own setting for its config folder
    sub: str = ""  # config lives in <account>/<sub> (Gemini: GEMINI_CLI_HOME/.gemini)
    share: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    reserved: frozenset[str] = frozenset()  # the agent's subcommands: not account names
    tracked: bool = True  # usage shows per account in the dashboard


AGENTS: dict[str, AgentSpec] = {
    "claude": AgentSpec(
        "Claude Code",
        "CLAUDE_CONFIG_DIR",
        share={
            "instructions": ("Instructions (CLAUDE.md)", ("CLAUDE.md",)),
            "settings": ("Settings and hooks (settings.json)", ("settings.json",)),
            "extras": ("Commands, agents and skills", ("commands", "agents", "skills")),
            "history": ("Chat history, so --continue works after switching", ("projects",)),
        },
        reserved=frozenset(
            {
                "mcp",
                "config",
                "update",
                "doctor",
                "install",
                "plugin",
                "setup-token",
                "migrate-installer",
            }
        ),
    ),
    "codex": AgentSpec(
        "Codex",
        "CODEX_HOME",
        share={
            "instructions": ("Instructions (AGENTS.md)", ("AGENTS.md",)),
            "extras": ("Prompts", ("prompts",)),
            "history": ("Chat history, so codex resume works after switching", ("sessions",)),
        },
        reserved=frozenset(
            {
                "exec",
                "resume",
                "login",
                "logout",
                "mcp",
                "apply",
                "completion",
                "help",
                "proto",
                "debug",
                "sandbox",
                "cloud",
                "e",
                "a",
            }
        ),
    ),
    "gemini": AgentSpec(
        "Gemini CLI",
        "GEMINI_CLI_HOME",
        sub=".gemini",
        share={
            "instructions": ("Instructions (GEMINI.md)", ("GEMINI.md",)),
            "settings": ("Settings and MCP servers (settings.json)", ("settings.json",)),
            "extras": ("Commands and extensions", ("commands", "extensions")),
        },
        reserved=frozenset({"mcp", "extensions"}),
        tracked=False,
    ),
    "copilot": AgentSpec(
        "Copilot CLI",
        "COPILOT_HOME",
        share={"settings": ("MCP servers (mcp-config.json)", ("mcp-config.json",))},
        reserved=frozenset({"help", "login"}),
        tracked=False,
    ),
}

# Claude prunes chats older than `cleanupPeriodDays` using the running account's
# settings; sharing history without settings could prune the main login's chats.
NEEDS = {("claude", "history"): "settings"}


class AccountError(Exception):
    """A problem to show the user as is."""


def main_dir(agent: str) -> Path:
    return Path.home() / f".{agent}"


def config_dir(agent: str, name: str) -> Path:
    path = wrap.profile_dir(agent, name)
    return path / AGENTS[agent].sub if AGENTS[agent].sub else path


def login_command(agent: str, name: str) -> str:
    return f"siftctx {agent} {name}"


# ---------------------------------------------------------------- links


def _points_at(target: Path) -> Path | None:
    """Where a symlink or Windows junction points; None if it isn't one."""
    try:
        dest = os.readlink(target)
    except (OSError, ValueError):
        return None
    if dest.startswith("\\\\?\\"):
        dest = dest[4:]
    return Path(dest)


def _norm(p: Path) -> str:
    return os.path.normcase(os.path.abspath(p))


def _ours(target: Path, source: Path) -> bool:
    """A link we'd have made: it points at the normal folder's item (even if that
    item has since been deleted)."""
    dest = _points_at(target)
    if dest is None:
        return False
    if not dest.is_absolute():
        dest = target.parent / dest
    return _norm(dest) == _norm(source)


def _occupied(target: Path) -> bool:
    """Something of the account's own is there (an empty folder doesn't count)."""
    if _points_at(target) is not None:
        return True
    if target.is_dir():
        return any(target.iterdir())
    return target.exists()


def _link(target: Path, source: Path) -> None:
    try:
        target.symlink_to(source, target_is_directory=source.is_dir())
        return
    except OSError:
        if sys.platform != "win32":
            raise
    if source.is_dir():
        import _winapi  # a junction: no admin rights or Developer Mode needed

        _winapi.CreateJunction(str(source), str(target))
    else:
        raise AccountError(
            "Sharing files on Windows needs Developer Mode (Settings > System > For developers)."
        )


def _unlink(target: Path) -> None:
    """Remove a link. Only called after _ours() said it is one."""
    if target.is_symlink():
        target.unlink()
    else:
        os.rmdir(target)  # a junction: removes the link, not what it points to


def _conflicts(src: Path, dst: Path) -> list[Path]:
    """Files in src that already exist in dst (a merge would have to skip them)."""
    found = []
    for item in sorted(src.iterdir()):
        to = dst / item.name
        if item.is_dir() and not item.is_symlink() and to.is_dir() and not to.is_symlink():
            found += _conflicts(item, to)
        elif to.exists() or to.is_symlink():
            found.append(item)
    return found


def _cleanup_days(path: Path):
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("cleanupPeriodDays") if isinstance(data, dict) else None


def _merge(src: Path, dst: Path) -> list[Path]:
    """Move what's in src into dst without overwriting. Returns what was left."""
    left = []
    for item in sorted(src.iterdir()):
        to = dst / item.name
        if item.is_dir() and not item.is_symlink() and to.is_dir():
            left += _merge(item, to)
            if not any(item.iterdir()):
                item.rmdir()
        elif to.exists() or to.is_symlink():
            left.append(item)
        else:
            shutil.move(str(item), str(to))
    return left


# ---------------------------------------------------------------- accounts


def _check(agent: str, name: str) -> Path:
    if agent not in AGENTS:
        raise AccountError(f"Accounts are for {', '.join(s.label for s in AGENTS.values())}.")
    if not isinstance(name, str) or not wrap._PROFILE_NAME.fullmatch(name):
        raise AccountError("Names use letters, numbers, - and _ (up to 32 characters).")
    path = wrap.profile_dir(agent, name)
    if path.is_symlink():
        raise AccountError(f"{path} is a link to another folder; Siftctx won't touch it.")
    return path


def _existing(agent: str, name: str) -> Path:
    path = _check(agent, name)
    if not (path / wrap.PROFILE_MARKER).is_file():
        raise AccountError(f"No {AGENTS[agent].label} account named {name!r}")
    cfg = config_dir(agent, name)
    if cfg.is_symlink() or os.path.realpath(cfg) == os.path.realpath(main_dir(agent)):
        raise AccountError(f"{cfg} points at your normal folder; Siftctx won't touch it.")
    return path


def share_state(agent: str, name: str) -> dict[str, str]:
    """key -> on | off | own (the account has its own copy) | unavailable."""
    cfg = config_dir(agent, name)
    out = {}
    for key, (_, items) in AGENTS[agent].share.items():
        pairs = [(main_dir(agent) / i, cfg / i) for i in items]
        ours = [_ours(t, s) for s, t in pairs]
        if any(not ok and _occupied(t) for (_, t), ok in zip(pairs, ours, strict=True)):
            out[key] = "own"
        elif any(ours):
            out[key] = "on"
        elif key != "history" and not any(s.exists() for s, _ in pairs):
            out[key] = "unavailable"
        else:
            out[key] = "off"
    return out


def set_share(agent: str, name: str, key: str, on: bool) -> dict[str, str]:
    _existing(agent, name)
    spec = AGENTS[agent]
    if key not in spec.share:
        raise AccountError(f"{spec.label} can't share {key!r}")
    cfg = config_dir(agent, name)
    cfg.mkdir(mode=0o700, exist_ok=True)
    _, items = spec.share[key]
    pairs = [(main_dir(agent) / i, cfg / i) for i in items]
    if not on:
        dependents = [k for (a, k), need in NEEDS.items() if a == agent and need == key]
        state = share_state(agent, name)
        for dep in dependents:
            if state.get(dep) == "on":
                raise AccountError(
                    f"Stop sharing {dep} first: it relies on shared {key} (see the help text)."
                )
        for source, target in pairs:
            if _ours(target, source):
                _unlink(target)
        return share_state(agent, name)

    need = NEEDS.get((agent, key))
    if need:
        state = share_state(agent, name).get(need)
        if state == "off" and (main_dir(agent) / "settings.json").exists():
            set_share(agent, name, need, True)  # see NEEDS
        elif state == "own" and _cleanup_days(cfg / "settings.json") != _cleanup_days(
            main_dir(agent) / "settings.json"
        ):
            raise AccountError(
                "This account has its own settings.json with a different cleanupPeriodDays, so "
                "it could delete your normal login's older chats. Share settings, or set the "
                "same cleanupPeriodDays in both, then try again."
            )
    if key == "history":
        source, target = pairs[0]
        source.mkdir(parents=True, exist_ok=True)
        if target.is_dir() and _points_at(target) is None and any(target.iterdir()):
            # Chats from the account's first sessions: keep them, in the shared folder.
            clash = _conflicts(target, source)
            if clash:  # nothing is moved unless everything can be
                raise AccountError(
                    f"{len(clash)} chat file(s) in {target} have the same name as one in "
                    f"{source}; move them by hand and try again."
                )
            _merge(target, source)
    pairs = [(s, t) for s, t in pairs if s.exists()]
    if not pairs:
        raise AccountError(f"Nothing to share: {main_dir(agent) / items[0]} doesn't exist.")
    for source, target in pairs:  # check everything before changing anything
        if not _ours(target, source) and _occupied(target):
            raise AccountError(
                f"{target} already exists, so it wasn't replaced. Move it away (or merge "
                f"it into {source}) and try again."
            )
    for source, target in pairs:
        if _ours(target, source):
            continue
        if target.is_dir():
            target.rmdir()  # empty (checked above)
        _link(target, source)
    return share_state(agent, name)


def create(agent: str, name: str) -> Path:
    path = _check(agent, name)
    if name.lower() in AGENTS[agent].reserved:
        raise AccountError(f"{name!r} is one of {AGENTS[agent].label}'s commands; pick another.")
    if path.exists() and not (path / wrap.PROFILE_MARKER).is_file():
        raise AccountError(f"{path} already exists and wasn't made by Siftctx; pick another name.")
    try:
        path = wrap.make_profile_dir(agent, name)
    except SystemExit as exc:
        raise AccountError(str(exc)) from None
    config_dir(agent, name).mkdir(mode=0o700, exist_ok=True)
    return path


def remove(agent: str, name: str) -> None:
    """Delete an account folder (its login and anything not shared). Links are
    removed first, so the files they point at stay."""
    path = _existing(agent, name)
    cfg = config_dir(agent, name)
    for _, items in AGENTS[agent].share.values():
        for item in items:
            if _ours(cfg / item, main_dir(agent) / item):
                _unlink(cfg / item)
    shutil.rmtree(path)  # doesn't follow links or junctions


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def login_info(agent: str, name: str | None = None) -> dict | None:
    """Who an account is logged in as, from the agent's own files (no credentials read).

    Claude Code keeps the signed-in email in .claude.json, Gemini CLI in
    google_accounts.json. Returns None when the agent doesn't say.
    """
    if agent == "claude":
        if name:
            path = wrap.profile_dir(agent, name) / ".claude.json"
        else:
            env = os.environ.get("CLAUDE_CONFIG_DIR")
            path = Path(env) / ".claude.json" if env else Path.home() / ".claude.json"
        try:
            account = json.loads(path.read_text("utf-8")).get("oauthAccount")
        except (OSError, ValueError, AttributeError):
            account = None
        if not isinstance(account, dict):
            account = {}
        email = _text(account.get("emailAddress"))
        return {
            "logged_in": bool(email),
            "email": email,
            "org": _text(account.get("organizationName")),
        }
    if agent == "gemini":
        folder = config_dir(agent, name) if name else main_dir(agent)
        try:
            email = _text(
                json.loads((folder / "google_accounts.json").read_text("utf-8")).get("active")
            )
        except (OSError, ValueError, AttributeError):
            email = None
        return {"logged_in": bool(email), "email": email, "org": None}
    return None


_FOLDERS_CACHE: dict = {}


def recent_folders(limit: int = 15) -> list[str]:
    """Folders Claude Code has been used in, most recent first.

    The paths come from Claude Code's own list in .claude.json; how recent each
    is comes from its session folder (projects/<path with - for symbols>).
    """
    import re

    places = [(Path.home() / ".claude.json", main_dir("claude") / "projects")]
    for n in wrap.list_profiles().get("claude", []):
        folder = wrap.profile_dir("claude", n)
        places.append((folder / ".claude.json", folder / "projects"))
    try:  # .claude.json can be large: re-read only when one of them changes
        key = tuple((str(c), c.stat().st_mtime) for c, _ in places if c.exists())
    except OSError:
        key = None
    if key is not None and _FOLDERS_CACHE.get("key") == key:
        return _FOLDERS_CACHE["folders"][:limit]
    seen: dict[str, float] = {}
    for config, sessions in places:
        try:
            projects = json.loads(config.read_text("utf-8")).get("projects")
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(projects, dict):
            continue
        for path in projects:
            if not (isinstance(path, str) and os.path.isabs(path)):
                continue
            try:
                used = (sessions / re.sub(r"[^A-Za-z0-9]", "-", path)).stat().st_mtime
            except OSError:
                used = 0.0
            seen[path] = max(seen.get(path, 0.0), used)
    folders = [p for p in sorted(seen, key=lambda p: -seen[p]) if os.path.isdir(p)]
    home = str(Path.home())
    if home not in folders:
        folders.append(home)
    _FOLDERS_CACHE.update(key=key, folders=folders)
    return folders[:limit]


def open_in_terminal(agent: str, name: str, folder: str) -> str:
    """The dashboard's Switch button: start this account in a new terminal window."""
    from siftctx import terminal

    if agent not in AGENTS:
        raise AccountError(f"Unknown agent: {agent}")
    if name and name not in wrap.list_profiles().get(agent, []):
        raise AccountError(f"No {AGENTS[agent].label} account called {name!r}.")
    try:
        return terminal.open_window(agent, name, Path(folder))
    except terminal.TerminalError as exc:
        raise AccountError(str(exc)) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise AccountError(f"Couldn't open a terminal: {exc}") from exc


def overview(store=None) -> dict:
    from siftctx import limits

    usage = store.usage_by_account() if store is not None else {}
    accounts = []
    for agent, names in wrap.list_profiles().items():
        spec = AGENTS[agent]
        for name in names:
            accounts.append(
                {
                    "agent": agent,
                    "label": spec.label,
                    "name": name,
                    "folder": str(wrap.profile_dir(agent, name)),
                    "command": login_command(agent, name),
                    "share": share_state(agent, name),
                    "usage": usage.get(f"{agent}:{name}") if spec.tracked else None,
                    "tracked": spec.tracked,
                    "login": login_info(agent, name),
                    "limits": limits.latest(f"{agent}:{name}"),
                }
            )
    return {
        "accounts": accounts,
        "agents": {a: s.label for a, s in AGENTS.items()},
        "share_options": {a: {k: v[0] for k, v in s.share.items()} for a, s in AGENTS.items()},
        "default_usage": {a: usage.get(a) for a in AGENTS},
        "folders": recent_folders(),
        "default_info": {a: {"login": login_info(a), "limits": limits.latest(a)} for a in AGENTS},
    }
