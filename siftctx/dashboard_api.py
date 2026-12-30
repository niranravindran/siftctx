"""Dashboard management API: memories, learned corrections, settings.

Safety: the API only answers requests addressed to localhost (blocks DNS
rebinding), and every change needs a per-install token that is embedded in the
dashboard page. Another website open in your browser can't read the token, so
it can't change anything here.
"""

from __future__ import annotations

import ipaddress
import math
import os
import re
import secrets
from collections.abc import Callable
from dataclasses import asdict
from urllib.parse import urlparse

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from siftctx import config, learn, memory, sessions
from siftctx.pipeline import Settings
from siftctx.store import home_dir

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

# Settings the dashboard can change: (section, key, type, description)
EDITABLE = [
    ("steering", "concise", bool, "Ask agents for shorter answers"),
    ("steering", "inject_memories", bool, "Give agents your saved memories automatically"),
    ("learning", "detect_corrections", bool, "Notice corrections you give agents"),
    ("sessions", "record", bool, "Keep notes on each coding session (stored on this machine)"),
    (
        "sessions",
        "inject",
        bool,
        "Show agents earlier sessions in the project when a new one starts "
        "(sent to that agent's model provider)",
    ),
    (
        "sessions",
        "after_compaction",
        bool,
        "Remind agents of instructions, edits and open errors after they compact a "
        "conversation (sent to that agent's model provider)",
    ),
    ("compression", "images", bool, "Downscale oversized images"),
    (
        "compression",
        "aggressive",
        bool,
        "Aggressive mode: compress more, including older tool results and file reads",
    ),
    (
        "compression",
        "dedupe_reads",
        bool,
        "Point repeated identical file reads at the earlier copy",
    ),
    ("compression", "min_tokens", int, "Leave tool results smaller than this alone (tokens)"),
    ("compression", "code_min_tokens", int, "Fold source code only above this size (tokens)"),
    ("compression", "protect_recent", int, "Leave this many latest tool results untouched"),
    ("compression", "budget_tokens", int, "Compress harder above this request size (0 = off)"),
    ("compression", "min_saving", float, "Only replace a result if it gets this much smaller"),
    ("compression", "image_max_edge", int, "Longest image side after downscaling (pixels)"),
    ("compression", "protected_tools", list, "Never compress these tools"),
    ("retrieval", "embeddings", bool, "Search stored originals by meaning, not just words"),
    ("updates", "auto", bool, "Update Siftctx automatically"),
    ("notifications", "limits", bool, "Notify me when a plan's usage limit is close"),
]

# Shown under "Show advanced settings": fine-tuning most people never need.
ADVANCED = {
    "min_tokens",
    "code_min_tokens",
    "protect_recent",
    "budget_tokens",
    "min_saving",
    "image_max_edge",
    "protected_tools",
    "embeddings",
}
REF = re.compile(r"[A-Za-z0-9_-]{1,64}")
PAGE_CHARS = 500_000  # one page of a stored original for the editor extension
LIMITS = {"min_saving": (0.0, 0.9), "image_max_edge": (256, 8000)}


# Groups and longer help shown under each setting in the dashboard.
GROUPS = {
    "compression": "Compression",
    "steering": "Agent behaviour",
    "learning": "Memory and learning",
    "retrieval": "Memory and learning",
    "sessions": "Session notes",
    "updates": "Updates",
    "notifications": "Notifications",
}
HELP = {
    "limits": "A desktop notification at 80% and 95% of a 5-hour or weekly limit, and when "
    "one is reached, so you can switch accounts in time. Shown by the menu-bar or tray icon.",
    "concise": "Adds one fixed instruction to the system prompt asking for shorter prose "
    "replies. Code, commands and tool calls are unaffected. Aims to cut output tokens; "
    "the saving isn't measured.",
    "inject_memories": "Adds your saved memories for the project to each conversation, so "
    "agents follow your decisions without being told again. Sent to the model provider.",
    "detect_corrections": "Spots messages like “don't use mocks here” and lists them under "
    "Learned, so you can keep them as memories. Stays on this machine.",
    "record": "Records what each session did: requests, files, commands and errors. Stored "
    "only in ~/.siftctx/store.db. Text inside <private> tags is never stored.",
    "inject": "When a new session starts, adds a short list of recent sessions in the same "
    "project. The list is sent to that agent's model provider.",
    "after_compaction": "When Claude Code or Codex compacts a conversation, adds one note of up "
    "to about 500 tokens from what was recorded before it. Needs session notes to be on. The "
    "note is sent to that agent's model provider.",
    "images": "Shrinks screenshots and images that are larger than the model can use.",
    "aggressive": "Also compresses older tool results and older file reads; the latest 8 stay "
    "untouched. Saves more, but agents may fetch details back with siftctx_retrieve more often.",
    "dedupe_reads": "When an agent reads a file again and gets exactly the same text as an "
    "earlier read still in the conversation, with no edit to that file in between, the "
    "repeat becomes a short pointer to the earlier read.",
    "min_tokens": "Tool results under this size are sent as they are. Lower it to compress more.",
    "code_min_tokens": "Source files above this size are folded: signatures kept, long bodies "
    "shortened. Recent file reads are never folded.",
    "protect_recent": "The newest tool results are always sent in full, so the agent sees "
    "exactly what it just did.",
    "budget_tokens": "When a whole request is bigger than this, compress harder. 0 turns it off.",
    "min_saving": "0.2 means a result must shrink by at least 20%, otherwise the original is "
    "sent unchanged.",
    "image_max_edge": "Images are scaled down so their longest side is at most this many pixels.",
    "protected_tools": "Tool names whose results are always sent in full, one per line. Edits, "
    "writes and recent file reads are already protected.",
    "embeddings": "Lets siftctx_search find stored output by meaning. Needs the 'embeddings' "
    "extra (pip install 'siftctx[embeddings]'); runs on this machine.",
    "auto": "Once a day the background service asks PyPI (pypi.org) for the latest version; "
    "PyPI sees your IP address, nothing else is sent. A new version is installed while no "
    "agent request is in progress, then the proxy restarts. Only for uv or pipx installs. "
    "Turn off to update yourself with: siftctx update.",
}


def dashboard_token() -> str:
    path = home_dir() / "dashboard-token"
    if not path.exists():
        path.write_text(secrets.token_hex(16))
        path.chmod(0o600)
    return path.read_text().strip()


def _host_ok(request: Request) -> bool:
    host = (request.headers.get("host") or "").rsplit(":", 1)[0]
    return host in LOCAL_HOSTS


def _client_ok(request: Request) -> bool:
    """The connection itself comes from this machine. With `--host 0.0.0.0` the
    Host header alone could be faked from the network. In Docker (whose port is
    published on the host's 127.0.0.1 only) set SIFTCTX_DASHBOARD_ANY_CLIENT=1."""
    if os.environ.get("SIFTCTX_DASHBOARD_ANY_CLIENT") == "1":
        return True
    client = request.client.host if request.client else ""
    if client in ("testclient", "testserver"):  # Starlette's test client
        return True
    try:
        return ipaddress.ip_address(client.split("%")[0]).is_loopback
    except ValueError:
        return False


def page_ok(request: Request) -> bool:
    return _host_ok(request) and _client_ok(request)


def _write_ok(request: Request) -> bool:
    if not page_ok(request):
        return False
    origin = request.headers.get("origin")
    if origin and (urlparse(origin).hostname or "") not in LOCAL_HOSTS:
        return False
    return secrets.compare_digest(request.headers.get("x-siftctx-token", ""), dashboard_token())


def _forbidden() -> Response:
    return JSONResponse({"error": "forbidden"}, status_code=403)


def _default(section: str, key: str, kind: type):
    if section == "compression":
        value = getattr(Settings(), key)
        if key == "protected_tools":
            return []  # added to the built-in list, which isn't editable
        return value
    return key in ("detect_corrections", "auto", "limits")


def current_settings() -> dict:
    cfg = config.load()
    out = []
    for section, key, kind, label in EDITABLE:
        default = _default(section, key, kind)
        value = cfg.get(section, key, default)
        value = [str(v) for v in value] if kind is list else kind(value)
        out.append(
            {
                "section": section,
                "key": key,
                "type": kind.__name__,
                "label": label,
                "value": value,
                "default": default,
                "group": GROUPS.get(section, section),
                "help": HELP.get(key, ""),
                "advanced": key in ADVANCED,
                "limits": LIMITS.get(key),
            }
        )
    return {"settings": out, "path": str(config.config_path())}


def _parse_setting(key: str, kind: type, raw):
    """A value from the dashboard, checked; raises ValueError with a message."""
    if kind is list:
        items = raw.splitlines() if isinstance(raw, str) else raw
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            raise ValueError(f"{key} must be a list of names")
        names = sorted({i.strip() for i in items if i.strip()})
        bad = [n for n in names if not re.fullmatch(r"[A-Za-z0-9_.:\-]{1,128}", n)]
        if bad:
            raise ValueError(f"Not a tool name: {bad[0]!r} (letters, numbers, _ . : -)")
        return names
    if kind is bool:
        if not isinstance(raw, bool):
            raise ValueError(f"{key} must be on or off")
        return raw
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{key} must be a number")
    if raw != raw or raw in (float("inf"), float("-inf")):
        raise ValueError(f"{key} must be a number")
    if kind is int and raw != int(raw):
        raise ValueError(f"{key} must be a whole number")
    value = kind(raw)
    if value < 0:
        raise ValueError(f"{key} can't be negative")
    low, high = LIMITS.get(key, (None, None))
    if low is not None and not low <= value <= high:
        raise ValueError(f"{key} must be between {low} and {high}")
    return value


def routes(on_change: Callable[[], None] | None = None, store=None) -> list[Route]:
    def changed() -> None:
        if on_change:
            on_change()

    async def get_memories(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        q = request.query_params.get("q", "")
        rows = memory.search(q, None, 200) if q.strip() else memory.list_memories(None, 200)
        return JSONResponse({"memories": rows})

    async def add_memory(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        data = await request.json()
        text = str(data.get("text", "")).strip()
        if not text:
            return JSONResponse({"error": "text is required"}, status_code=400)
        mid = memory.add(
            text,
            project=str(data.get("project", "")).strip(),
            kind=str(data.get("kind", "note")),
            agent="dashboard",
        )
        return JSONResponse({"id": mid})

    async def delete_memory(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        return JSONResponse({"deleted": memory.forget(int(request.path_params["mid"]))})

    async def get_sessions(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        params = request.query_params
        rows = await run_in_threadpool(
            sessions.find,
            params.get("q", ""),
            params.get("file", ""),
            params.get("error", ""),
            None,
            100,
        )
        out = [
            {
                "id": r["id"],
                "project": r["project"],
                "agent": r["agent"],
                "started": r["started"],
                "updated": r["updated"],
                "title": r["title"],
                "turns": r["note"]["turns"],
                "edited": len(r["note"]["edited"]),
                "errors": len(r["note"]["errors"]),
                "matches": [{"kind": k, "text": t} for k, t in r["matches"]],
                "text": sessions.render(r),
            }
            for r in rows
        ]
        cfg = config.current()
        return JSONResponse(
            {
                "sessions": out,
                "recording": bool(cfg.get("sessions", "record", False)),
                "injecting": bool(cfg.get("sessions", "inject", False)),
            }
        )

    async def delete_session(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        return JSONResponse({"deleted": sessions.delete(request.path_params["sid"])})

    async def get_corrections(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        shown = learn.patterns(None)
        everything = len(learn.pending(None, noise=True))
        return JSONResponse(
            {"corrections": shown, "hidden": everything - sum(len(g["ids"]) for g in shown)}
        )

    async def act_correction(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        cid = int(request.path_params["cid"])
        action = (await request.json()).get("action")
        rows = [r for r in learn.pending(None, noise=True) if r["id"] == cid]
        if not rows:
            return JSONResponse({"error": "not found"}, status_code=404)
        # A listed correction stands for its near-duplicates: settle them together.
        ids = next((g["ids"] for g in learn.patterns(None) if cid in g["ids"]), [cid])
        if action == "memory":
            memory.add(
                rows[0]["text"], project=rows[0]["project"], kind="preference", agent="learn"
            )
            learn.set_status(ids, "applied")
        elif action == "dismiss":
            learn.set_status(ids, "dismissed")
        else:
            return JSONResponse({"error": "action must be memory or dismiss"}, status_code=400)
        return JSONResponse({"ok": True})

    async def get_settings(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        return JSONResponse(current_settings())

    async def save_settings(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return JSONResponse({"error": "expected a JSON object"}, status_code=400)
        updates: dict[str, dict] = {}
        for section, key, kind, _ in EDITABLE:
            if key in data:
                try:
                    value = _parse_setting(key, kind, data[key])
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=400)
                updates.setdefault(section, {})[key] = value
        config.save(updates)
        changed()
        return JSONResponse(current_settings())

    async def get_accounts(request: Request) -> Response:
        # Carries login emails: local clients only, like the page itself.
        if not page_ok(request):
            return _forbidden()
        from siftctx import accounts

        return JSONResponse(await run_in_threadpool(accounts.overview, store))

    async def change_account(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        from siftctx import accounts

        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return JSONResponse({"error": "expected a JSON object"}, status_code=400)
        action, agent, name = data.get("action"), data.get("agent"), data.get("name")
        if not all(isinstance(v, str) for v in (action, agent, name)) or (
            "on" in data and not isinstance(data["on"], bool)
        ):
            return JSONResponse({"error": "expected action, agent, name"}, status_code=400)
        try:
            if action == "add":
                await run_in_threadpool(accounts.create, agent, name.strip())
            elif action == "share":
                await run_in_threadpool(
                    accounts.set_share, agent, name, str(data.get("what")), bool(data.get("on"))
                )
            elif action == "remove":
                await run_in_threadpool(accounts.remove, agent, name)
            elif action == "open":
                folder = data.get("folder")
                if not isinstance(folder, str):
                    return JSONResponse({"error": "expected a folder"}, status_code=400)
                note = await run_in_threadpool(accounts.open_in_terminal, agent, name, folder)
                return JSONResponse({"ok": True, "note": note})
            else:
                raise accounts.AccountError("Unknown action")
        except accounts.AccountError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except OSError as exc:
            return JSONResponse({"error": f"Couldn't change the files: {exc}"}, status_code=400)
        return JSONResponse(await run_in_threadpool(accounts.overview, store))

    async def get_integrations(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        from siftctx import connections, power

        folder = power.purge_folder()
        return JSONResponse(
            {
                "items": await run_in_threadpool(connections.status),
                "purge_folder": str(folder) if folder else None,
                "can_uninstall": await run_in_threadpool(power.can_uninstall_here),
            }
        )

    async def uninstall(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        from siftctx import power

        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("purge"), bool):
            return JSONResponse({"error": "expected {purge}"}, status_code=400)
        try:
            log = await run_in_threadpool(power.start_uninstall, data["purge"])
        except (RuntimeError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "log": log})

    async def change_integration(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        from siftctx import connections

        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("on"), bool):
            return JSONResponse({"error": "expected {key, on}"}, status_code=400)
        server = request.scope.get("server") or ("", 8787)
        port = int(server[1] or 8787)  # the port this proxy listens on, not the Host header
        try:
            message = await run_in_threadpool(
                connections.change, str(data.get("key")), data["on"], port
            )
        except connections.IntegrationError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(
            {"message": message, "items": await run_in_threadpool(connections.status)}
        )

    async def get_version(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        from siftctx import __version__, update

        if request.query_params.get("check") != "1":  # no network unless asked
            return JSONResponse({"installed": __version__, "now": dict(update.NOW)})
        info = await run_in_threadpool(update.check)
        info["can_update"] = await run_in_threadpool(update.can_update_now)
        return JSONResponse(info)

    async def update_now(request: Request) -> Response:
        """The dashboard's Update now: install the new version and restart the service."""
        if not _write_ok(request):
            return _forbidden()
        from siftctx import proxy, update

        reason = await run_in_threadpool(update.can_update_now)
        if reason:
            return JSONResponse({"error": reason}, status_code=400)
        update.update_now(proxy.activity)
        return JSONResponse({"ok": True})

    async def get_doctor(request: Request) -> Response:
        """The health check (what `siftctx doctor` prints), run when the page asks.

        It runs programs and contacts the providers, so it needs the page token like a write.
        """
        if not _write_ok(request):
            return _forbidden()
        from siftctx import doctor

        port = (request.scope.get("server") or ("", 8787))[1] or 8787
        network = request.query_params.get("network") != "0"  # 0: skip contacting providers
        checks = await run_in_threadpool(doctor.run_checks, port, network, True)
        return JSONResponse(
            {"checks": [{"status": c.status, "name": c.name, "detail": c.detail} for c in checks]}
        )

    async def search_originals(request: Request) -> Response:
        """Stored originals matching a query (what siftctx_search returns to agents).

        Originals are tool output and can hold anything an agent read, so this needs
        the page token, like a write."""
        if not _write_ok(request):
            return _forbidden()
        from siftctx.store import default_store

        q = request.query_params.get("q", "")
        hits = await run_in_threadpool((store or default_store()).search_originals, q, 20)
        return JSONResponse({"hits": hits})

    async def get_original(request: Request) -> Response:
        """One stored original by ref, in pages (offset, end, total), or the parts
        matching ?q= (what siftctx_retrieve returns)."""
        if not _write_ok(request):
            return _forbidden()
        from siftctx import mcp_server
        from siftctx.store import default_store

        ref = request.path_params["ref"]
        if not REF.fullmatch(ref):
            return JSONResponse({"error": "not a ref"}, status_code=400)
        try:
            offset = max(0, int(request.query_params.get("offset", "0")))
        except ValueError:
            return JSONResponse({"error": "offset must be a number"}, status_code=400)
        q = request.query_params.get("q", "")
        original = await run_in_threadpool((store or default_store()).get, ref)
        if original is None:
            return JSONResponse({"ref": ref, "found": False, "text": ""})
        if q.strip():
            text = await run_in_threadpool(mcp_server.retrieve, ref, q, 0, store)
            return JSONResponse({"ref": ref, "found": True, "text": text, "query": q})
        chunk = original[offset : offset + PAGE_CHARS]
        return JSONResponse(
            {
                "ref": ref,
                "found": True,
                "text": chunk,
                "offset": offset,
                "end": offset + len(chunk),
                "total": len(original),
            }
        )

    async def get_request_items(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        from siftctx.store import default_store

        try:
            ts = float(request.query_params.get("ts", ""))
        except ValueError:
            return JSONResponse({"error": "expected ts"}, status_code=400)
        agent = request.query_params.get("agent", "")
        items = await run_in_threadpool((store or default_store()).request_items, ts, agent)
        return JSONResponse({"items": items})

    async def preview_original(request: Request) -> Response:
        """What today's settings make of a stored original (tool output, so it needs
        the page token). The version an agent saw also depended on its question."""
        if not _write_ok(request):
            return _forbidden()
        from siftctx.store import default_store

        ref = request.path_params["ref"]
        if not REF.fullmatch(ref):
            return JSONResponse({"error": "not a ref"}, status_code=400)
        original = await run_in_threadpool((store or default_store()).get, ref)
        if original is None:
            return JSONResponse({"found": False, "text": ""})

        def shorten() -> str:
            from dataclasses import replace

            from siftctx.pipeline import compress

            settings = replace(Settings.from_config(config.current()), reversible=False)
            msgs = [{"role": "tool", "tool_call_id": "p", "content": original}]
            return compress(msgs, settings).messages[0]["content"]

        text = await run_in_threadpool(shorten)
        return JSONResponse({"found": True, "text": text[:PAGE_CHARS], "same": text == original})

    async def get_discover(request: Request) -> Response:
        if not page_ok(request):
            return _forbidden()
        from siftctx.discover import REASONS
        from siftctx.store import default_store

        try:
            since = float(request.query_params.get("since", "0"))
        except ValueError:
            since = float("nan")
        if not math.isfinite(since):
            return JSONResponse({"error": "since must be a number"}, status_code=400)
        report = await run_in_threadpool((store or default_store()).discover, since)
        for row in report["rows"]:
            row["why"] = REASONS[row["reason"]]
        return JSONResponse(report)

    async def get_rules(request: Request) -> Response:
        if not page_ok(request):
            return _forbidden()
        from siftctx import rules

        parsed, problems = rules.parse(config.current().rules)
        return JSONResponse({"rules": [asdict(r) for r in parsed], "problems": problems})

    async def get_advice(request: Request) -> Response:
        # Reads a folder of the caller's choice, so it needs the page's token
        # even though nothing is written.
        if not _write_ok(request):
            return _forbidden()
        from siftctx import advise, projects
        from siftctx.store import default_store

        try:
            data = await request.json()
        except ValueError:
            data = None
        path = data.get("path") if isinstance(data, dict) else None
        if not isinstance(path, str) or not path.strip():
            return JSONResponse({"error": "expected path"}, status_code=400)
        try:
            folder = await run_in_threadpool(projects.resolve, path)
            result = await run_in_threadpool(advise.advise, folder, store)
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(
            result
            | {"savings": (store or default_store()).project_totals(result["project"]["name"])}
        )

    async def get_projects(request: Request) -> Response:
        if not page_ok(request):
            return _forbidden()
        from siftctx import projects

        return JSONResponse({"projects": await run_in_threadpool(projects.known)})

    async def browse_folders(request: Request) -> Response:
        # Lists folders of the caller's choice, so it needs the page's token.
        if not _write_ok(request):
            return _forbidden()
        from siftctx import projects

        try:
            data = await request.json()
        except ValueError:
            data = None
        path = data.get("path", "") if isinstance(data, dict) else None
        if not isinstance(path, str):
            return JSONResponse({"error": "expected path"}, status_code=400)
        try:
            return JSONResponse(await run_in_threadpool(projects.browse, path))
        except (ValueError, OSError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def get_editors(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        from siftctx import editors

        return JSONResponse(await run_in_threadpool(editors.status))

    async def change_editor(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        from siftctx import editors

        try:
            data = await request.json()
        except ValueError:
            data = None
        if not (
            isinstance(data, dict)
            and isinstance(data.get("editor"), str)
            and isinstance(data.get("on"), bool)
        ):
            return JSONResponse({"error": "expected editor and on"}, status_code=400)
        fn = editors.install if data["on"] else editors.uninstall
        try:
            message = await run_in_threadpool(fn, data["editor"])
        except editors.EditorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"message": message, **await run_in_threadpool(editors.status)})

    return [
        Route("/siftctx/api/doctor", get_doctor, methods=["GET"]),
        Route("/siftctx/api/request-items", get_request_items, methods=["GET"]),
        Route("/siftctx/api/originals/{ref}/preview", preview_original, methods=["GET"]),
        Route("/siftctx/api/advise", get_advice, methods=["POST"]),
        Route("/siftctx/api/projects", get_projects, methods=["GET"]),
        Route("/siftctx/api/folders", browse_folders, methods=["POST"]),
        Route("/siftctx/api/editors", get_editors, methods=["GET"]),
        Route("/siftctx/api/originals", search_originals, methods=["GET"]),
        Route("/siftctx/api/originals/{ref}", get_original, methods=["GET"]),
        Route("/siftctx/api/editors", change_editor, methods=["POST"]),
        Route("/siftctx/api/version", get_version, methods=["GET"]),
        Route("/siftctx/api/update", update_now, methods=["POST"]),
        Route("/siftctx/api/integrations", get_integrations, methods=["GET"]),
        Route("/siftctx/api/integrations", change_integration, methods=["POST"]),
        Route("/siftctx/api/uninstall", uninstall, methods=["POST"]),
        Route("/siftctx/api/accounts", get_accounts, methods=["GET"]),
        Route("/siftctx/api/accounts", change_account, methods=["POST"]),
        Route("/siftctx/api/sessions", get_sessions, methods=["GET"]),
        Route("/siftctx/api/sessions/{sid}", delete_session, methods=["DELETE"]),
        Route("/siftctx/api/memories", get_memories, methods=["GET"]),
        Route("/siftctx/api/memories", add_memory, methods=["POST"]),
        Route("/siftctx/api/memories/{mid:int}", delete_memory, methods=["DELETE"]),
        Route("/siftctx/api/corrections", get_corrections, methods=["GET"]),
        Route("/siftctx/api/corrections/{cid:int}", act_correction, methods=["POST"]),
        Route("/siftctx/api/discover", get_discover, methods=["GET"]),
        Route("/siftctx/api/rules", get_rules, methods=["GET"]),
        Route("/siftctx/api/settings", get_settings, methods=["GET"]),
        Route("/siftctx/api/settings", save_settings, methods=["POST"]),
    ]
