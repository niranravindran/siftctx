"""Learn from corrections, and steer response length.

Corrections: when you tell an agent things like "don't use mocks here" or
"always run the linter first", the proxy notices and saves the sentence.
`siftctx learn` lists what it found; you choose which ones to keep, and they're
added to your project's instructions file (CLAUDE.md, AGENTS.md, GEMINI.md…) or
to shared memory so every agent follows them from then on. Nothing is written
to your files without that command.

Only what the person typed should count. The proxy passes in a turn once the
agent has replied to it (see `sessions.settled_turn`), which leaves out prompts
agents send in the background. What still slips through, such as pasted
documents, is hidden when the list is read; stored rows are never deleted.

Concise mode: with `[steering] concise = true`, a short instruction asking for
shorter prose replies is appended to the system prompt, to cut output tokens.
It is the same text on every request and is never added twice.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter, OrderedDict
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
# An unclosed <private> runs to the end of the text.
PRIVATE = re.compile(r"<private>.*?(?:</private>|\Z)", re.IGNORECASE | re.DOTALL)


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


_time_lock = threading.Lock()
_last_time = 0.0


def _next_time() -> float:
    """The time, always later than the last one given out. Sentences are matched to
    their message by it, and Windows clocks can stand still for 15 ms."""
    global _last_time
    with _time_lock:
        _last_time = max(time.time(), _last_time + 1e-5)
        return _last_time


def record(
    text: str,
    project: str = "",
    agent: str = "",
    store: Store | None = None,
    turn: str = "",
) -> int:
    """Record corrections found in one user message. Returns how many were found.

    `turn` identifies the message, so one that is sent again (a retry, or a
    background request that repeats the conversation) counts once. Sentences
    with <private> text are never stored.
    """
    store = store or default_store()
    now = _next_time()
    found = [s for s in detect_corrections(PRIVATE.sub("[private]", text)) if "[private]" not in s]
    if not found or (turn and _seen(f"{store.path}\0{turn}")):
        return 0
    for s in found:
        store.execute(
            "INSERT INTO corrections (first_seen, last_seen, project, agent, text, norm)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(project, norm) DO UPDATE SET last_seen = excluded.last_seen,"
            " count = count + 1",
            (now, now, project, agent, s, _norm(s)),
        )
    return len(found)


_SEEN: OrderedDict[str, None] = OrderedDict()
_SEEN_LOCK = threading.Lock()
_SEEN_MAX = 2048


def _seen(turn: str) -> bool:
    with _SEEN_LOCK:
        known = turn in _SEEN
        _SEEN[turn] = None
        _SEEN.move_to_end(turn)
        while len(_SEEN) > _SEEN_MAX:
            _SEEN.popitem(last=False)
    return known


# ---------------------------------------------------------------- telling typed text from noise

# A message with more corrections than this is almost always a pasted document.
PASTED = 3

_OPENER = re.compile(
    r"^(?:(?:ok(?:ay)?|and|but|also|so|then|no|yes|please|pls|again|btw|hey|now|actually)\b[,:;]?\s*)+",
    re.IGNORECASE,
)
# "When you add a test, never ...": the instruction follows the condition.
_CONDITION = re.compile(
    r"^(?:if|when|whenever|before|after|for|in|on|from now on|next time)\b[^,]{0,80},\s*",
    re.IGNORECASE,
)
_ORDER = re.compile(
    r"^(?:don'?t|do not|never|always|stop|avoid|make sure|remember|prefer|only|use|run|put|write|"
    r"keep|show|send|make|add|call|name|commit|push|test|check|leave|ask|tell|give|explain|read|"
    r"format|return|move|update|set|let|start|create|remove|delete|fix|do|follow|include)\b",
    re.IGNORECASE,
)
_ADDRESSED = re.compile(
    r"\b(?:you (?:should|must|need to|keep|forgot|didn'?t|always|never)|"
    r"i (?:(?:already |just )?(?:told|asked|said)|want|prefer|need|don'?t (?:want|like))|"
    r"we (?:always|never|don'?t|prefer|use)|that'?s (?:wrong|not right|incorrect)|please)\b",
    re.IGNORECASE,
)
# Markdown, code comments, headings and file:line references: copied or written by an agent.
_MARKUP = re.compile(
    r"\*\*|\]\(|\|.*\||\{@|→|^(?://|/\*|\*|#|\$|\\|fix:)|\.\w{1,5}:\d|:$", re.IGNORECASE
)
_NO_TOOLS = re.compile(r"\b(?:don'?t|do not|never) (?:call|use) (?:any )?tools?\b", re.IGNORECASE)


def plausible(text: str) -> bool:
    """Whether a sentence reads like an instruction someone typed to their agent."""
    s = text.replace("\u2019", "'").strip()
    if _MARKUP.search(s) or _NO_TOOLS.search(s) or s.count('"') % 2:
        return False
    s = _OPENER.sub("", s)
    return bool(_ORDER.match(_OPENER.sub("", _CONDITION.sub("", s))) or _ADDRESSED.search(s))


def instructions(text: str) -> list[str]:
    """The instructions in one typed message; none if it looks like a pasted document."""
    found = detect_corrections(text)
    if len(found) > PASTED:
        return []
    return [s for s in found if "[private]" not in s and plausible(s)]


def _rows(project: str | None, store: Store) -> list[dict]:
    """Unreviewed rows, each with `noise`: whether it probably isn't the person's own words."""
    cols = "id, project, agent, text, count, last_seen, first_seen, status"
    every = store.execute(f"SELECT {cols} FROM corrections ORDER BY id")
    # Rows from one message share the time they were first seen.
    batch = Counter(r[6] for r in every)
    # Several sentences always repeated together are a fixed prompt, sent again and again.
    together = Counter((r[6], r[5], r[4]) for r in every if r[4] >= 3)
    return [
        {
            "id": r[0],
            "project": r[1],
            "agent": r[2],
            "text": r[3],
            "count": r[4],
            "last_seen": r[5],
            "noise": batch[r[6]] > PASTED
            or together[(r[6], r[5], r[4])] >= 2
            or not plausible(r[3]),
        }
        for r in every
        if r[7] == "new" and (project is None or r[1] == project)
    ]


def _ranked(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (-r["count"], -r["last_seen"], r["id"]))


def pending(
    project: str | None = None, store: Store | None = None, noise: bool = False
) -> list[dict]:
    """Unreviewed corrections, most repeated first. `noise` includes the hidden ones."""
    rows = [r for r in _rows(project, store or default_store()) if noise or not r["noise"]]
    return [{k: v for k, v in r.items() if k != "noise"} for r in _ranked(rows)]


# ---------------------------------------------------------------- grouping near-duplicates

_FILLER = frozenset(
    "a an the this that these those it its is are be to of for and or so then please pls just ok "
    "okay also you your i we me my us in on at with again now here there when will should must "
    "need make sure remember do any ever".split()
)
_NEGATIVE = frozenset({"dont", "never", "stop", "avoid", "not", "no", "without", "cannot", "cant"})
_CONTRAST = re.compile(r"\b(?:instead of|rather than|not|over)\b")
SIMILAR = 0.7


def _key(text: str) -> tuple[bool, frozenset[str]]:
    """(says not to, the words that matter). "Use X, not Y" marks Y, so it never
    equals "use Y, not X"."""
    s = text.lower().replace("\u2019", "'").replace("do not", "dont").replace("don't", "dont")
    head, *rest = _CONTRAST.split(s, maxsplit=1)
    words: set[str] = set()
    negative = False
    for part, mark in ((head, ""), *((r, "-") for r in rest)):
        for w in re.findall(r"[a-z0-9_]+(?:[./-][a-z0-9_]+)*", part):
            if w in _NEGATIVE:
                negative = negative or not mark
            elif w not in _FILLER and w != "always":
                stem = w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
                words.add(mark + stem)
    return negative, frozenset(words)


def _same(a: tuple[bool, frozenset], b: tuple[bool, frozenset]) -> bool:
    if a[0] != b[0] or not a[1] or not b[1]:
        return False
    if any(w.startswith("-") or any(c.isdigit() for c in w) for w in a[1] ^ b[1]):
        return False  # a different alternative, version or number
    return len(a[1] & b[1]) / len(a[1] | b[1]) >= SIMILAR


def group(rows: list[dict]) -> list[dict]:
    """Near-duplicate rows of a project as one entry each, most repeated first.

    `text` is the most repeated wording, `variants` the others, `count` the total
    and `ids` every row in the group.
    """
    groups: list[tuple[tuple, list[dict]]] = []
    for r in _ranked(rows):
        key = _key(r["text"])
        for lead, members in groups:
            if members[0]["project"] == r["project"] and _same(lead, key):
                members.append(r)
                break
        else:
            groups.append((key, [r]))
    out = [
        {
            "id": m[0]["id"],
            "ids": sorted(r["id"] for r in m),
            "text": m[0]["text"],
            "variants": [r["text"] for r in m[1:]],
            "count": sum(r["count"] for r in m),
            "project": m[0]["project"],
            "agent": m[0]["agent"],
            "last_seen": max(r["last_seen"] for r in m),
        }
        for _, m in groups
    ]
    return _ranked(out)


def patterns(project: str | None = None, store: Store | None = None) -> list[dict]:
    """Things the person keeps telling their agents: see `group`. None means every project."""
    return group(pending(project, store))


def set_status(ids: list[int], status: str, store: Store | None = None) -> None:
    store = store or default_store()
    for i in ids:
        store.execute("UPDATE corrections SET status = ? WHERE id = ?", (status, i))


SECTION = "## Preferences learned by Siftctx"


def apply_to_file(texts: list[str], path: Path) -> int:
    """Append preferences under a Siftctx section in an instructions file. Returns lines added."""
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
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
    path.write_text(updated, encoding="utf-8")
    return len(new)
