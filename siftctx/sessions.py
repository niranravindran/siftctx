"""Session notes: what each coding session did, recorded by the proxy.

Agents resend the whole conversation on every request, so the note for a
session is rebuilt from the latest request alone: what the person asked, which
files were read or edited, which commands ran and the error lines they printed,
and the agent's last answer. No model is called and nothing leaves the machine.

A session is identified by its first user message (it never changes as the
conversation grows), the agent and the project.

With `[sessions] inject = true`, the first request of a new session gets a
short index of earlier sessions in the same project. That text is stored with
the session and reused on every later request, so the prompt cache keeps
hitting. Agents read details with the `siftctx_sessions` MCP tool.

With `[sessions] after_compaction = true`, a conversation the agent has just
compacted gets one short note built from what was recorded before: instructions,
files edited and errors still open. It is stored and reused the same way.

Text inside <private>...</private> is never stored.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any

from siftctx import learn, tokens
from siftctx.compressors import IMPORTANT
from siftctx.learn import PRIVATE as _PRIVATE
from siftctx.store import Store, default_store, fts_query

EDIT_TOOLS = frozenset(
    {
        "Edit",
        "MultiEdit",
        "Write",
        "NotebookEdit",
        "apply_patch",
        "edit",
        "write",
        "write_file",
        "create",
        "replace",
        "str_replace_editor",
        "str_replace_based_edit_tool",
    }
)
READ_TOOLS = frozenset({"Read", "NotebookRead", "view", "read", "read_file", "read_many_files"})
SHELL_TOOLS = frozenset(
    {"Bash", "bash", "shell", "exec_command", "run_shell_command", "local_shell", "terminal"}
)
PATH_KEYS = ("file_path", "path", "filePath", "notebook_path", "absolute_path", "file")

# Blocks agents inject into user turns (reminders, AGENTS.md, environment), not typed text.
_INJECTED = re.compile(
    r"<(system-reminder|user_instructions|environment_context|user-prompt-submit-hook|"
    r"command-[\w-]+|local-command-[\w-]+|ide_[\w]+)(?:\s[^<>]*)?>.*?</\1>",
    re.DOTALL,
)
_WRAPPED = re.compile(r"^<([\w-]+)(?:\s[^<>]*)?>.*</\1>$", re.DOTALL)  # a whole turn inside one tag
# Setup text Gemini CLI sends as the first user turn of every session.
_PREAMBLES = ("This is the Gemini CLI.",)
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.MULTILINE)

MAX_ASKS = 10
MAX_FILES = 25
MAX_COMMANDS = 15
MAX_ERRORS = 8
MAX_INSTRUCTIONS = 12
MAX_OPEN = 6  # commands whose errors are still open
COMPACTED_TOKENS = 500
INDEX_SESSIONS = 5


def _clean(text: str, limit: int) -> str:
    text = _PRIVATE.sub("[private]", text or "")
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _short(name: Any) -> str:
    return str(name or "").rsplit("__", 1)[-1]


def typed_text(text: str) -> str:
    """What the person typed in a user turn: injected blocks and setup text removed."""
    text = _INJECTED.sub("", text or "").strip()
    if not text or _WRAPPED.match(text) or text.startswith(_PREAMBLES):
        return ""
    return text


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text_of(p) for p in content)
    if isinstance(content, dict):
        for key in ("text", "output", "content"):
            if isinstance(content.get(key), (str, list)):
                return _text_of(content[key])
        return json.dumps(content, ensure_ascii=False, sort_keys=True)
    return ""


def _args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return {"input": raw}
        return value if isinstance(value, dict) else {"input": raw}
    return {}


# ---------------------------------------------------------------- reading conversations


def events(conv: list, key: str) -> list[tuple]:
    """Flatten any supported wire format into (kind, ...) events, in order.

    ("user", text) · ("assistant", text) · ("call", id, name, args) · ("result", id, text)
    A message's text blocks are joined into one event, so a <private> span that
    crosses blocks is still removed and one message counts as one turn.
    """
    out: list[tuple] = []
    for item in conv:
        if not isinstance(item, dict):
            continue
        try:
            _item_events(item, key, out)
        except (AttributeError, TypeError):  # an unexpected shape: skip just this item
            continue
    return out


def _item_events(item: dict, key: str, out: list[tuple]) -> None:
    texts: list[str] = []
    if key == "contents":  # Gemini
        role = "user" if item.get("role") == "user" else "assistant"
        for part in item.get("parts") or []:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str):
                texts.append(part["text"])
            fc = part.get("functionCall")
            if isinstance(fc, dict):
                out.append(("call", fc.get("name"), fc.get("name"), _args(fc.get("args"))))
            fr = part.get("functionResponse")
            if isinstance(fr, dict):
                out.append(("result", fr.get("name"), _text_of(fr.get("response"))))
        if texts:
            out.append((role, "\n".join(texts)))
        return
    kind = str(item.get("type") or ("message" if "role" in item else ""))
    if key == "input" and kind != "message":  # OpenAI Responses (Codex)
        if kind.endswith("_call_output"):
            out.append(("result", item.get("call_id"), _text_of(item.get("output"))))
        elif kind == "local_shell_call":
            action = item.get("action") or {}
            out.append(
                ("call", item.get("call_id"), "local_shell", {"command": action.get("command")})
            )
        elif kind.endswith("_call"):
            raw = item.get("arguments", item.get("input"))
            out.append(("call", item.get("call_id"), item.get("name") or kind, _args(raw)))
        return
    role = item.get("role")
    content = item.get("content")
    if role == "tool":  # OpenAI Chat tool result
        out.append(("result", item.get("tool_call_id"), _text_of(content)))
        return
    if role not in ("user", "assistant"):
        return
    for call in item.get("tool_calls") or []:  # OpenAI Chat
        if isinstance(call, dict):
            fn = call.get("function") or {}
            out.append(("call", call.get("id"), fn.get("name"), _args(fn.get("arguments"))))
    if isinstance(content, str):
        texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype in ("text", "input_text", "output_text"):
                texts.append(block.get("text") or "")
            elif btype == "tool_use":
                out.append(("call", block.get("id"), block.get("name"), _args(block.get("input"))))
            elif btype == "tool_result":
                out.append(("result", block.get("tool_use_id"), _text_of(block.get("content"))))
    if texts:
        out.append((role, "\n".join(texts)))


# How agents start a conversation they have compacted (checked against the requests
# Claude Code 2.1.357 and Codex 0.172.0 send).
_CLAUDE_COMPACTED = re.compile(
    r"^(?:<[\w-]+/>\s*)?This session is being continued from a previous conversation "
    r"that ran out of context\."
)
_CODEX_COMPACTED = (
    "Another language model started to solve this problem and produced a summary of its "
    "thinking process."
)


def _is_agent_item(item: Any) -> bool:
    """The agent's side of a conversation: replies, tool calls, reasoning."""
    if not isinstance(item, dict):
        return False
    if "role" in item:
        return item["role"] in ("assistant", "model")
    kind = str(item.get("type") or "")
    return bool(kind) and not kind.endswith("_output") and "compaction" not in kind


def _codex_marker(item: Any) -> str:
    """The summary Codex puts in a compacted conversation, or "".

    A user message with a fixed opening, or, when the provider does the
    compacting, a `compaction` item with encrypted content.
    """
    if not isinstance(item, dict):
        return ""
    if item.get("type") in ("compaction", "context_compaction"):
        sealed = item.get("encrypted_content")
        return sealed if isinstance(sealed, str) else ""
    if item.get("role") == "user":
        text = _text_of(item.get("content")).lstrip()
        if text.startswith(_CODEX_COMPACTED):
            return text
    return ""


def compaction_marker(conv: list, key: str) -> str:
    """Text that identifies the compaction a conversation starts from, or "".

    Agents send it unchanged with every later request, until they compact again.
    """
    if key == "input":
        for item in reversed(conv):  # Codex keeps earlier user messages before it
            marker = _codex_marker(item)
            if marker:
                return marker
        return ""
    if key != "messages":
        return ""
    for item in conv:  # Claude Code: the first thing in the first user message
        if isinstance(item, dict) and item.get("role") == "user":
            text = typed_text(_text_of(item.get("content")))
            return text if _CLAUDE_COMPACTED.match(text) else ""
    return ""


def _typed_in(item: dict, key: str) -> str:
    """What the person typed in one user item, leaving out everything agents add to it."""
    content = item.get("parts") if key == "contents" else item.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
    texts = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "tool_result" or "functionResponse" in b:
            return ""  # text next to a tool result comes from the agent (a loaded skill...)
        text = b.get("text")
        if isinstance(text, str) and b.get("type", "text") in ("text", "input_text"):
            texts.append(text)
    joined = "\n".join(texts)
    if "<command-name>" in joined and "<local-command-" not in joined:
        return ""  # a slash command: the rest is the command's own prompt
    kept = []
    for text in texts:
        start = text.lstrip()
        if start.startswith("<") and not start.lower().startswith("<private>"):
            continue
        if start.startswith(("[Request interrupted", "# AGENTS.md instructions")):
            continue
        if not _CLAUDE_COMPACTED.match(start) and not start.startswith(_CODEX_COMPACTED):
            kept.append(typed_text(text))
    return "\n".join(t for t in kept if t)


def settled_turn(conv: list, key: str) -> tuple[str, int]:
    """(text, n): what the person typed in the latest turn the agent has replied to.

    `n` is how many earlier turns had the same text. Agents also send prompts of
    their own as a last user message: to compact, to suggest a next prompt, to
    title the chat. Those are dropped again, so they never have a reply after
    them; waiting for the reply tells them apart without knowing their wording.
    """
    end = len(conv)
    while end and not _is_agent_item(conv[end - 1]):
        end -= 1
    while end and _is_agent_item(conv[end - 1]):
        end -= 1
    start = end
    while start and not _is_agent_item(conv[start - 1]):
        if _codex_marker(conv[start - 1]):
            break  # what comes before was kept from the old conversation
        start -= 1

    def typed(items: list) -> list[str]:
        users = (i for i in items if isinstance(i, dict) and i.get("role") == "user")
        return [t for t in (_typed_in(i, key) for i in users) if t]

    text = "\n".join(typed(conv[start:end]))
    if not text or not learn.detect_corrections(text):
        return "", 0
    return text, sum(t == text for t in typed(conv[:start]))


def last_typed(conv: list, key: str) -> str:
    """What the person typed in the last item, replied to or not."""
    last = conv[-1] if conv else None
    if not isinstance(last, dict) or last.get("role") != "user":
        return ""
    return _typed_in(last, key)


def session_key(conv: list, key: str, agent: str, project: str, client_id: str = "") -> str | None:
    """Stable id for a conversation.

    Hashes the first thing the person typed (not markers like `cache_control`
    that move between turns, or reminders and setup text every session starts
    with), plus the conversation id the agent sends when there is one, so two
    sessions that both start with the same slash command stay apart. Codex keeps
    the first message when it compacts, so there the summary is used instead.
    """
    marker = compaction_marker(conv, key) if key == "input" else ""
    if marker:
        raw = f"{agent}\0{project}\0{client_id}\0compacted\0{marker}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]
    for item in conv:
        evs: list[tuple] = []
        if isinstance(item, dict):
            try:
                _item_events(item, key, evs)
            except (AttributeError, TypeError):
                continue
        for ev in evs:
            if ev[0] == "user":
                first = typed_text(ev[1])
                if first:
                    raw = f"{agent}\0{project}\0{client_id}\0{first}"
                    return hashlib.sha256(raw.encode()).hexdigest()[:16]
    return None


_CLIENT_SESSION = re.compile(
    r"session(?:_?id)?[\"'_:=\s]*([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


# The folder an agent says it runs in: Claude Code's environment notes, Codex's
# <environment_context>.
_WORKDIR = re.compile(
    r"(?:^|\n)[ \t]*(?:- )?(?:Primary w|W)orking directory: ([^\n]+)|<cwd>([^<\n]+)</cwd>"
)
# In a user turn only blocks the agent adds count: a pasted log can hold the same line.
_SETUP_BLOCK = re.compile(
    r"<(environment_context|env|system-reminder)(?:\s[^<>]*)?>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)


def project_from_request(payload: dict, conv: list) -> str:
    """The project (folder name) an agent's own setup text names, or "".

    Used when no project header is sent, e.g. IDE extensions. Reads the system
    prompt and what comes before the agent's first reply or tool call. That part
    is complete on the first request, so the answer (and anything added to the
    prompt because of it) stays the same as the conversation grows.
    """
    sources = [(payload.get("system"), True), (payload.get("instructions"), True)]
    for item in conv:
        role = item.get("role") if isinstance(item, dict) else None
        if role not in ("user", "system", "developer"):
            break  # a reply, tool call, tool result or reasoning
        sources.append((item.get("content"), role != "user"))
    for source, trusted in sources:
        if isinstance(source, list):
            source = "\n".join(
                p["text"] for p in source if isinstance(p, dict) and isinstance(p.get("text"), str)
            )
        if not isinstance(source, str):
            continue
        if not trusted:
            source = "\n".join(m.group(2) for m in _SETUP_BLOCK.finditer(source))
        m = _WORKDIR.search(source)
        if m:
            path = (m.group(1) or m.group(2)).strip()
            return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return ""


def client_conversation_id(payload: dict) -> str:
    """The conversation id an agent puts in its request, if any.

    Claude Code includes `session_<uuid>` in `metadata.user_id`; Codex sends a
    per-conversation `prompt_cache_key`.
    """
    meta = payload.get("metadata")
    if isinstance(meta, dict) and isinstance(meta.get("user_id"), str):
        m = _CLIENT_SESSION.search(meta["user_id"])
        if m:
            return m.group(1)
    key = payload.get("prompt_cache_key")
    return key if isinstance(key, str) else ""


# Commands that print other text: an "error" in what they show isn't their own.
_SHOWS_TEXT = re.compile(
    r"^(?:bash -l?c )?[\"']?(?:cd [^&;]+(?:&&|;)\s*)?"
    r"(?:rg|grep|cat|sed|awk|head|tail|less|ls|find|jq|git (?:log|diff|show|grep|status|blame))\b"
)
_NONE_FAILED = re.compile(r"\b(?:0|no) (?:errors?|failed|failures?|failing|warnings?)\b", re.I)
_JUST_WARNING = re.compile(r"\bwarn(?:ing)?s?\b", re.IGNORECASE)


class _Summary:
    """Builds a note from events. Fed incrementally: agents only append to a conversation."""

    def __init__(self) -> None:
        self.asks: list[str] = []
        self.read: list[str] = []
        self.edited: list[str] = []
        self.commands: list[str] = []
        self.command_count = 0
        self.errors: list[str] = []
        self.calls: dict[Any, str] = {}
        self.instructions: list[str] = []
        self.open: dict[str, list[str]] = {}  # command -> errors it printed when last run
        self.cmds: dict[Any, str] = {}
        self.last_answer = ""
        self.tool_calls = 0

    @staticmethod
    def _add(seq: list[str], value: str, cap: int) -> None:
        if value and value not in seq:
            seq.append(value)
            del seq[:-cap]

    def feed(self, ev: tuple) -> None:
        if ev[0] == "user":
            cleaned = _clean(typed_text(ev[1]), 300)
            if cleaned and cleaned != "[private]":
                self.asks.append(cleaned)
            typed = typed_text(ev[1])
            if not _CLAUDE_COMPACTED.match(typed) and not typed.startswith(_CODEX_COMPACTED):
                for s in learn.instructions(_PRIVATE.sub("[private]", typed)):
                    self._add(self.instructions, _clean(s, 300), MAX_INSTRUCTIONS)
        elif ev[0] == "assistant":
            if ev[1] and ev[1].strip():
                self.last_answer = _clean(ev[1], 500)
        elif ev[0] == "call":
            self._call(ev[1], _short(ev[2]), ev[3])
        elif ev[0] == "result" and self.calls.get(ev[1]) in SHELL_TOOLS:
            # Remove private spans before splitting, so multi-line ones go too.
            failed: list[str] = []
            for line in _PRIVATE.sub("[private]", ev[2]).splitlines():
                if line.strip() and IMPORTANT.search(line):
                    cleaned = _clean(line.strip(), 200)
                    self._add(self.errors, cleaned, MAX_ERRORS)
                    if len(failed) < 3 and IMPORTANT.search(
                        _JUST_WARNING.sub("", _NONE_FAILED.sub("", line))
                    ):
                        failed.append(cleaned)
            cmd = self.cmds.pop(ev[1], "")
            if cmd and not _SHOWS_TEXT.match(cmd):
                self.open.pop(cmd, None)  # the same command ran again: only its last result counts
                if failed:
                    self.open[cmd] = failed
                    while len(self.open) > MAX_OPEN:
                        del self.open[next(iter(self.open))]

    def _call(self, cid: Any, short: str, args: dict) -> None:
        self.tool_calls += 1
        self.calls[cid] = short
        paths = [str(args[k]) for k in PATH_KEYS if isinstance(args.get(k), str)]
        if short == "apply_patch":
            patch = args.get("input") or args.get("patch") or ""
            paths += _PATCH_FILE.findall(patch if isinstance(patch, str) else "")
        target = self.edited if short in EDIT_TOOLS else self.read if short in READ_TOOLS else None
        if target is not None:
            for p in paths:
                self._add(target, _clean(p, 200), MAX_FILES)
        if short not in SHELL_TOOLS:
            return
        cmd = args.get("command", args.get("cmd", ""))
        if isinstance(cmd, list) and cmd and cmd[0] == "apply_patch":  # Codex, via the shell
            for p in _PATCH_FILE.findall("\n".join(str(c) for c in cmd[1:])):
                self._add(self.edited, _clean(p, 200), MAX_FILES)
            cmd = "apply_patch"
        if isinstance(cmd, list):
            cmd = " ".join(str(c) for c in cmd)
        if isinstance(cmd, str) and cmd.strip():
            self.command_count += 1
            self.commands.append(_clean(cmd, 160))
            self.cmds[cid] = self.commands[-1]
            del self.commands[:-MAX_COMMANDS]

    def note(self) -> dict:
        return {
            "asks": self.asks[-MAX_ASKS:],
            "first_ask": self.asks[0] if self.asks else "",
            "read": list(self.read),
            "edited": list(self.edited),
            "commands": list(self.commands),
            "command_count": self.command_count,
            "errors": list(self.errors),
            "instructions": list(self.instructions),
            "open": [{"command": c, "lines": list(e)} for c, e in self.open.items()],
            "tool_calls": self.tool_calls,
            "turns": len(self.asks),
            "last_answer": self.last_answer,
        }


def summarize(conv: list, key: str) -> dict:
    """What the session did so far, from the conversation alone."""
    acc = _Summary()
    for ev in events(conv, key):
        acc.feed(ev)
    return acc.note()


def _turns(n: int) -> str:
    return f"{n} turn" if n == 1 else f"{n} turns"


def _useful(note: dict) -> bool:
    return note["tool_calls"] > 0 or note["turns"] >= 2


def render(row: dict) -> str:
    """A session note as plain text (dashboard, CLI, MCP tool and search index)."""
    n = row["note"]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(row["started"]))
    end = time.strftime("%H:%M", time.localtime(row["updated"]))
    lines = [
        f"Session {row['id']} · {when}–{end} · {row['agent'] or 'agent'}"
        f"{' · ' + row['project'] if row['project'] else ''} · {_turns(n['turns'])}"
    ]
    if n["asks"]:
        lines.append("Asked:")
        lines += [f"- {a}" for a in n["asks"]]
    if n.get("instructions"):
        lines.append("Instructions you gave:")
        lines += [f"- {i}" for i in n["instructions"]]
    if n["edited"]:
        lines.append("Edited: " + ", ".join(n["edited"]))
    if n["read"]:
        lines.append("Read: " + ", ".join(n["read"]))
    if n["commands"]:
        lines.append(f"Commands ({n['command_count']}, latest last):")
        lines += [f"- {c}" for c in n["commands"]]
    if n["errors"]:
        lines.append("Error lines seen:")
        lines += [f"- {e}" for e in n["errors"]]
    if n["last_answer"]:
        lines.append("Last answer: " + n["last_answer"])
    return "\n".join(lines)


# ---------------------------------------------------------------- storage


def _row(r: tuple) -> dict:
    return {
        "id": r[0],
        "project": r[1],
        "agent": r[2],
        "started": r[3],
        "updated": r[4],
        "title": r[5],
        "note": json.loads(r[6]),
    }


_COLS = "id, project, agent, started, updated, title, note"


def observe(
    conv: list,
    key: str,
    agent: str,
    project: str,
    store: Store | None = None,
    inject: bool = False,
    has_tools: bool = True,
    client_id: str = "",
    after_compaction: bool = False,
    subagent: str = "",
) -> str:
    """Record or update the session for this request, and return the context to inject.

    The context is decided once, when the session is first seen, and only for a
    session's first turn of an agent conversation (`has_tools`): helper calls like
    title generation, and sessions already under way when recording was turned on,
    get none. Every later request returns the same stored text. A deleted session
    keeps its context but is never recorded again.

    With `after_compaction`, a conversation that starts from a compaction also gets
    a note on what came before (see `compacted_text`), decided once in the same way.
    `subagent` keeps sub-agents, which share the client's conversation id, apart.
    """
    store = store or default_store()
    own_id = f"{client_id}\0{subagent}" if subagent else client_id
    sid = session_key(conv, key, agent, project, own_id)
    if not sid:
        return ""
    if not has_tools:  # a helper call (title, topic...): never records or claims a session
        rows = store.execute("SELECT context, compacted FROM sessions WHERE id = ?", (sid,))
        return _added(*rows[0], inject, after_compaction) if rows else ""
    client = _client_key(agent, client_id, subagent)
    note = _progress(sid, conv, key)
    note_json = json.dumps(note, ensure_ascii=False)
    now = time.time()
    fresh = note["turns"] <= 1 and note["tool_calls"] == 0
    first_context = index_text(project, exclude=sid, store=store) if inject and fresh else ""
    row = store.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,))
    if not row:
        compacted = ""
        if client and compaction_marker(conv, key):
            earlier = _earlier(client, sid, store)
            if after_compaction:
                compacted = compacted_text(earlier)
            if earlier:
                project = project or earlier[-1]["project"]
                if inject:  # keep the list it already had, so the system prompt stays the same
                    first_context = store.execute(
                        "SELECT context FROM sessions WHERE id = ?", (earlier[-1]["id"],)
                    )[0][0]
        # Insert-or-keep, then read back: concurrent first requests all get the stored text.
        store.execute(
            "INSERT INTO sessions (id, project, agent, started, updated, title, note, useful,"
            " context, client, compacted) VALUES (?, ?, ?, ?, ?, '', '{}', 0, ?, ?, ?)"
            " ON CONFLICT(id) DO NOTHING",
            (sid, project, agent, now, now, first_context, client, compacted),
        )
    context, compacted, deleted, stored_note, started = store.execute(
        "SELECT context, compacted, deleted, note, started FROM sessions WHERE id = ?", (sid,)
    )[0]
    if started == now:
        _prune(now, store)
    if not deleted and stored_note != note_json:
        useful = 1 if _useful(note) else 0
        store.execute(
            "UPDATE sessions SET updated = ?, title = ?, note = ?, useful = ?, client = ?"
            " WHERE id = ?",
            (now, _clean(note["first_ask"], 100), note_json, useful, client, sid),
        )
        store.execute("DELETE FROM sessions_fts WHERE id = ?", (sid,))
        if useful:
            store.execute(
                "INSERT INTO sessions_fts (id, text) VALUES (?, ?)",
                (sid, render(get(sid, store=store))),
            )
    return _added(context, compacted, inject, after_compaction)


def _added(context: str, compacted: str | None, inject: bool, after_compaction: bool) -> str:
    parts = [context if inject else "", (compacted or "") if after_compaction else ""]
    return "\n\n".join(p for p in parts if p)


def _client_key(agent: str, client_id: str, subagent: str) -> str:
    """Links the notes of one agent conversation across compactions; "" if it has no id."""
    if not client_id:
        return ""
    return hashlib.sha256(f"{agent}\0{client_id}\0{subagent}".encode()).hexdigest()[:16]


def _earlier(client: str, sid: str, store: Store) -> list[dict]:
    rows = store.execute(
        f"SELECT {_COLS} FROM sessions WHERE client = ? AND id != ? AND useful = 1"
        " AND deleted = 0 ORDER BY started, id",
        (client, sid),
    )
    return [_row(r) for r in rows]


def _is_summary(ask: str) -> bool:
    return bool(_CLAUDE_COMPACTED.match(ask)) or ask.startswith(_CODEX_COMPACTED)


def compacted_text(rows: list[dict], limit: int = COMPACTED_TOKENS) -> str:
    """What was recorded before a compaction, oldest note first, in at most `limit` tokens."""
    asks: list[str] = []
    told: list[str] = []
    edited: list[str] = []
    still_open: dict[str, list[str]] = {}
    for r in rows:
        n = r["note"]
        own = [n["first_ask"], *n["asks"]] if n["turns"] > len(n["asks"]) else list(n["asks"])
        if n.get("unanswered"):  # most likely the agent's own request for a summary
            own = own[: -n["unanswered"]]
        asks += [a for a in own if not _is_summary(a)]
        for seq, new in ((told, n.get("instructions", [])), (edited, n["edited"])):
            for value in new:
                if value in seq:
                    seq.remove(value)
                seq.append(value)
        # An earlier error is only still open if its command hasn't run since.
        if n["command_count"] > len(n["commands"]):
            still_open.clear()
        for cmd in n["commands"]:
            still_open.pop(cmd, None)
        still_open.update({o["command"]: o["lines"] for o in n.get("open", [])})
    if not (told or edited or still_open):
        return ""  # nothing the agent's own summary is likely to have missed

    head = (
        "Notes from before this conversation was compacted, recorded by Siftctx. "
        f'For more, call the siftctx_sessions tool with session_id="{rows[-1]["id"]}".'
    )
    sections = [
        ("First request:", asks[:1], 1),
        ("Instructions the user gave (latest first):", told[::-1], 8),
        (
            "Errors from commands that haven't run without errors since:",
            [f"{c}: {' / '.join(e)}" for c, e in reversed(still_open.items())],
            5,
        ),
        ("Files edited (latest first):", edited[::-1], MAX_FILES),
    ]
    out = [head]
    used = tokens.count_text(head)
    for title, values, most in sections:
        lines: list[str] = []
        for v in values[:most]:
            line = "- " + _clean(v, 240)
            cost = tokens.count_text(line) + 1 + (0 if lines else tokens.count_text(title) + 1)
            if used + cost > limit - 12:  # room for the last "not listed" line
                break
            used += cost
            lines.append(line)
        if lines:
            left = len(values) - len(lines)
            out += [title, *lines] + ([f"- ({left} more not listed)"] if left else [])
            used += 8 if left else 0
    return "\n".join(out)


PRUNE_EMPTY_AFTER = 2 * 86400  # rows that never became a real session
PRUNE_DELETED_AFTER = 90 * 86400  # deleted sessions stay deleted if resumed within this


def _prune(now: float, store: Store) -> None:
    store.execute(
        "DELETE FROM sessions WHERE useful = 0 AND deleted = 0 AND updated < ?",
        (now - PRUNE_EMPTY_AFTER,),
    )
    store.execute(
        "DELETE FROM sessions WHERE deleted = 1 AND updated < ?", (now - PRUNE_DELETED_AFTER,)
    )


_PROGRESS: OrderedDict[str, tuple[int, _Summary]] = OrderedDict()
_PROGRESS_LOCK = threading.Lock()
_PROGRESS_MAX = 256


def _progress(sid: str, conv: list, key: str) -> dict:
    """The note for this request, parsing only items added since the last one.

    Progress is kept up to the agent's latest reply. What follows may be a prompt
    the agent sends in the background and then drops, so it's read again next time.
    """
    settled = len(conv)
    while settled and not _is_agent_item(conv[settled - 1]):
        settled -= 1
    with _PROGRESS_LOCK:
        seen, acc = _PROGRESS.get(sid, (0, None))
    if acc is None or seen > settled:  # new, or the conversation was rewritten
        seen, acc = 0, _Summary()
    else:
        acc = copy.deepcopy(acc)
    for ev in events(conv[seen:settled], key):
        acc.feed(ev)
    with _PROGRESS_LOCK:
        _PROGRESS[sid] = (settled, acc)
        _PROGRESS.move_to_end(sid)
        while len(_PROGRESS) > _PROGRESS_MAX:
            _PROGRESS.popitem(last=False)
    if settled == len(conv):
        return acc.note()
    told = list(acc.instructions)
    answered = len(acc.asks)
    acc = copy.deepcopy(acc)
    for ev in events(conv[settled:], key):
        acc.feed(ev)
    note = acc.note()
    if answered and len(acc.asks) > answered:
        note["instructions"] = told
        note["unanswered"] = len(acc.asks) - answered
    return note


def index_text(project: str, exclude: str = "", store: Store | None = None) -> str:
    """Short index of the latest sessions in a project, for the start of a new one."""
    rows = recent(project, INDEX_SESSIONS + 1, store=store)
    rows = [r for r in rows if r["id"] != exclude][:INDEX_SESSIONS]
    if not rows:
        return ""
    lines = []
    for r in rows:
        n = r["note"]
        bits = [_turns(n["turns"])]
        if n["edited"]:
            bits.append("edited " + ", ".join(p.rsplit("/", 1)[-1] for p in n["edited"][:4]))
        if n["errors"]:
            bits.append(f"{len(n['errors'])} error lines")
        day = time.strftime("%Y-%m-%d", time.localtime(r["updated"]))
        title = r["title"] or "(no request text)"
        lines.append(f"- {r['id']} · {day} · {r['agent']}: {title} ({'; '.join(bits)})")
    return (
        "Earlier sessions in this project (notes recorded by Siftctx). For details, "
        "call the siftctx_sessions tool with a session id or a search query:\n" + "\n".join(lines)
    )


def recent(project: str | None, limit: int = 20, store: Store | None = None) -> list[dict]:
    store = store or default_store()
    if project is None:
        rows = store.execute(
            f"SELECT {_COLS} FROM sessions WHERE useful = 1 ORDER BY updated DESC LIMIT ?",
            (limit,),
        )
    else:
        rows = store.execute(
            f"SELECT {_COLS} FROM sessions WHERE useful = 1 AND project = ?"
            " ORDER BY updated DESC LIMIT ?",
            (project, limit),
        )
    return [_row(r) for r in rows]


def search(
    query: str, project: str | None = None, limit: int = 10, store: Store | None = None
) -> list[dict]:
    store = store or default_store()
    match = fts_query(query)
    if not match:
        return []
    sql = (
        f"SELECT {', '.join('s.' + c.strip() for c in _COLS.split(','))} FROM sessions_fts f"
        " JOIN sessions s ON s.id = f.id WHERE sessions_fts MATCH ? AND s.useful = 1"
    )
    params: list = [match]
    if project is not None:
        sql += " AND s.project = ?"
        params.append(project)
    sql += " ORDER BY bm25(sessions_fts) LIMIT ?"
    params.append(limit)
    return [_row(r) for r in store.execute(sql, params)]


FIND_SCAN = 5000  # most recent sessions looked through for a file or error


def find(
    query: str = "",
    file: str = "",
    error: str = "",
    project: str | None = None,
    limit: int = 20,
    store: Store | None = None,
) -> list[dict]:
    """Sessions matching every filter given, each with `matches`: (kind, text) pairs.

    `query` searches whole notes by words, best match first. `file` and `error`
    match part of a path or error line, ignoring case; without a query the latest
    sessions come first.
    """
    file, error = file.strip().lower(), error.strip().lower()
    scan = FIND_SCAN if file or error else limit
    if query.strip():
        rows = search(query, project, scan, store=store)
    else:
        rows = recent(project, scan, store=store)
    words = set(re.findall(r"\w+", query.lower()))
    out = []
    for r in rows:
        n = r["note"]
        paths = [("edited", p) for p in n["edited"]] + [("read", p) for p in n["read"]]
        by_file = [(k, p) for k, p in paths if file and file in p.lower()]
        by_error = [("error", e) for e in n["errors"] if error and error in e.lower()]
        if (file and not by_file) or (error and not by_error):
            continue
        texts = [("instruction", i) for i in n.get("instructions", [])]
        texts += [("asked", a) for a in n["asks"]] + [("error", e) for e in n["errors"]]
        texts += [("command", c) for c in n["commands"]] + paths
        by_word = [(k, t) for k, t in texts if words & set(re.findall(r"\w+", t.lower()))]
        out.append({**r, "matches": list(dict.fromkeys(by_file + by_error + by_word))})
        if len(out) >= limit:
            break
    return out


def index_lines(rows: list[dict], projects: bool = False) -> str:
    """One line per session, id first, with up to three matching lines under it."""
    lines = []
    for r in rows:
        n = r["note"]
        day = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
        where = f" [{r['project']}]" if projects and r["project"] else ""
        counts = f"{_turns(n['turns'])}, {len(n['edited'])} edited, {len(n['errors'])} error lines"
        title = r["title"] or "(no request text)"
        lines.append(f"{r['id']}  {day}  {r['agent']}{where}  {title} ({counts})")
        shown = r.get("matches", [])
        lines += [f"    {kind}: {_clean(text, 120)}" for kind, text in shown[:3]]
        if len(shown) > 3:
            lines.append(f"    ({len(shown) - 3} more matches)")
    return "\n".join(lines)


def get(sid: str, store: Store | None = None) -> dict | None:
    store = store or default_store()
    rows = store.execute(f"SELECT {_COLS} FROM sessions WHERE id = ?", (sid.strip(),))
    return _row(rows[0]) if rows else None


_EMPTY_NOTE = json.dumps(summarize([], "messages"))


def _forget(where: str, params: tuple, store: Store) -> int:
    """Blank matching notes but keep their rows, so a live session isn't re-recorded,
    and remove their lines from other sessions' stored context."""
    ids = [
        r[0]
        for r in store.execute(f"SELECT id FROM sessions WHERE deleted = 0 AND {where}", params)
    ]
    for sid in ids:
        store.execute(
            "UPDATE sessions SET deleted = 1, useful = 0, title = '', note = ?, updated = ?"
            " WHERE id = ?",
            (_EMPTY_NOTE, time.time(), sid),
        )
        store.execute("DELETE FROM sessions_fts WHERE id = ?", (sid,))
        # Notes given after a compaction were built from this conversation.
        store.execute(
            "UPDATE sessions SET compacted = '' WHERE compacted != '' AND client ="
            " (SELECT client FROM sessions WHERE id = ?)",
            (sid,),
        )
        for other, context in store.execute(
            "SELECT id, context FROM sessions WHERE context LIKE ?", (f"%- {sid} ·%",)
        ):
            kept = "\n".join(
                line for line in context.splitlines() if not line.startswith(f"- {sid} ·")
            )
            store.execute(
                "UPDATE sessions SET context = ? WHERE id = ?",
                (kept if kept.count("\n- ") or kept.startswith("- ") else "", other),
            )
    return len(ids)


def delete(sid: str, store: Store | None = None) -> bool:
    return _forget("id = ?", (sid.strip(),), store or default_store()) > 0


def clear(project: str | None = None, store: Store | None = None) -> int:
    store = store or default_store()
    if project is None:
        return _forget("1 = 1", (), store)
    return _forget("project = ?", (project,), store)
