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

from siftctx.compressors import IMPORTANT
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

# An unclosed <private> runs to the end of the text.
_PRIVATE = re.compile(r"<private>.*?(?:</private>|\Z)", re.IGNORECASE | re.DOTALL)
# Blocks agents inject into user turns (reminders, AGENTS.md, environment), not typed text.
_INJECTED = re.compile(
    r"<(system-reminder|user_instructions|environment_context|user-prompt-submit-hook|"
    r"command-[\w-]+|local-command-[\w-]+|ide_[\w]+)>.*?</\1>",
    re.DOTALL,
)
_WRAPPED = re.compile(r"^<([\w-]+)>.*</\1>$", re.DOTALL)  # a whole turn inside one tag
# Setup text Gemini CLI sends as the first user turn of every session.
_PREAMBLES = ("This is the Gemini CLI.",)
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.MULTILINE)

MAX_ASKS = 10
MAX_FILES = 25
MAX_COMMANDS = 15
MAX_ERRORS = 8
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


def session_key(conv: list, key: str, agent: str, project: str, client_id: str = "") -> str | None:
    """Stable id for a conversation.

    Hashes the first thing the person typed (not markers like `cache_control`
    that move between turns, or reminders and setup text every session starts
    with), plus the conversation id the agent sends when there is one, so two
    sessions that both start with the same slash command stay apart.
    """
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
    r"<(environment_context|env|system-reminder)>(.*?)</\1>", re.IGNORECASE | re.DOTALL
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
        elif ev[0] == "assistant":
            if ev[1] and ev[1].strip():
                self.last_answer = _clean(ev[1], 500)
        elif ev[0] == "call":
            self._call(ev[1], _short(ev[2]), ev[3])
        elif ev[0] == "result" and self.calls.get(ev[1]) in SHELL_TOOLS:
            # Remove private spans before splitting, so multi-line ones go too.
            for line in _PRIVATE.sub("[private]", ev[2]).splitlines():
                if line.strip() and IMPORTANT.search(line):
                    self._add(self.errors, _clean(line.strip(), 200), MAX_ERRORS)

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
) -> str:
    """Record or update the session for this request, and return the context to inject.

    The context is decided once, when the session is first seen, and only for a
    session's first turn of an agent conversation (`has_tools`): helper calls like
    title generation, and sessions already under way when recording was turned on,
    get none. Every later request returns the same stored text. A deleted session
    keeps its context but is never recorded again.
    """
    store = store or default_store()
    sid = session_key(conv, key, agent, project, client_id)
    if not sid:
        return ""
    if not has_tools:  # a helper call (title, topic...): never records or claims a session
        rows = store.execute("SELECT context FROM sessions WHERE id = ?", (sid,))
        return rows[0][0] if rows and inject else ""
    note = _progress(sid, conv, key)
    note_json = json.dumps(note, ensure_ascii=False)
    now = time.time()
    fresh = note["turns"] <= 1 and note["tool_calls"] == 0
    first_context = index_text(project, exclude=sid, store=store) if inject and fresh else ""
    # Insert-or-keep, then read back: concurrent first requests all get the stored context.
    store.execute(
        "INSERT INTO sessions (id, project, agent, started, updated, title, note, useful, context)"
        " VALUES (?, ?, ?, ?, ?, '', '{}', 0, ?) ON CONFLICT(id) DO NOTHING",
        (sid, project, agent, now, now, first_context),
    )
    context, deleted, stored_note, started = store.execute(
        "SELECT context, deleted, note, started FROM sessions WHERE id = ?", (sid,)
    )[0]
    if started == now:
        _prune(now, store)
    if not deleted and stored_note != note_json:
        useful = 1 if _useful(note) else 0
        store.execute(
            "UPDATE sessions SET updated = ?, title = ?, note = ?, useful = ? WHERE id = ?",
            (now, _clean(note["first_ask"], 100), note_json, useful, sid),
        )
        store.execute("DELETE FROM sessions_fts WHERE id = ?", (sid,))
        if useful:
            store.execute(
                "INSERT INTO sessions_fts (id, text) VALUES (?, ?)",
                (sid, render(get(sid, store=store))),
            )
    return context if inject else ""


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
    """The note for this request, parsing only items added since the last one."""
    with _PROGRESS_LOCK:
        seen, acc = _PROGRESS.get(sid, (0, None))
    if acc is None or seen > len(conv):  # new, or the conversation was rewritten
        seen, acc = 0, _Summary()
    else:
        acc = copy.deepcopy(acc)
    for ev in events(conv[seen:], key):
        acc.feed(ev)
    with _PROGRESS_LOCK:
        _PROGRESS[sid] = (len(conv), acc)
        _PROGRESS.move_to_end(sid)
        while len(_PROGRESS) > _PROGRESS_MAX:
            _PROGRESS.popitem(last=False)
    return acc.note()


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
