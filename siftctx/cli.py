"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path

from siftctx import __version__

AGENT_CHOICES = ["claude", "codex", "copilot", "gemini", "opencode"]


ACCOUNTS_HELP = """\
several accounts (Claude Code, Codex, Gemini CLI, Copilot CLI):
  siftctx accounts add claude work    make an account called "work"
  siftctx claude work                 start Claude Code with it (log in the first time)
  siftctx claude                      your normal login
  siftctx accounts                    list accounts
  siftctx accounts share claude work history   share chat history (also: instructions,
                                               settings, extras) with your normal login
  siftctx accounts remove claude work delete an account and its login

  Repeat `accounts add` with other names for more accounts. To switch, exit the
  agent and start it with another account (same terminal is fine); add
  --continue to pick up the last chat if history is shared. Use codex, gemini or
  copilot in place of claude for those agents. The dashboard's Accounts tab
  does the same."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="siftctx",
        description="Spend fewer tokens on tool output. Start with: siftctx wrap claude",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=ACCOUNTS_HELP,
    )
    parser.add_argument("--version", action="version", version=f"siftctx {__version__}")
    sub = parser.add_subparsers(dest="cmd", metavar="command")

    st = sub.add_parser("setup", help="guided one-time setup (recommended first step)")
    st.add_argument("--yes", action="store_true", help="accept the suggested answers")
    st.add_argument("--undo", action="store_true", help="remove everything setup added")
    st.add_argument("--port", type=int, default=8787)

    sub.add_parser("disable", help="turn Siftctx off: agents go straight to their provider")
    en = sub.add_parser("enable", help="turn Siftctx back on")
    en.add_argument("--port", type=int, help="default: the port used before")
    un = sub.add_parser("uninstall", help="undo setup and remove Siftctx from this computer")
    un.add_argument("--yes", action="store_true", help="don't ask first")
    un.add_argument(
        "--purge", action="store_true", help="also delete saved history, memories and settings"
    )

    w = sub.add_parser("wrap", help="launch a coding agent through the proxy")
    w.add_argument("agent", choices=AGENT_CHOICES)
    w.add_argument("--port", type=int, default=8787)
    w.add_argument(
        "--byok",
        choices=["anthropic", "openai"],
        help="copilot only: use your own API key instead of your Copilot seat",
    )
    w.add_argument(
        "--account",
        dest="profile",
        help="claude and codex: use a separate login (e.g. work); switch by changing the name",
    )
    w.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed to the agent")

    p = sub.add_parser("proxy", help="run the local compression proxy")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--background", action="store_true", help=argparse.SUPPRESS)

    d = sub.add_parser("dashboard", help="open the savings dashboard in your browser")
    d.add_argument("--port", type=int, default=8787, help="port of the running proxy")
    d.add_argument("--no-open", action="store_true", help="don't open a browser")

    sub.add_parser("stats", help="totals saved so far, as JSON")

    pf = sub.add_parser("perf", help="how much time compression adds per request")
    pf.add_argument("--since-hours", type=float, default=0, help="only the last N hours")

    di = sub.add_parser("discover", help="show which tool output still costs tokens, and why")
    di.add_argument("--days", type=float, default=30, help="look back N days (default: 30)")
    di.add_argument("--json", action="store_true")

    ru = sub.add_parser("rules", help="try your keep/drop rules from config.toml")
    ru.add_argument("action", choices=["test"])
    ru.add_argument("file", help="a saved tool output (- reads standard input)")
    ru.add_argument("--tool", default="Bash", help="tool the output came from (default: Bash)")
    ru.add_argument("--command", default="", help="command that made it, e.g. 'terraform plan'")

    bn = sub.add_parser("bench", help="measure compression on built-in sample outputs")
    bn.add_argument("--json", action="store_true")
    bn.add_argument(
        "--session",
        action="store_true",
        help="simulate a 30-turn session and compare standard and aggressive mode",
    )
    bn.add_argument(
        "--quality",
        action="store_true",
        help="check that errors and asked-for facts survive compression",
    )

    dr = sub.add_parser("doctor", help="check your setup")
    dr.add_argument("--port", type=int, default=8787)
    dr.add_argument("--offline", action="store_true", help="skip checks that use the network")
    dr.add_argument("--mcp", action="store_true", help="also check MCP registration in agents")

    m = sub.add_parser("mcp", help="run the MCP server, or register it with agents")
    m.add_argument(
        "action", nargs="?", choices=["serve", "install", "uninstall", "status"], default="serve"
    )
    m.add_argument("--agent", help="agent to (un)register with")
    m.add_argument("--home", help=argparse.SUPPRESS)  # data folder, for agents that drop env vars

    mem = sub.add_parser("memory", help="shared memory across agents")
    mem_sub = mem.add_subparsers(dest="memory_cmd", required=True)
    ma = mem_sub.add_parser("add", help="save a memory")
    ma.add_argument("text")
    ma.add_argument("--kind", default="note")
    ma.add_argument("--global", dest="is_global", action="store_true", help="for all projects")
    ms = mem_sub.add_parser("search", help="search memories")
    ms.add_argument("query")
    ml = mem_sub.add_parser("list", help="list memories")
    ml.add_argument("--all", action="store_true", help="every project, not just this one")
    mf = mem_sub.add_parser("forget", help="delete a memory")
    mf.add_argument("id", type=int)

    up = sub.add_parser("update", help="update Siftctx and restart its background services")
    up.add_argument("--check", action="store_true", help="only check for a newer version")
    up.add_argument("-y", "--yes", action="store_true", help="don't ask before updating")
    up.add_argument("--extensions", action="store_true", help="only update the editor extension")
    acc = sub.add_parser(
        "accounts",
        help="several logins for Claude Code, Codex, Gemini CLI or Copilot CLI",
        description="Several logins for the same agent, each in its own folder. "
        "Siftctx never sees or stores the logins.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=ACCOUNTS_HELP,
    )
    acc_sub = acc.add_subparsers(dest="accounts_cmd")
    a_add = acc_sub.add_parser("add", help="make an account (log in on first start)")
    a_share = acc_sub.add_parser(
        "share", help="share instructions, settings, extras or history with your normal login"
    )
    a_rm = acc_sub.add_parser("remove", help="delete an account folder and its login")
    for p_ in (a_add, a_share, a_rm):
        p_.add_argument("agent", choices=["claude", "codex", "gemini", "copilot"])
        p_.add_argument("name")
    a_share.add_argument("what", choices=["instructions", "settings", "extras", "history"])
    a_share.add_argument("--off", action="store_true", help="stop sharing")
    a_rm.add_argument("-y", "--yes", action="store_true")
    se = sub.add_parser("sessions", help="notes on earlier coding sessions")
    se_sub = se.add_subparsers(dest="sessions_cmd", required=True)
    se_on = se_sub.add_parser("on", help="record sessions and show agents earlier ones")
    se_on.add_argument(
        "--no-inject", action="store_true", help="record only; don't add notes to new sessions"
    )
    se_on.add_argument(
        "--after-compaction",
        action="store_true",
        help="also give an agent a short note after it compacts a conversation",
    )
    se_sub.add_parser("off", help="stop recording and injecting session notes")
    sl = se_sub.add_parser("list", help="latest sessions")
    sl.add_argument("--all", action="store_true", help="every project, not just this one")
    sl.add_argument("-n", type=int, default=20, help="how many")
    se_sub.add_parser("show", help="full notes by id").add_argument("id", nargs="+")
    ss = se_sub.add_parser("search", help="search session notes")
    ss.add_argument("query", nargs="?", default="", help="words to look for")
    ss.add_argument("--file", default="", help="part of a path the session read or edited")
    ss.add_argument("--error", default="", help="part of an error line it saw")
    ss.add_argument("--index", action="store_true", help="one line per session, id first")
    ss.add_argument("--all", action="store_true", help="every project, not just this one")
    ss.add_argument("-n", type=int, default=10, help="how many")
    se_sub.add_parser("delete", help="delete one session's note").add_argument("id")
    sc = se_sub.add_parser("clear", help="delete session notes for this project")
    sc.add_argument("--all", action="store_true", help="every project")

    ad = sub.add_parser("advise", help="suggest skills, agents, hooks and fixes for a project")
    ad.add_argument("path", nargs="?", type=Path, default=Path("."), help="project folder")
    ad.add_argument("--all", action="store_true", help="every suggestion, not just the top five")
    pick = ad.add_mutually_exclusive_group()
    pick.add_argument("--show", metavar="ID", help="one suggestion with its draft")
    pick.add_argument("--apply", metavar="ID", help="write one suggestion's draft")
    ad.add_argument("--json", action="store_true")

    le = sub.add_parser("learn", help="review corrections you've given your agents")
    le.add_argument(
        "--apply",
        type=Path,
        metavar="FILE",
        help="add the chosen corrections to this instructions file (e.g. CLAUDE.md)",
    )
    le.add_argument("--to-memory", action="store_true", help="save the chosen ones as memories")
    le.add_argument("--dismiss", action="store_true", help="dismiss the chosen ones")
    le.add_argument("--ids", help="comma-separated ids to act on (default: all listed)")
    le.add_argument("--all-projects", action="store_true")
    le.add_argument(
        "--show-hidden",
        action="store_true",
        help="list every stored sentence, including ones that don't look typed by you",
    )

    sv = sub.add_parser("service", help="keep the proxy running in the background")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.add_argument("--port", type=int, default=8787)

    cn = sub.add_parser("connect", help="use Siftctx in every session, including IDE extensions")
    cn.add_argument(
        "agents",
        nargs="*",
        choices=["claude", "codex"],
        metavar="agent",
        help="claude and/or codex (default: both that are installed)",
    )
    cn.add_argument("--port", type=int, default=8787)
    dc = sub.add_parser("disconnect", help="undo `siftctx connect`")
    dc.add_argument("agents", nargs="*", choices=["claude", "codex"], metavar="agent")

    sl = sub.add_parser("statusline", help="one-line savings summary for status bars")
    sl.add_argument("--today", action="store_true", help="today only, not this session")
    sl.add_argument("--port", type=int, default=8787, help="port of the proxy to check")
    sl.add_argument(
        "--install",
        action="store_true",
        help="show it in Claude Code's status bar in every session",
    )
    sl.add_argument("--uninstall", action="store_true", help="remove it from Claude Code")
    tr = sub.add_parser("tray", help="show tokens saved in the menu bar or system tray")
    tr.add_argument("--port", type=int, default=8787)
    tr.add_argument("--install", action="store_true", help="start it at login, and now")
    tr.add_argument("--uninstall", action="store_true", help="stop it and remove from login")
    tr.add_argument("--background", action="store_true", help=argparse.SUPPRESS)

    c = sub.add_parser("compress", help="compress a JSON message list from a file or stdin")
    c.add_argument("file", nargs="?", help="path to a JSON list of messages (default: stdin)")
    c.add_argument("--stats-only", action="store_true")

    r = sub.add_parser("retrieve", help="print a stored original")
    r.add_argument("ref")
    r.add_argument("--query", default="")

    se = sub.add_parser("search", help="search every stored original")
    se.add_argument("query")

    sub.add_parser("config", help="show the config file location and contents")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw[:1] in (["proxy"], ["tray"]) and "--background" in raw:
        # Started at login with pythonw (Windows), which has no stdout/stderr:
        # log to a file before anything (even argument errors) is printed.
        from siftctx import oscompat

        oscompat.become_background(raw[0])
    for stream in (sys.stdout, sys.stderr):
        # Piped output on Windows uses a code page without most characters: show "?"
        # for those instead of stopping with an error.
        if isinstance(stream, io.TextIOWrapper) and stream.errors == "strict":
            stream.reconfigure(errors="replace")
    raw = _account_shortcut(raw)
    args = build_parser().parse_args(raw)
    if not args.cmd:
        return _home()
    handler = globals()[f"_cmd_{args.cmd}"]
    return handler(args) or 0


def _account_shortcut(raw: list[str]) -> list[str]:
    """`siftctx claude work ...` = `siftctx wrap claude --account work ...`;
    `siftctx claude ...` = `siftctx wrap claude ...` (same for codex, gemini,
    copilot). The first word counts as an account only if that account exists."""
    from siftctx import wrap

    if not raw or raw[0] not in wrap.PROFILE_AGENTS:
        return raw
    agent, rest = raw[0], raw[1:]
    names = wrap.list_profiles().get(agent, [])
    if rest and rest[0] in names:
        return ["wrap", agent, "--account", rest[0], *rest[1:]]
    if names and rest and wrap._PROFILE_NAME.fullmatch(rest[0]):
        print(
            f"siftctx: no {agent} account named {rest[0]!r}, so this uses your normal login "
            f"(accounts: {', '.join(names)}).",
            file=sys.stderr,
        )
    return ["wrap", agent, *rest]


def _home() -> int:
    """What `siftctx` with no command shows: status and the next useful commands."""
    import time

    from siftctx import power, ui
    from siftctx.store import default_store
    from siftctx.wrap import proxy_healthy

    print(f"{ui.bold('Siftctx')} {__version__} - spend fewer tokens on tool output\n")
    running = proxy_healthy(8787)
    if not power.is_on():
        ui.warn("Siftctx is off. Turn it on with `siftctx enable`")
    (ui.ok if running else ui.warn)(
        "Proxy running on port 8787"
        if running
        else "Proxy not running (it starts by itself with `siftctx wrap`)"
    )
    s = default_store().stats(time.time() - 86400)
    if s["requests"]:
        ui.ok(
            f"Last 24 hours: tool output {s['tool_percent_saved']}% smaller; "
            f"{s['tokens_saved']:,} tokens saved ({s['percent_saved']}% of all sent) "
            f"over {s['requests']:,} requests"
        )
    else:
        ui.warn("No requests in the last 24 hours")
    print()
    rows = [
        ("siftctx setup", "first time? set everything up"),
        (
            "siftctx wrap claude",
            "run an agent through Siftctx (also codex, copilot, gemini, opencode)",
        ),
        ("siftctx claude work", "start Claude Code with another login (siftctx accounts)"),
        ("siftctx dashboard", "savings, accounts, memory and settings"),
        ("siftctx doctor", "check your setup"),
        ("siftctx disable", "turn it off (enable turns it on; uninstall removes it)"),
        ("siftctx --help", "every command"),
    ]
    for cmd, what in rows:
        print(f"  {ui.command(cmd.ljust(22))} {ui.dim(what)}")
    return 0


def _cmd_setup(args) -> int:
    from siftctx import setup

    return setup.undo() if args.undo else setup.run(yes=args.yes, port=args.port)


def _report(done: list[str], problems: list[str]) -> int:
    from siftctx import ui

    for msg in done:
        ui.ok(msg)
    for msg in problems:
        ui.fail(msg)
    return 1 if problems else 0


def _cmd_disable(args) -> int:
    from siftctx import power, ui

    code = _report(*power.turn_off())
    print(ui.dim("If an agent that is open now gets no answer, close it and start it again."))
    print(ui.dim("Turn it back on with `siftctx enable`."))
    return code


def _cmd_enable(args) -> int:
    from siftctx import power, ui

    code = _report(*power.turn_on(args.port))
    print(ui.dim("New sessions use it. Restart agents and editor windows that are open."))
    return code


def _cmd_uninstall(args) -> int:
    from siftctx import power

    return power.uninstall(yes=args.yes, purge=args.purge)


# ---------------------------------------------------------------- commands


def _cmd_wrap(args) -> int:
    from siftctx import wrap

    extra, port, byok, profile = list(args.args), args.port, args.byok, args.profile
    # Siftctx's own options may also come right after the agent name.
    own = ("--port", "--byok", "--account")
    while extra[:1] and extra[0].split("=", 1)[0] in own:
        opt = extra.pop(0)
        if "=" in opt:
            value = opt.split("=", 1)[1]
        elif extra:
            value = extra.pop(0)
        else:
            raise SystemExit(f"{opt} needs a value.")
        if opt.startswith("--port"):
            port = int(value)
        elif opt.startswith("--byok"):
            byok = value
        else:
            profile = value
    if extra[:1] == ["--"]:
        extra = extra[1:]
    if byok and args.agent != "copilot":
        raise SystemExit("--byok only applies to `siftctx wrap copilot`.")
    if profile and args.agent not in wrap.PROFILE_AGENTS:
        raise SystemExit("--account works with claude, codex, gemini and copilot.")
    profile = wrap.check_profile(profile)
    return wrap.wrap(args.agent, port, extra, {"byok": byok, "profile": profile})


def _cmd_proxy(args) -> int:
    from siftctx.proxy import serve

    serve(args.host, args.port)
    return 0


def _cmd_dashboard(args) -> int:
    import webbrowser

    from siftctx.wrap import proxy_healthy

    if proxy_healthy(args.port):
        url = f"http://127.0.0.1:{args.port}/siftctx"
        print(f"Dashboard: {url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0
    # No proxy running: serve the dashboard on its own so history is still viewable.
    from siftctx.proxy import serve_dashboard

    dash_port = args.port + 1
    url = f"http://127.0.0.1:{dash_port}/siftctx"
    print(f"Dashboard (proxy not running, showing saved history): {url}  - Ctrl-C to stop")
    if not args.no_open:
        import threading

        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    serve_dashboard(port=dash_port)
    return 0


def _cmd_stats(args) -> int:
    from siftctx import savings
    from siftctx.store import default_store

    store = default_store()
    print(json.dumps({**store.stats(), "money": savings.overview(store)}, indent=2))
    return 0


def _cmd_discover(args) -> int:
    import time

    from siftctx import discover
    from siftctx.store import default_store

    report = default_store().discover(time.time() - args.days * discover.DAY)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        discover.print_report(report, args.days)
    return 0


def _decode(data: bytes) -> str:
    """Text of a saved output. PowerShell 5 writes UTF-16 for `command > out.txt`."""
    utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    text = data.decode("utf-16" if utf16 else "utf-8-sig", errors="replace")
    return text.replace("\r\n", "\n")


def _cmd_rules(args) -> int:
    """Show what one saved output becomes with the rules in config.toml. Stores nothing."""
    from dataclasses import replace

    from siftctx import config, pipeline, rules

    try:
        cfg = config.load()
    except ValueError as exc:  # not valid TOML
        print(f"siftctx: can't read {config.config_path()}: {exc}", file=sys.stderr)
        return 1
    parsed, problems = rules.parse(cfg.rules)
    for problem in problems:
        print(f"siftctx: {problem}", file=sys.stderr)
    try:
        if args.file == "-":
            text = _decode(sys.stdin.buffer.read())
        else:
            text = _decode(Path(args.file).read_bytes())
    except OSError as exc:
        print(f"siftctx: can't read {args.file}: {exc.strerror}", file=sys.stderr)
        return 1
    settings = replace(
        pipeline.Settings.from_config(replace(cfg, rules=[])),  # problems were printed above
        rules=parsed,
        reversible=False,
        aggressive=False,
        protect_recent=0,  # the sample is the only result, so it would always be recent
    )
    call = {"name": args.tool, "arguments": json.dumps({"command": args.command})}
    messages = [
        {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": call}]},
        {"role": "tool", "tool_call_id": "1", "content": text},
    ]
    result = pipeline.compress(messages, settings=settings)
    print(result.messages[1]["content"])
    matching = [n for n, r in enumerate(parsed, 1) if r.applies(args.tool, args.command)]
    note = [f"{len(matching)} of {len(parsed)} valid rules apply to this tool and command."]
    if result.items:
        item = result.items[0]
        note.append(f"{item.tokens_before:,} tokens before, {item.tokens_after:,} after.")
    else:
        from siftctx.discover import REASONS

        why = REASONS[result.left[0].reason] if result.left else REASONS["below_threshold"]
        note.append(f"Sent unchanged: {why}.")
    print("siftctx: " + " ".join(note), file=sys.stderr)
    return 1 if problems else 0


def _cmd_perf(args) -> int:
    import time

    from siftctx.store import default_store

    since = time.time() - args.since_hours * 3600 if args.since_hours else 0
    report = default_store().perf(since)
    if not report["requests"]:
        print("No requests recorded yet.")
        return 0
    print(f"Time Siftctx added before forwarding, over {report['requests']} requests:")
    for key in ("p50_ms", "p90_ms", "p99_ms", "max_ms", "mean_ms"):
        print(f"  {key.replace('_ms', ''):>5}: {report[key]:.1f} ms")
    return 0


def _cmd_bench(args) -> int:
    from siftctx import bench

    if args.quality:
        quality = bench.run_quality()
        if args.json:
            print(json.dumps(quality, indent=2))
        else:
            bench.print_quality(quality)
        lost = any(
            r["errors_kept"] < r["samples"]
            or r["asked_kept"] < r["samples"]
            or r["recoverable"] < r["compressed"]
            for r in quality
        )
        return 1 if lost else 0
    if args.session:
        session = bench.run_session()
        if args.json:
            print(json.dumps(session, indent=2))
        else:
            bench.print_session(session)
        return 0
    results = bench.run()
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        bench.print_table(results)
    return 0 if all(r["needle_kept"] for r in results) else 1


def _cmd_doctor(args) -> int:
    from siftctx import doctor

    return doctor.print_report(doctor.run_checks(args.port, network=not args.offline, mcp=args.mcp))


def _cmd_mcp(args) -> int:
    if args.action == "serve":
        if args.home:
            os.environ["SIFTCTX_HOME"] = args.home
        from siftctx.mcp_server import run

        run()
        return 0
    from siftctx import mcp_install

    if args.action == "status":
        for agent, state in mcp_install.status().items():
            print(f"  {agent:12} {state}")
        return 0
    if not args.agent:
        raise SystemExit(f"Pass --agent: one of {', '.join(mcp_install.ALL_AGENTS)}.")
    if args.agent not in mcp_install.ALL_AGENTS:
        raise SystemExit(
            f"Unknown agent {args.agent!r}; one of {', '.join(mcp_install.ALL_AGENTS)}."
        )
    fn = mcp_install.install if args.action == "install" else mcp_install.uninstall
    print(fn(args.agent))
    return 0


def _cmd_memory(args) -> int:
    from siftctx import memory

    if args.memory_cmd == "add":
        project = "" if args.is_global else None
        print(
            f"Saved memory #{memory.add(args.text, project=project, kind=args.kind, agent='cli')}"
        )
    elif args.memory_cmd == "search":
        _print_memories(memory.search(args.query, memory.current_project()))
    elif args.memory_cmd == "list":
        _print_memories(memory.list_memories(None if args.all else memory.current_project()))
    elif args.memory_cmd == "forget":
        print("Deleted." if memory.forget(args.id) else f"No memory #{args.id}.")
    return 0


def _cmd_update(args) -> int:
    from siftctx import ui, update

    if args.extensions:
        return update.update_extensions()
    if args.check:
        info = update.check()
        if info["error"]:
            ui.warn(info["error"])
            return 1
        if info["update_available"]:
            print(f"Siftctx {info['installed']} → {info['latest']} is available.")
            print(f"Update with: siftctx update   (runs {info['command']})")
        else:
            ui.ok(f"Siftctx {info['installed']} is the latest version.")
        return 0
    return update.run(yes=args.yes)


def _cmd_accounts(args) -> int:
    from siftctx import accounts, ui, wrap

    if args.accounts_cmd == "add":
        try:
            path = accounts.create(args.agent, args.name)
        except accounts.AccountError as exc:
            ui.warn(str(exc))
            return 1
        ui.ok(f"Made {path}. Log in once with: {accounts.login_command(args.agent, args.name)}")
        return 0
    if args.accounts_cmd == "share":
        try:
            state = accounts.set_share(args.agent, args.name, args.what, not args.off)
        except accounts.AccountError as exc:
            ui.warn(str(exc))
            return 1
        print(f"{args.what}: {state[args.what]}")
        return 0
    if args.accounts_cmd == "remove":
        if not ui.ask(
            f"Delete {wrap.profile_dir(args.agent, args.name)} and its login?",
            False,
            True if args.yes else None,
        ):
            return 0
        try:
            accounts.remove(args.agent, args.name)
        except accounts.AccountError as exc:
            ui.warn(str(exc))
            return 1
        ui.ok("Removed. Shared files were links; the originals are untouched.")
        return 0
    found = accounts.overview()["accounts"]
    if not found:
        print("No accounts yet. Make one with: siftctx accounts add claude work")
        return 0
    for a in found:
        shared = ", ".join(k for k, v in a["share"].items() if v == "on") or "nothing"
        print(f"{a['agent']:7} {a['name']:16} start: {a['command']:28} shares: {shared}")
    print("\nManage them in the dashboard (Accounts tab) or with `siftctx accounts --help`.")
    return 0


def _cmd_sessions(args) -> int:
    import time

    from siftctx import config, memory, sessions

    cmd = args.sessions_cmd
    if cmd in ("on", "off"):
        on = cmd == "on"
        values = {"record": on, "inject": on and not args.no_inject}
        if not on or args.after_compaction:
            values["after_compaction"] = on
        config.save({"sessions": values})
        if on:
            print("Recording session notes. Agents will see earlier sessions at the start")
            print("of new ones" + (" (off: --no-inject)." if args.no_inject else "."))
            if args.after_compaction:
                print("Claude Code and Codex get a short note after they compact a conversation.")
            print("Text inside <private>...</private> is never stored.")
        else:
            print("Session notes are off. Existing notes are kept (siftctx sessions clear).")
        return 0
    project = memory.current_project()
    if cmd == "list":
        rows = sessions.recent(None if args.all else project, args.n)
        if not rows:
            print(
                "No sessions recorded."
                + (
                    ""
                    if config.current().get("sessions", "record", False)
                    else " Turn recording on with: siftctx sessions on"
                )
            )
        for r in rows:
            day = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
            where = f" [{r['project']}]" if args.all and r["project"] else ""
            print(f"{r['id']}  {day}  {r['agent']:<8}{where} {r['title'] or '(no request text)'}")
    elif cmd == "show":
        found = [(i, sessions.get(i)) for i in args.id]
        print("\n\n".join(sessions.render(r) if r else f"No session {i}." for i, r in found))
        return 0 if all(r for _, r in found) else 1
    elif cmd == "search":
        if not (args.query.strip() or args.file.strip() or args.error.strip()):
            print("Give words to look for, --file or --error.")
            return 2
        where = None if args.all else project
        rows = sessions.find(args.query, args.file, args.error, where, args.n)
        if not rows:
            print("No sessions match.")
        elif args.index or args.file or args.error:
            print(sessions.index_lines(rows, projects=args.all))
            print("\nDetails: siftctx sessions show <id>")
        else:
            print("\n\n".join(sessions.render(r) for r in rows))
    elif cmd == "delete":
        print("Deleted." if sessions.delete(args.id) else f"No session {args.id}.")
    elif cmd == "clear":
        n = sessions.clear(None if args.all else project)
        print(f"Deleted {n} session note{'s' if n != 1 else ''}.")
    return 0


def _print_memories(rows: list[dict]) -> None:
    if not rows:
        print("No memories.")
    for r in rows:
        scope = r["project"] or "global"
        print(f"#{r['id']:<4} [{r['kind']}, {scope}] {r['text']}")


def _cmd_advise(args) -> int:
    from siftctx import advise

    try:
        result = advise.advise(args.path)
        if args.show or args.apply:
            chosen = advise.find(result, args.show or args.apply)
            if args.apply:
                print(f"Wrote {advise.apply(args.path, chosen)}. Check it before you commit it.")
            else:
                print(json.dumps(chosen, indent=2) if args.json else advise.render_one(chosen))
            return 0
    except (ValueError, OSError) as exc:
        print(f"siftctx advise: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.json else advise.render(result, args.all))
    return 0


def _cmd_learn(args) -> int:
    from siftctx import learn, memory

    project = None if args.all_projects else memory.current_project()
    groups = learn.patterns(project)
    everything = learn.pending(project, noise=True)
    hidden = len(everything) - sum(len(g["ids"]) for g in groups)
    if args.show_hidden:
        rows = [{**r, "ids": [r["id"]], "variants": []} for r in everything]
        hidden = 0
    else:
        rows = groups
    if args.ids:
        wanted = {int(i) for i in args.ids.split(",") if i.strip()}
        grouped = {i: g["ids"] for g in groups for i in g["ids"]}
        # The wording picked is the one kept; its near-duplicates are settled with it.
        rows = [
            {**r, "ids": grouped.get(r["id"], [r["id"]]), "variants": []}
            for r in everything
            if r["id"] in wanted
        ]
    note = f"{hidden} more don't look typed by you: siftctx learn --show-hidden"
    if not rows:
        print("No new corrections found. They're collected as you use wrapped agents.")
        if hidden and not args.ids:
            print(note)
        return 0
    if not (args.apply or args.to_memory or args.dismiss):
        print("Corrections you've given your agents (most repeated first):\n")
        for r in rows:
            times = f"{r['count']}x" if r["count"] > 1 else "1x"
            print(f"  #{r['id']:<4} {times:>4}  {r['text']}")
            for v in r["variants"]:
                print(f"               also: {v}")
        if hidden and not args.ids:
            print(f"\n{note}")
        print(
            "\nKeep some:   siftctx learn --ids 3,5 --apply CLAUDE.md   (or AGENTS.md, GEMINI.md)"
        )
        print("             siftctx learn --ids 3,5 --to-memory")
        print("Dismiss:     siftctx learn --ids 4 --dismiss")
        return 0
    ids = [i for r in rows for i in r["ids"]]
    if args.dismiss:
        learn.set_status(ids, "dismissed")
        print(f"Dismissed {len(rows)}.")
        return 0
    if args.apply:
        added = learn.apply_to_file([r["text"] for r in rows], args.apply)
        print(f"Added {added} preference(s) to {args.apply}.")
    if args.to_memory:
        for r in rows:
            memory.add(r["text"], project=r["project"], kind="preference", agent="learn")
        print(f"Saved {len(rows)} memories.")
    learn.set_status(ids, "applied")
    return 0


def _cmd_service(args) -> int:
    from siftctx import service

    if args.action == "install":
        print(service.install(args.port))
    elif args.action == "uninstall":
        print(service.uninstall())
    else:
        print(service.status())
    return 0


def _cmd_connect(args) -> int:
    import shutil

    from siftctx import connect, ui
    from siftctx.wrap import proxy_healthy

    agents = args.agents or [a for a in connect.AGENTS if shutil.which(a)]
    if not agents:
        print("Neither Claude Code nor Codex is installed.")
        return 1
    try:
        for msg in connect.connect(agents, args.port):
            ui.ok(msg)
    except SystemExit as exc:
        ui.fail(str(exc))
        return 1
    import time

    for _ in range(20):
        if proxy_healthy(args.port):
            break
        time.sleep(0.25)
    (ui.ok if proxy_healthy(args.port) else ui.warn)(
        f"Proxy on port {args.port}: "
        + ("running" if proxy_healthy(args.port) else "not answering yet")
    )
    print(ui.dim("New sessions use Siftctx. Restart open IDE windows and terminals to pick it up."))
    print(ui.dim("Undo any time with `siftctx disconnect`."))
    return 0


def _cmd_disconnect(args) -> int:
    from siftctx import connect, ui

    for msg in connect.disconnect(args.agents or None):
        ui.ok(msg)
    return 0


def _cmd_statusline(args) -> int:
    """Fast, quiet, one line: used by Claude Code's status bar, tmux, shell prompts."""
    if args.install or args.uninstall:
        from siftctx import connect, ui

        try:
            msg = connect.install_statusline() if args.install else connect.uninstall_statusline()
        except SystemExit as exc:
            ui.fail(str(exc))
            return 1
        ui.ok(msg)
        return 0
    import time

    from siftctx import power, pricing
    from siftctx.store import default_store
    from siftctx.wrap import proxy_healthy

    claude = _read_statusline_input()
    # Claude Code's status bar shows ANSI colours; plain text elsewhere unless a terminal.
    color = not os.environ.get("NO_COLOR") and bool(claude or sys.stdout.isatty())
    running = proxy_healthy(args.port) and power.is_on()
    state = _paint(GREEN if running else RED, "● on" if running else "○ off", color)
    parts = []
    try:
        store = default_store()
        now = time.time()
        midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))

        def saved(st: dict) -> str:
            text = f"{_compact(st['tokens_saved'])} tokens"
            if st["usd_saved"] >= 0.005:
                text += f" ({pricing.money(st['usd_saved'])})"
            return text

        start = os.environ.get("SIFTCTX_SESSION_START")
        if start and not args.today:
            session = store.stats(float(start), os.environ.get("SIFTCTX_PROJECT") or None)
            parts.append(_paint(CYAN, f"saved {saved(session)} this session", color))
        parts.append(_paint(CYAN, f"saved {saved(store.stats(midnight))} today", color))
    except Exception:
        pass
    parts.extend(_claude_usage(claude, color))
    sep = _paint(DIM, " · ", color)
    print(sep.join([f"{_paint(INDIGO, 'siftctx', color)} {state}", *parts]))
    return 0


def _read_statusline_input() -> dict:
    """The JSON Claude Code sends on stdin; empty when run from a shell or tmux."""
    try:
        import select

        if sys.stdin is None or sys.stdin.isatty():
            return {}
        if not select.select([sys.stdin], [], [], 0.2)[0]:
            return {}
        data = json.loads(sys.stdin.read() or "{}")
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


GREEN, YELLOW, RED, DIM, BOLD = "32", "33", "31", "2", "1"
# Brand indigo and mint (siftctx/ui.py), for the name and the saved figures.
INDIGO, CYAN = "1;38;5;105", "38;5;79"


def _paint(code: str, text: str, on: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if on else text


def _level(left_percent: float) -> str:
    """Green while plenty is left, yellow when it's getting low, red when nearly gone."""
    return GREEN if left_percent > 50 else YELLOW if left_percent > 20 else RED


def _claude_usage(data: dict, color: bool = False) -> list[str]:
    """Context used now, and what's left of the 5-hour and weekly plan limits."""
    import time

    out = []
    ctx = data.get("context_window") or {}
    used, size = ctx.get("total_input_tokens"), ctx.get("context_window_size")
    if isinstance(used, (int, float)) and isinstance(size, (int, float)) and size > 0:
        text = f"context {_compact(used)}/{_compact(size)}"
        out.append(_paint(_level(100 - 100 * used / size), text, color))
    limits = data.get("rate_limits") or {}
    for key, label, fmt in (("five_hour", "5h", "%H:%M"), ("seven_day", "week", "%a %H:%M")):
        window = limits.get(key) or {}
        pct = window.get("used_percentage")
        if not isinstance(pct, (int, float)):
            continue
        left = max(0, 100 - pct)
        text = f"{label} {left:.0f}% left"
        reset = window.get("resets_at")
        if isinstance(reset, (int, float)) and reset > time.time():
            text += f" (resets {time.strftime(fmt, time.localtime(reset))})"
        out.append(_paint(_level(left), text, color))
    return out


def _compact(n: float) -> str:
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= size:
            return f"{n / size:.1f}".rstrip("0").rstrip(".") + suffix
    return str(int(n))


def _cmd_tray(args) -> int:
    from siftctx import tray, ui

    if args.install:
        ui.ok(tray.install_login_item(args.port))
        return 0
    if args.uninstall:
        ui.ok(tray.uninstall_login_item())
        return 0
    tray.run(args.port)
    return 0


def _cmd_compress(args) -> int:
    from siftctx import compress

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


def _cmd_retrieve(args) -> int:
    from siftctx.mcp_server import retrieve

    print(retrieve(args.ref, args.query))
    return 0


def _cmd_search(args) -> int:
    from siftctx.mcp_server import search_all

    print(search_all(args.query))
    return 0


def _cmd_config(args) -> int:
    from siftctx import config

    path = config.config_path()
    if path.exists():
        print(f"# {path}\n")
        print(path.read_text())
    else:
        print(f"No config file yet. Create {path}; every key is optional:\n")
        print(config.__doc__.split("Example:", 1)[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
