"""MCP server: fetch compressed-away content, search it, and share memory.

Tools:
  slimctx_retrieve        full original for a ref, or the parts matching a query
  slimctx_search          search across every stored original
  slimctx_memory_save     save a note every agent can find later
  slimctx_memory_search   search saved notes (this project + global)
"""

from __future__ import annotations

from slimctx import memory
from slimctx.search import best_windows
from slimctx.store import default_store

MAX_CHARS = 60_000


def _use_embeddings() -> bool:
    from slimctx import config

    return bool(config.current().get("retrieval", "embeddings", False))


def retrieve(ref: str, query: str = "", offset: int = 0) -> str:
    """Return the original for `ref` (paged by char offset), or only the parts matching `query`."""
    original = default_store().get(ref)
    if original is None:
        return f"[slimctx_retrieve] No stored original for ref={ref!r}."
    if not query.strip():
        offset = max(0, offset)
        chunk = original[offset : offset + MAX_CHARS]
        end = offset + len(chunk)
        if offset == 0 and end == len(original):
            return f"[slimctx_retrieve ref={ref}] Full original:\n" + original
        more = f" Call again with offset={end} for more." if end < len(original) else ""
        return (
            f"[slimctx_retrieve ref={ref}] Chars {offset}-{end} of {len(original)}.{more} "
            f"Or pass a query to search.\n" + chunk
        )

    lines = original.splitlines()
    spans = best_windows(original, query, top_k=10, use_embeddings=_use_embeddings())
    if not spans:
        return f"[slimctx_retrieve ref={ref}] Nothing matches {query!r} in {len(lines)} lines."
    out = []
    for a, b in spans:
        out.append(f"--- lines {a + 1}-{b} ---")
        out.extend(lines[a:b])
    text = "\n".join(out)
    return (
        f"[slimctx_retrieve ref={ref}] Best matches for {query!r} "
        f"(of {len(lines)} lines):\n" + text[:MAX_CHARS]
    )


def search_all(query: str, limit: int = 5) -> str:
    hits = default_store().search_originals(query, limit)
    if not hits:
        return f"[slimctx_search] Nothing stored matches {query!r}."
    out = [f"[slimctx_search] {len(hits)} stored outputs match {query!r}:"]
    for h in hits:
        out.append(f'- ref="{h["ref"]}": {h["snippet"]}')
    out.append("Use slimctx_retrieve with a ref (and the query) to read more.")
    return "\n".join(out)


def memory_save(text: str, kind: str = "note", scope: str = "project") -> str:
    project = "" if scope == "global" else memory.current_project()
    mid = memory.add(text, project=project, kind=kind, agent="mcp")
    where = "all projects" if not project else f"project {project!r}"
    return f"[slimctx_memory] Saved memory #{mid} for {where}."


def memory_search(query: str = "", limit: int = 10) -> str:
    project = memory.current_project()
    rows = (
        memory.search(query, project, limit)
        if query.strip()
        else memory.list_memories(project, limit)
    )
    if not rows:
        return "[slimctx_memory] No saved memories match."
    return "\n".join(
        f"#{r['id']} ({r['kind']}{', global' if not r['project'] else ''}): {r['text']}"
        for r in rows
    )


def run() -> None:
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x
        except ImportError as exc:
            raise SystemExit(
                "The MCP server needs the 'mcp' extra: pip install 'slimctx[mcp]'"
            ) from exc

    server = Server("slimctx")

    @server.tool()
    def slimctx_retrieve(ref: str, query: str = "", offset: int = 0) -> str:
        """Fetch content that Slimctx compressed out of a tool result.

        Use the ref shown in a "[slimctx ref=...]" header. With a query, returns
        only the best-matching parts - prefer this. With no query, returns the
        original in pages of 60,000 chars; use offset for later pages.
        """
        return retrieve(ref, query, offset)

    @server.tool()
    def slimctx_search(query: str, limit: int = 5) -> str:
        """Search every tool output Slimctx has stored (this and earlier sessions).

        Returns refs with matching snippets; read one with slimctx_retrieve.
        """
        return search_all(query, limit)

    @server.tool()
    def slimctx_memory_save(text: str, kind: str = "note", scope: str = "project") -> str:
        """Save a note that every coding agent (Claude Code, Codex, Copilot...) can find later.

        Use for decisions, conventions, gotchas and user preferences worth keeping.
        kind: note | decision | preference | fact | todo.
        scope: "project" (this folder) or "global".
        """
        return memory_save(text, kind, scope)

    @server.tool()
    def slimctx_memory_search(query: str = "", limit: int = 10) -> str:
        """Search notes saved by any agent for this project (and global notes).

        Call this at the start of a task to pick up earlier decisions and preferences.
        """
        return memory_search(query, limit)

    server.run()
