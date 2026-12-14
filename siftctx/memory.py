"""Shared memory across agents and sessions.

Notes saved by any agent (through the `siftctx_memory` MCP tool) or by you
(`siftctx memory add`) live in the local store and can be searched by every
other agent. Memories can belong to a project (by default, the name of the
folder the agent runs in) or be global (project "").
"""

from __future__ import annotations

import os
import re
import time

from siftctx.store import Store, default_store, fts_query

KINDS = ("note", "decision", "preference", "fact", "todo")


def current_project() -> str:
    return os.environ.get("SIFTCTX_PROJECT") or os.path.basename(os.getcwd())


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def add(
    text: str,
    project: str | None = None,
    kind: str = "note",
    agent: str = "",
    store: Store | None = None,
) -> int:
    """Save a memory; saving the same text again just refreshes it. Returns its id."""
    store = store or default_store()
    text = text.strip()
    if not text:
        raise ValueError("memory text is empty")
    if kind not in KINDS:
        kind = "note"
    project = current_project() if project is None else project
    now = time.time()
    norm = _norm(text)
    existing = store.execute(
        "SELECT id FROM memories WHERE project = ? AND norm = ?", (project, norm)
    )
    if existing:
        store.execute("UPDATE memories SET updated = ? WHERE id = ?", (now, existing[0][0]))
        return existing[0][0]
    store.execute(
        "INSERT INTO memories (created, updated, project, kind, agent, text, norm)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now, now, project, kind, agent, text, norm),
    )
    mid = store.execute("SELECT id FROM memories WHERE project = ? AND norm = ?", (project, norm))
    store.execute("INSERT INTO memories_fts (rowid, text) VALUES (?, ?)", (mid[0][0], text))
    return mid[0][0]


def _rows(rows) -> list[dict]:
    return [
        {"id": r[0], "project": r[1], "kind": r[2], "agent": r[3], "text": r[4], "updated": r[5]}
        for r in rows
    ]


_COLS = "m.id, m.project, m.kind, m.agent, m.text, m.updated"


def search(
    query: str, project: str | None = None, limit: int = 10, store: Store | None = None
) -> list[dict]:
    """Search memories for this project plus global ones (project=None: every project)."""
    store = store or default_store()
    match = fts_query(query)
    if not match:
        return list_memories(project, limit, store)
    where, params = "memories_fts MATCH ?", [match]
    if project is not None:
        where += " AND m.project IN (?, '')"
        params.append(project)
    rows = store.execute(
        f"SELECT {_COLS} FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
        f" WHERE {where} ORDER BY bm25(memories_fts) LIMIT ?",
        (*params, limit),
    )
    return _rows(rows)


def list_memories(
    project: str | None = None, limit: int = 50, store: Store | None = None
) -> list[dict]:
    store = store or default_store()
    if project is None:
        rows = store.execute(
            f"SELECT {_COLS} FROM memories m ORDER BY m.updated DESC LIMIT ?", (limit,)
        )
    else:
        rows = store.execute(
            f"SELECT {_COLS} FROM memories m WHERE m.project IN (?, '')"
            " ORDER BY m.updated DESC LIMIT ?",
            (project, limit),
        )
    return _rows(rows)


def forget(memory_id: int, store: Store | None = None) -> bool:
    store = store or default_store()
    found = store.execute("SELECT id FROM memories WHERE id = ?", (memory_id,))
    if not found:
        return False
    store.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
    store.execute("DELETE FROM memories_fts WHERE rowid = ?", (memory_id,))
    return True


def as_prompt(project: str, limit: int = 15, store: Store | None = None) -> str:
    """The memories block injected into the system prompt when `inject_memories` is on.

    Ordered by id (creation), not recency, so the block only changes when a memory
    is added or removed and the provider's prompt cache keeps working.
    """
    store = store or default_store()
    rows = store.execute(
        "SELECT kind, text FROM memories WHERE project IN (?, '') ORDER BY id LIMIT ?",
        (project, limit),
    )
    if not rows:
        return ""
    lines = "\n".join(f"- ({kind}) {text}" for kind, text in rows)
    return f"Notes saved from earlier sessions (via Siftctx memory):\n{lines}"
