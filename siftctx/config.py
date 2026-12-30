"""User configuration: ~/.siftctx/config.toml (or $SIFTCTX_HOME/config.toml).

Every key is optional. Example:

    [compression]
    enabled = true            # false: forward everything unchanged (`siftctx disable`)
    min_tokens = 400          # leave tool results smaller than this alone
    code_min_tokens = 1500    # source code is folded above this size
    min_saving = 0.2          # replace a result only if it saves 20%+
    protect_recent = 0        # leave the N most recent tool results untouched
    budget_tokens = 0         # >0: compress harder once a request is this big
    protected_tools = ["MyExactTool"]   # added to the built-in list
    prose_model = ""          # "llmlingua" to use LLMLingua-2 (needs the package)
    images = true             # downscale big images (Pillow comes with siftctx)
    image_max_edge = 1568

    [retrieval]
    embeddings = false        # semantic search over originals (needs fastembed)

    [sessions]
    record = false            # keep notes on each coding session (local, no model calls)
    inject = false            # show agents notes on earlier sessions when a new one starts
    after_compaction = false  # after an agent compacts a chat, add a short note of what was done

    [updates]
    auto = true               # check PyPI once a day; install new versions when quiet

    [notifications]
    limits = true             # notify at 80% and 95% of a plan's usage limit

    [steering]
    concise = false           # ask the model for shorter answers
    inject_memories = false   # add saved memories for the project to the system prompt

    [learning]
    detect_corrections = true # notice "don't do X" style corrections for `siftctx learn`

    [[rules]]                 # your own keep/drop rules; repeat for more
    tool = "Bash"             # optional; * and ? allowed
    command = "terraform *"   # optional
    keep = ["^Plan:"]         # regular expressions, matched per line; keep wins
    drop = ["Refreshing state"]

    [upstreams]               # extra providers, reached at /u/<name>/...
    openrouter = "https://openrouter.ai/api"
    local = "http://127.0.0.1:11434"
"""

from __future__ import annotations

import functools
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from siftctx.store import home_dir

SECTIONS = (
    "compression",
    "retrieval",
    "steering",
    "learning",
    "sessions",
    "updates",
    "notifications",
    "upstreams",
    "pricing",
)


@dataclass
class Config:
    compression: dict[str, Any] = field(default_factory=dict)
    retrieval: dict[str, Any] = field(default_factory=dict)
    steering: dict[str, Any] = field(default_factory=dict)
    learning: dict[str, Any] = field(default_factory=dict)
    sessions: dict[str, Any] = field(default_factory=dict)
    updates: dict[str, Any] = field(default_factory=dict)
    notifications: dict[str, Any] = field(default_factory=dict)
    upstreams: dict[str, str] = field(default_factory=dict)
    pricing: dict[str, Any] = field(default_factory=dict)
    rules: Any = field(default_factory=list)  # [[rules]] as written; see siftctx/rules.py
    path: Path | None = None

    @property
    def data(self) -> dict[str, Any]:
        return {s: getattr(self, s) for s in SECTIONS}

    def get(self, section: str, key: str, default: Any = None) -> Any:
        return getattr(self, section, {}).get(key, default)


def config_path() -> Path:
    return home_dir() / "config.toml"


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config(path=path)
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    known = {*SECTIONS, "rules"}
    unknown = set(data) - known
    if unknown:
        print(
            f"siftctx: ignoring unknown config sections {sorted(unknown)} in {path}",
            file=sys.stderr,
        )
    return Config(
        compression=dict(data.get("compression", {})),
        retrieval=dict(data.get("retrieval", {})),
        steering=dict(data.get("steering", {})),
        learning=dict(data.get("learning", {})),
        sessions=dict(data.get("sessions", {})),
        updates=dict(data.get("updates", {})),
        notifications=dict(data.get("notifications", {})),
        upstreams={k: str(v).rstrip("/") for k, v in data.get("upstreams", {}).items()},
        pricing=dict(data.get("pricing", {})),
        rules=data.get("rules", []),
        path=path,
    )


@functools.lru_cache(maxsize=1)
def current() -> Config:
    return load()


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + "}"
    out = []
    for ch in str(v):
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")  # control characters aren't allowed raw
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else _toml_value(key)


def dumps(data: dict[str, dict[str, Any]]) -> str:
    lines = ["# Siftctx settings. Edit freely; see `siftctx config` for every option.", ""]
    for section in SECTIONS:
        values = data.get(section) or {}
        if not values:
            continue
        lines.append(f"[{section}]")
        lines.extend(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in values.items())
        lines.append("")
    rules = data.get("rules") or []
    tables = [("[rules]", rules)] if isinstance(rules, dict) else [("[[rules]]", r) for r in rules]
    for title, rule in tables:
        if not isinstance(rule, dict):
            continue  # e.g. rules = ["x"]: never valid
        lines.append(title)
        lines.extend(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in rule.items())
        lines.append("")
    return "\n".join(lines)


def save(updates: dict[str, dict[str, Any]], path: Path | None = None) -> Path:
    """Merge `updates` into the config file (a backup of the old file is kept)."""
    path = path or config_path()
    current = {}
    if path.exists():
        with open(path, "rb") as fh:
            current = tomllib.load(fh)
        path.with_name(path.name + ".bak").write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8"
        )
    for section, values in updates.items():
        current.setdefault(section, {}).update(values)
    path.write_text(dumps(current), encoding="utf-8")
    globals()["current"].cache_clear()
    return path
