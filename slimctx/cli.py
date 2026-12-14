"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys

from slimctx import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="slimctx", description="Shrink LLM context.")
    parser.add_argument("--version", action="version", version=f"slimctx {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("proxy", help="run the local compression proxy")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)

    w = sub.add_parser("wrap", help="launch a coding agent through the proxy")
    w.add_argument("agent", choices=["claude", "codex", "copilot"])
    w.add_argument("--port", type=int, default=8787)
    w.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed to the agent")

    sub.add_parser("mcp", help="run the retrieval MCP server (stdio)")

    d = sub.add_parser("dashboard", help="open the savings dashboard in your browser")
    d.add_argument("--port", type=int, default=8787, help="port of the running proxy")
    d.add_argument("--no-open", action="store_true", help="don't open a browser")

    c = sub.add_parser("compress", help="compress a JSON message list from a file or stdin")
    c.add_argument("file", nargs="?", help="path to a JSON list of messages (default: stdin)")
    c.add_argument("--stats-only", action="store_true")

    r = sub.add_parser("retrieve", help="print a stored original")
    r.add_argument("ref")
    r.add_argument("--query", default="")

    sub.add_parser("stats", help="show savings recorded by the proxy")

    args = parser.parse_args(argv)

    if args.cmd == "proxy":
        from slimctx.proxy import serve

        serve(args.host, args.port)
        return 0
    if args.cmd == "wrap":
        from slimctx.wrap import wrap

        extra, port = list(args.args), args.port
        # Allow `slimctx wrap codex --port N ...` as well as `slimctx wrap --port N codex ...`.
        while extra[:1] and extra[0].startswith("--port"):
            opt = extra.pop(0)
            port = int(opt.split("=", 1)[1] if "=" in opt else extra.pop(0))
        if extra[:1] == ["--"]:
            extra = extra[1:]
        return wrap(args.agent, port, extra)
    if args.cmd == "dashboard":
        return _dashboard(args.port, not args.no_open)
    if args.cmd == "mcp":
        from slimctx.mcp_server import run

        run()
        return 0
    if args.cmd == "compress":
        from slimctx import compress

        raw = open(args.file).read() if args.file else sys.stdin.read()
        result = compress(json.loads(raw))
        summary = {
            "tokens_before": result.tokens_before,
            "tokens_after": result.tokens_after,
            "tokens_saved": result.tokens_saved,
            "compressed_items": len(result.items),
        }
        if args.stats_only:
            print(json.dumps(summary, indent=2))
        else:
            print(json.dumps(result.messages, indent=2, ensure_ascii=False))
            print(json.dumps(summary), file=sys.stderr)
        return 0
    if args.cmd == "retrieve":
        from slimctx.mcp_server import retrieve

        print(retrieve(args.ref, args.query))
        return 0
    if args.cmd == "stats":
        from slimctx.store import default_store

        print(json.dumps(default_store().stats(), indent=2))
        return 0
    return 1


def _dashboard(port: int, open_browser: bool) -> int:
    import webbrowser

    from slimctx.wrap import proxy_healthy

    if proxy_healthy(port):
        url = f"http://127.0.0.1:{port}/slimctx"
        print(f"Dashboard: {url}")
        if open_browser:
            webbrowser.open(url)
        return 0
    # No proxy running: serve the dashboard on its own so history is still viewable.
    from slimctx.proxy import serve_dashboard

    dash_port = port + 1
    url = f"http://127.0.0.1:{dash_port}/slimctx"
    print(f"Dashboard (proxy not running, showing saved history): {url}  - Ctrl-C to stop")
    if open_browser:
        import threading

        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    serve_dashboard(port=dash_port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
