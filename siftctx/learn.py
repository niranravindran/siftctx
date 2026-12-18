"""Learn from corrections, and steer response length.

Corrections: when you tell an agent things like "don't use mocks here" or
"always run the linter first", the proxy notices and saves the sentence.
`siftctx learn` lists what it found; you choose which ones to keep, and they're
added to your project's instructions file (CLAUDE.md, AGENTS.md, GEMINI.md…) or
to shared memory so every agent follows them from then on. Nothing is written
to your files without that command.

Concise mode: with `[steering] concise = true`, a short instruction asking for
shorter prose replies is appended to the system prompt, to cut output tokens.
It is the same text on every request and is never added twice.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from siftctx.store import Store, default_store

# Fixed text, identical on every request, so the provider's prompt cache keeps hitting.
# It only asks for shorter prose; code, commands and tool calls must stay complete.
CONCISE_INSTRUCTION = (
    "Keep prose replies concise: no preamble, no recap of what you just did, no "
    "restating the question. Code, commands and tool calls are unaffected; write them in full."
)

_CORRECTION = re.compile(
    r"\b(don'?t|do not|never|stop|avoid|instead of|rather than|always|make sure|"
    r"remember to|please use|use .{1,40} not|that'?s (wrong|not right|incorrect)|"
    r"i (told|asked) you|you should(n'?t)?|prefer)\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def detect_corrections(text: str) -> list[str]:
    """Sentences from a user message that read like a standing instruction or correction."""
    found = []
    for sentence in _SENTENCE.split(text or ""):
        s = sentence.strip(" -*>\t")
        if not 12 <= len(s) <= 300 or s.startswith(("<", "[", "{", "`")):
            continue
        if s.endswith("?"):
            continue
        if _CORRECTION.search(s):
            found.append(s)
    return found


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\s+", " ", text.lower())).strip()


def record(text: str, project: str = "", agent: str = "", store: Store | None = None) -> int:
    """Record corrections found in one user message. Returns how many were found."""
    store = store or default_store()
    now = time.time()
    found = detect_corrections(text)
    for s in found:
        store.execute(
            "INSERT INTO corrections (first_seen, last_seen, project, agent, text, norm)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(project, norm) DO UPDATE SET last_seen = excluded.last_seen,"
            " count = count + 1",
            (now, now, project, agent, s, _norm(s)),
        )
    return len(found)


def pending(project: str | None = None, store: Store | None = None) -> list[dict]:
    store = store or default_store()
    sql = "SELECT id, project, agent, text, count, last_seen FROM corrections WHERE status = 'new'"
    params: tuple = ()
    if project is not None:
        sql += " AND project = ?"
        params = (project,)
    rows = store.execute(sql + " ORDER BY count DESC, last_seen DESC", params)
    return [
        {"id": r[0], "project": r[1], "agent": r[2], "text": r[3], "count": r[4], "last_seen": r[5]}
        for r in rows
    ]


def set_status(ids: list[int], status: str, store: Store | None = None) -> None:
    store = store or default_store()
    for i in ids:
        store.execute("UPDATE corrections SET status = ? WHERE id = ?", (status, i))


SECTION = "## Preferences learned by Siftctx"


def apply_to_file(texts: list[str], path: Path) -> int:
    """Append preferences under a Siftctx section in an instructions file. Returns lines added."""
    existing = path.read_text() if path.exists() else ""
    new = [t for t in texts if t not in existing]
    if not new:
        return 0
    bullets = "\n".join(f"- {t}" for t in new)
    if SECTION in existing:
        start = existing.index(SECTION) + len(SECTION)
        nxt = existing.find("\n#", start)  # the next heading ends our section
        end = len(existing) if nxt == -1 else nxt + 1
        section = existing[start:end].rstrip("\n")
        tail = existing[end:]
        updated = existing[:start] + section + "\n" + bullets + "\n" + ("\n" + tail if tail else "")
    else:
        sep = (
            ""
            if not existing or existing.endswith("\n\n")
            else ("\n" if existing.endswith("\n") else "\n\n")
        )
        updated = existing + sep + SECTION + "\n\n" + bullets + "\n"
    path.write_text(updated)
    return len(new)
