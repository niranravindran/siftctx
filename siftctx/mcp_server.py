"""MCP server: fetch compressed-away content, search it, and share memory.

Tools:
  siftctx_retrieve        full original for a ref, or the parts matching a query
  siftctx_search          search across every stored original
  siftctx_memory_save     save a note every agent can find later
  siftctx_memory_search   search saved notes (this project + global)
  siftctx_sessions        notes on earlier coding sessions (recorded by the proxy)
"""

from __future__ import annotations

from siftctx import memory, sessions
from siftctx.search import best_windows
from siftctx.store import default_store

MAX_CHARS = 60_000


def _use_embeddings() -> bool:
    from siftctx import config

    # Fresh each time: this process runs for a whole agent session, and the
    # dashboard can change the setting meanwhile.
    try:
        return bool(config.load().get("retrieval", "embeddings", False))
    except Exception:
        return bool(config.current().get("retrieval", "embeddings", False))


def retrieve(ref: str, query: str = "", offset: int = 0, store=None, by_agent: bool = False) -> str:
    """Return the original for `ref` (paged by char offset), or only the parts matching `query`.

    `by_agent` counts it in the "Fetched back" statistic (not lookups from the CLI).
    """
    store = store or default_store()
    original = store.get(ref)
    if original is None:
        return f"[siftctx_retrieve] No stored original for ref={ref!r}."
    if by_agent and offset <= 0:  # later pages of the same original aren't new requests
        store.log_retrieval(ref.strip())
    if not query.strip():
        offset = max(0, offset)
        chunk = original[offset : offset + MAX_CHARS]
        end = offset + len(chunk)
        if offset == 0 and end == len(original):
            return f"[siftctx_retrieve ref={ref}] Full original:\n" + original
        more = f" Call again with offset={end} for more." if end < len(original) else ""
        return (
            f"[siftctx_retrieve ref={ref}] Chars {offset}-{end} of {len(original)}.{more} "
            f"Or pass a query to search.\n" + chunk
        )

    lines = original.splitlines()
    spans = best_windows(original, query, top_k=10, use_embeddings=_use_embeddings())
    if not spans:
        return f"[siftctx_retrieve ref={ref}] Nothing matches {query!r} in {len(lines)} lines."
    out = []
    for a, b in spans:
        out.append(f"--- lines {a + 1}-{b} ---")
        out.extend(lines[a:b])
    text = "\n".join(out)
    return (
        f"[siftctx_retrieve ref={ref}] Best matches for {query!r} "
        f"(of {len(lines)} lines):\n" + text[:MAX_CHARS]
    )


def search_all(query: str, limit: int = 5) -> str:
    hits = default_store().search_originals(query, limit)
    if not hits:
        return f"[siftctx_search] Nothing stored matches {query!r}."
    out = [f"[siftctx_search] {len(hits)} stored outputs match {query!r}:"]
    for h in hits:
        out.append(f'- ref="{h["ref"]}": {h["snippet"]}')
    out.append("Use siftctx_retrieve with a ref (and the query) to read more.")
    return "\n".join(out)


def memory_save(text: str, kind: str = "note", scope: str = "project") -> str:
    project = "" if scope == "global" else memory.current_project()
    mid = memory.add(text, project=project, kind=kind, agent="mcp")
    where = "all projects" if not project else f"project {project!r}"
    return f"[siftctx_memory] Saved memory #{mid} for {where}."


def memory_search(query: str = "", limit: int = 10) -> str:
    project = memory.current_project()
    rows = (
        memory.search(query, project, limit)
        if query.strip()
        else memory.list_memories(project, limit)
    )
    if not rows:
        return "[siftctx_memory] No saved memories match."
    return "\n".join(
        f"#{r['id']} ({r['kind']}{', global' if not r['project'] else ''}): {r['text']}"
        for r in rows
    )


def advise_tool(suggestion_id: str = "", root: str = ".", store=None) -> str:
    from siftctx import advise

    try:
        result = advise.advise(root, store)
        if suggestion_id.strip():
            return "[siftctx_advise] " + advise.render_one(
                advise.find(result, suggestion_id.strip())
            )
    except (ValueError, OSError) as exc:
        return f"[siftctx_advise] {exc}"
    return "[siftctx_advise] " + advise.render(result)


def sessions_tool(
    query: str = "",
    session_id: str = "",
    limit: int = 5,
    file: str = "",
    error: str = "",
    index: bool = False,
) -> str:
    ids = [i for i in session_id.replace(",", " ").split() if i]
    if ids:
        found = [(i, sessions.get(i)) for i in ids]
        return "\n\n".join(
            sessions.render(row) if row else f"[siftctx_sessions] No session {i!r}."
            for i, row in found
        )
    project = memory.current_project()
    rows = sessions.find(query, file, error, project, limit)
    if not rows:
        return (
            "[siftctx_sessions] No recorded sessions match. Recording is off unless "
            "[sessions] record = true is set (dashboard Settings)."
        )
    if index or file.strip() or error.strip():
        return (
            "[siftctx_sessions] Matching sessions. For details, call again with session_id "
            "(several: separate with commas).\n" + sessions.index_lines(rows)
        )
    return "\n\n".join(sessions.render(r) for r in rows)


def run() -> None:
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x
        except ImportError as exc:
            raise SystemExit(
                "The MCP server needs the 'mcp' extra: pip install 'siftctx[mcp]'"
            ) from exc

    server = Server("siftctx")

    @server.tool()
    def siftctx_retrieve(ref: str, query: str = "", offset: int = 0) -> str:
        """Fetch content that Siftctx compressed out of a tool result.

        Use the ref shown in a "[siftctx ref=...]" header. With a query, returns
        only the best-matching parts - prefer this. With no query, returns the
        original in pages of 60,000 chars; use offset for later pages.
        """
        return retrieve(ref, query, offset, by_agent=True)

    @server.tool()
    def siftctx_search(query: str, limit: int = 5) -> str:
        """Search every tool output Siftctx has stored (this and earlier sessions).

        Returns refs with matching snippets; read one with siftctx_retrieve.
        """
        return search_all(query, limit)

    @server.tool()
    def siftctx_memory_save(text: str, kind: str = "note", scope: str = "project") -> str:
        """Save a note that every coding agent (Claude Code, Codex, Copilot...) can find later.

        Use for decisions, conventions, gotchas and user preferences worth keeping.
        kind: note | decision | preference | fact | todo.
        scope: "project" (this folder) or "global".
        """
        return memory_save(text, kind, scope)

    @server.tool()
    def siftctx_memory_search(query: str = "", limit: int = 10) -> str:
        """Search notes saved by any agent for this project (and global notes).

        Call this at the start of a task to pick up earlier decisions and preferences.
        """
        return memory_search(query, limit)

    @server.tool()
    def siftctx_sessions(
        query: str = "",
        session_id: str = "",
        limit: int = 5,
        file: str = "",
        error: str = "",
        index: bool = False,
    ) -> str:
        """Notes on earlier coding sessions in this project, recorded by Siftctx.

        Each note lists what was asked, files read and edited, commands run, error
        lines seen and the last answer. With session_id, returns that session.
        With a query, searches all notes. With neither, returns the latest ones.

        To look further back cheaply, set index=true (one line per session, id
        first), then ask for the ids you want (separate several with commas).
        file and error find sessions by part of a path or error line, as an index.
        """
        return sessions_tool(query, session_id, limit, file, error, index)

    @server.tool()
    def siftctx_advise(suggestion_id: str = "") -> str:
        """Suggest skills, agents, hooks and instruction changes for this project.

        Based on the project's files and, if session notes are on, what earlier
        sessions did repeatedly. Read-only. With suggestion_id, returns that
        suggestion with its draft, which you can adapt; ask the user before
        writing any of it.
        """
        return advise_tool(suggestion_id)

    server.run()
