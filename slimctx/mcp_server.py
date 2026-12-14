"""MCP server that lets the model fetch content Slimctx compressed away."""

from __future__ import annotations

from slimctx.compressors import query_terms
from slimctx.store import default_store

MAX_CHARS = 60_000


def retrieve(ref: str, query: str = "", offset: int = 0) -> str:
    """Return the original for `ref` (paged by char offset), or only lines matching `query`."""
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

    terms = query_terms(query) or frozenset({query.strip().lower()})
    lines = original.splitlines()
    keep: set[int] = set()
    for i, line in enumerate(lines):
        low = line.lower()
        if any(t in low for t in terms):
            keep.update(range(max(0, i - 2), min(len(lines), i + 3)))
    if not keep:
        return f"[slimctx_retrieve ref={ref}] No lines match {query!r} in {len(lines)} lines."
    out, prev = [], -2
    for i in sorted(keep):
        if i != prev + 1:
            out.append(f"--- line {i + 1} ---")
        out.append(lines[i])
        prev = i
    text = "\n".join(out)
    return f"[slimctx_retrieve ref={ref}] Lines matching {query!r}:\n" + text[:MAX_CHARS]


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
        only matching lines (with context) - prefer this. With no query, returns
        the original in pages of 60,000 chars; use offset for later pages.
        """
        return retrieve(ref, query, offset)

    server.run()
