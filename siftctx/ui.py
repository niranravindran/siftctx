"""Small helpers for friendly terminal output: colour, symbols, prompts."""

from __future__ import annotations

import os
import sys


def _color_enabled(stream=sys.stdout) -> bool:
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    return hasattr(stream, "isatty") and stream.isatty()


def _wrap(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _color_enabled() else text


def bold(t: str) -> str:
    return _wrap("1", t)


def dim(t: str) -> str:
    return _wrap("2", t)


def green(t: str) -> str:
    return _wrap("32", t)


def yellow(t: str) -> str:
    return _wrap("33", t)


def red(t: str) -> str:
    return _wrap("31", t)


def blue(t: str) -> str:
    return _wrap("34", t)


OK = "✓"
WARN = "!"
FAIL = "✗"


def ok(msg: str) -> None:
    print(f" {green(OK)} {msg}")


def warn(msg: str) -> None:
    print(f" {yellow(WARN)} {msg}")


def fail(msg: str) -> None:
    print(f" {red(FAIL)} {msg}")


def step(msg: str) -> None:
    print(f"\n{bold(msg)}")


def command(cmd: str) -> str:
    return blue(cmd)


def ask(question: str, default: bool = True, assume: bool | None = None) -> bool:
    """Yes/no prompt. `assume` answers without asking (for --yes / non-interactive)."""
    hint = "[Y/n]" if default else "[y/N]"
    if assume is not None:
        print(f"  {question} {dim(hint)} {'yes' if assume else 'no'}")
        return assume
    if not sys.stdin.isatty():
        return default
    while True:
        try:
            answer = input(f"  {question} {dim(hint)} ").strip().lower()
        except EOFError:
            return default
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
