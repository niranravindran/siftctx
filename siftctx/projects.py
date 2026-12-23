"""Find project folders for the dashboard: known to an agent, by name, or by browsing."""

from __future__ import annotations

import json
import os
import string
import tempfile
import tomllib
from pathlib import Path

from siftctx import accounts, wrap

MARKERS = (
    ".git",
    "pyproject.toml",
    "package.json",
    "go.mod",
    "Cargo.toml",
    "CLAUDE.md",
    "AGENTS.md",
    "GEMINI.md",
)
MAX_FOLDERS = 500
# Agents also run in throwaway folders; those aren't projects.
TEMP = tuple({os.path.realpath(p) for p in (tempfile.gettempdir(), "/tmp", "/var/tmp")})


def _agent_dirs(agent: str) -> list[Path]:
    names = wrap.list_profiles().get(agent, [])
    return [accounts.main_dir(agent)] + [accounts.config_dir(agent, n) for n in names]


def _keys(path: Path, parse) -> list[str]:
    """The folder paths an agent's own list has as keys of `projects`."""
    try:
        found = parse(path.read_text("utf-8")).get("projects")
    except (OSError, ValueError, AttributeError):
        return []
    return [p for p in found if isinstance(p, str)] if isinstance(found, dict) else []


def _real(text: str) -> str | None:
    """The folder with links resolved, as the project check reports it. None when it
    isn't a folder, or its name can't be shown (not valid text)."""
    try:
        text.encode("utf-8")
        real = os.path.realpath(text)
    except (OSError, ValueError):
        return None
    return real if os.path.isabs(text) and os.path.isdir(real) else None


def known() -> list[str]:
    """Project folders the agents have been used in: Claude Code's by last use, then
    Codex's and Gemini CLI's (they don't say when). Only paths are read, no content."""
    paths = accounts.recent_folders(limit=100)
    for folder in _agent_dirs("codex"):
        paths += _keys(folder / "config.toml", tomllib.loads)
    for folder in _agent_dirs("gemini"):
        paths += _keys(folder / "projects.json", json.loads)
    skip = {os.path.normcase(os.path.realpath(Path.home()))}
    out = []
    for path in filter(None, map(_real, paths)):
        key = os.path.normcase(path)
        if key in skip or Path(path) == Path(path).parent:
            continue
        skip.add(key)
        if not any(Path(path).is_relative_to(t) for t in TEMP):
            out.append(path)
    return out


def resolve(text: str) -> Path:
    """A folder from what the user typed: a full path, or the name of a known project."""
    if os.path.isabs(text) and os.path.isdir(text):  # as listed, even with a space at the end
        return Path(text)
    text = text.strip()
    try:
        folder = Path(text).expanduser()
    except RuntimeError as exc:  # ~someone who doesn't exist
        raise ValueError("No such user folder.") from exc
    if folder.is_absolute():
        return folder
    name = text.casefold()
    paths = known()
    found = [p for p in paths if Path(p).name.casefold() == name] or [
        p for p in paths if name in Path(p).name.casefold()
    ]
    if len(found) == 1:
        return Path(found[0])
    if found:
        raise ValueError("Several projects match: " + ", ".join(found[:5]))
    raise ValueError(f'No known project called "{text}". Browse for it or enter its full path.')


def _drives() -> list[str]:
    """Windows has one root per drive; elsewhere there is only one."""
    if os.name != "nt":
        return []
    return [d for c in string.ascii_uppercase if os.path.exists(d := f"{c}:\\")]


def browse(text: str = "") -> dict:
    """The folders inside one folder (the home folder by default), hidden ones left out."""
    folder = Path(text).expanduser() if text.strip() else Path.home()
    if not folder.is_absolute():
        raise ValueError("Enter the full path of the folder.")
    folder = folder.resolve()
    names = []
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                try:
                    e.name.encode("utf-8")  # a name that isn't valid text can't be sent
                    if not e.name.startswith(".") and e.is_dir():
                        names.append(e.name)
                except (OSError, ValueError):
                    continue
    except PermissionError as exc:
        raise ValueError(f"Siftctx isn't allowed to read {folder}.") from exc
    except OSError as exc:
        raise ValueError(f"Can't open {folder}.") from exc
    names.sort(key=str.casefold)
    top = folder.parent == folder
    drives = [d for d in _drives() if top and Path(d) != folder]
    return {
        "path": str(folder),
        "parent": None if top else str(folder.parent),
        "folders": [{"name": d, "path": d, "project": False} for d in drives]
        + [
            {
                "name": n,
                "path": str(folder / n),
                "project": any(os.path.exists(folder / n / m) for m in MARKERS),
            }
            for n in names[:MAX_FOLDERS]
        ],
        "more": max(0, len(names) - MAX_FOLDERS),
    }
