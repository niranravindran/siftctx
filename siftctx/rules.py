"""Keep/drop rules from config.toml:

    [[rules]]
    tool = "Bash"               # optional, * and ? allowed
    command = "terraform *"     # optional, matched against each part of `a && b; c`
    keep = ["^Plan:"]           # lines with a match always stay
    drop = ["Refreshing state"] # lines with a match go first, and are counted

Keep wins over drop. Error lines and lines matching the user's request are never
dropped, protected tools are never affected, and the original stays retrievable.
See linematch.py for why a pattern can't hang a request.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from typing import Any

from siftctx.compressors import matching_lines
from siftctx.linematch import PatternError, matchers

KEYS = ("tool", "command", "keep", "drop")
MAX_RULES = 50
MAX_PATTERNS = 20  # per keep or drop list
MAX_TOTAL = 100  # patterns in all rules together
MAX_GLOB = 200
MAX_COMMAND = 2000  # characters of a command that are looked at
COMMAND_ARGS = ("command", "cmd")
_PARTS = re.compile(r"&&|\|\||[;\n]")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=\S*\s+")


@dataclass(frozen=True)
class Rule:
    tool: str = ""
    command: str = ""
    keep: tuple[str, ...] = ()
    drop: tuple[str, ...] = ()

    def applies(self, tool: str | None, command: str | None) -> bool:
        if self.tool:
            name = tool or ""
            if not any(_glob(n, self.tool) for n in (name, name.rsplit("__", 1)[-1])):
                return False
        if self.command:
            return any(_glob(part, self.command) for part in command_parts(command or ""))
        return True


@dataclass(frozen=True)
class LineRules:
    """The patterns that apply to one tool result. Hashable: part of the cache key."""

    keep: tuple[str, ...] = ()
    drop: tuple[str, ...] = ()

    def select(self, text: str, terms: frozenset[str]) -> tuple[frozenset[int], frozenset[int]]:
        """Indexes of the lines to keep and to drop."""
        lines = text.split("\n")
        keep = _matching(self.keep, lines)
        drop = _matching(self.drop, lines) - keep
        if drop:
            drop -= set(matching_lines(text, terms))
        return keep, drop


def _matching(patterns: tuple[str, ...], lines: list[str]) -> frozenset[int]:
    found = matchers(patterns)
    if not found:
        return frozenset()
    return frozenset(
        i for i, ln in enumerate(lines) if any(m.search(ln.rstrip("\r")) for m in found)
    )


def _glob(value: str, pattern: str) -> bool:
    if pattern.endswith(" *") and value == pattern[:-2]:
        return True  # "terraform *" also covers a bare `terraform`
    return fnmatch.fnmatchcase(value, pattern)


def command_parts(command: str) -> list[str]:
    """The whole command, and each command of a chain without its VAR=x prefixes."""
    command = command[:MAX_COMMAND]
    parts = [command.strip()]
    for part in _PARTS.split(command):
        part = part.strip()
        while m := _ASSIGNMENT.match(part):
            part = part[m.end() :]
        if part and part not in parts:
            parts.append(part)
    return parts


def command_of(args: Any) -> str | None:
    """The shell command in a tool call's (parsed) arguments."""
    if not isinstance(args, dict):
        return None
    for key in COMMAND_ARGS:
        value = args.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            if len(value) == 3 and value[1] in ("-c", "-lc"):  # ["bash", "-lc", "make"]
                return value[2]
            return " ".join(value)
    return None


def rules_for(rules: tuple[Rule, ...], tool: str | None, command: str | None) -> LineRules | None:
    hits = [r for r in rules if r.applies(tool, command)]
    if not hits:
        return None
    return LineRules(
        tuple(dict.fromkeys(p for r in hits for p in r.keep)),
        tuple(dict.fromkeys(p for r in hits for p in r.drop)),
    )


def parse(raw: Any) -> tuple[tuple[Rule, ...], list[str]]:
    """Valid rules, and a plain sentence for each one that is ignored."""
    if not raw:
        return (), []
    if not isinstance(raw, list):
        return (), ["rules ignored: write each rule under [[rules]], with two brackets"]
    rules, problems, total = [], [], 0
    for n, item in enumerate(raw, 1):
        try:
            if n > MAX_RULES:
                raise ValueError(f"only the first {MAX_RULES} rules are used")
            rule = _parse_one(item)
            total += len(rule.keep) + len(rule.drop)
            if total > MAX_TOTAL:
                raise ValueError(f"more than {MAX_TOTAL} patterns in all rules together")
            rules.append(rule)
        except ValueError as exc:
            problems.append(f"rule {n} ignored: {exc}")
    return tuple(rules), problems


def _parse_one(item: Any) -> Rule:
    if not isinstance(item, dict):
        raise ValueError("write each rule under [[rules]]")
    unknown = sorted(set(item) - set(KEYS))
    if unknown:
        raise ValueError(f"unknown key {unknown[0]!r} (use {', '.join(KEYS)})")
    for key in ("tool", "command"):
        value = item.get(key, "")
        if not isinstance(value, str) or len(value) > MAX_GLOB:
            raise ValueError(f"{key} must be text of at most {MAX_GLOB} characters")
    lists = {}
    for key in ("keep", "drop"):
        value = item.get(key, [])
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(p, str) and p for p in value):
            raise ValueError(f"{key} must be a list of regular expressions")
        if len(value) > MAX_PATTERNS:
            raise ValueError(f"{key} has more than {MAX_PATTERNS} patterns")
        for pattern in value:
            try:
                matchers((pattern,))
            except PatternError as exc:
                raise ValueError(f"{key} pattern {pattern[:80]!r}: {exc}") from None
        lists[key] = tuple(value)
    if not lists["keep"] and not lists["drop"]:
        raise ValueError("it needs keep or drop")
    return Rule(item.get("tool", ""), item.get("command", ""), lists["keep"], lists["drop"])
