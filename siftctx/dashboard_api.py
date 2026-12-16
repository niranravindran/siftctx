"""Dashboard management API: memories, learned corrections, settings.

Safety: the API only answers requests addressed to localhost (blocks DNS
rebinding), and every change needs a per-install token that is embedded in the
dashboard page. Another website open in your browser can't read the token, so
it can't change anything here.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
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
    ("compression", "images", bool, "Downscale oversized images"),
    (
        "compression",
        "aggressive",
        bool,
        "Aggressive mode: compress more, including older tool results and file reads",
    ),
    ("compression", "min_tokens", int, "Leave tool results smaller than this alone (tokens)"),
    ("compression", "code_min_tokens", int, "Fold source code only above this size (tokens)"),
    ("compression", "protect_recent", int, "Leave this many latest tool results untouched"),
    ("compression", "budget_tokens", int, "Compress harder above this request size (0 = off)"),
    ("updates", "auto", bool, "Update Siftctx automatically"),
]


# Groups and longer help shown under each setting in the dashboard.
GROUPS = {
    "compression": "Compression",
    "steering": "Agent behaviour",
    "learning": "Memory and learning",
    "sessions": "Session notes",
    "updates": "Updates",
}
HELP = {
    "concise": "Adds a short instruction asking for brief answers. Fewer output tokens; "
    "answers get terser.",
    "inject_memories": "Adds your saved memories for the project to each conversation, so "
    "agents follow your decisions without being told again. Sent to the model provider.",
    "detect_corrections": "Spots messages like “don't use mocks here” and lists them under "
    "Learned, so you can keep them as memories. Stays on this machine.",
    "record": "Records what each session did: requests, files, commands and errors. Stored "
    "only in ~/.siftctx/store.db. Text inside <private> tags is never stored.",
    "inject": "When a new session starts, adds a short list of recent sessions in the same "
    "project. The list is sent to that agent's model provider.",
    "images": "Shrinks screenshots and images that are larger than the model can use.",
    "aggressive": "Also compresses older tool results and older file reads; the latest 8 stay "
    "untouched. Saves more, but agents may fetch details back with siftctx_retrieve more often.",
    "min_tokens": "Tool results under this size are sent as they are. Lower it to compress more.",
    "code_min_tokens": "Source files above this size are folded: signatures kept, long bodies "
    "shortened. Recent file reads are never folded.",
    "protect_recent": "The newest tool results are always sent in full, so the agent sees "
    "exactly what it just did.",
    "budget_tokens": "When a whole request is bigger than this, compress harder. 0 turns it off.",
    "auto": "Once a day the background service asks PyPI (pypi.org) for the latest version; "
    "PyPI sees your IP address, nothing else is sent. A new version is installed while no "
    "agent request is in progress, then the proxy restarts. Only for uv or pipx installs. "
    "Turn off to update yourself with `siftctx update`.",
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


def _write_ok(request: Request) -> bool:
    if not _host_ok(request):
        return False
    origin = request.headers.get("origin")
    if origin and (urlparse(origin).hostname or "") not in LOCAL_HOSTS:
        return False
    return secrets.compare_digest(request.headers.get("x-siftctx-token", ""), dashboard_token())


def _forbidden() -> Response:
    return JSONResponse({"error": "forbidden"}, status_code=403)


def current_settings() -> dict:
    cfg = config.load()
    defaults = Settings()
    out = []
    for section, key, kind, label in EDITABLE:
        if section == "compression":
            default = getattr(defaults, key)
        elif key in ("detect_corrections", "auto"):
            default = True
        else:
            default = False
        value = cfg.get(section, key, default)
        out.append(
            {
                "section": section,
                "key": key,
                "type": kind.__name__,
                "label": label,
                "value": kind(value),
                "default": default,
                "group": GROUPS.get(section, section),
                "help": HELP.get(key, ""),
            }
        )
    return {"settings": out, "path": str(config.config_path())}


def routes(on_change: Callable[[], None] | None = None) -> list[Route]:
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
        q = request.query_params.get("q", "")
        rows = sessions.search(q, None, 100) if q.strip() else sessions.recent(None, 100)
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
        return JSONResponse({"corrections": learn.pending(None)})

    async def act_correction(request: Request) -> Response:
        if not _write_ok(request):
            return _forbidden()
        cid = int(request.path_params["cid"])
        action = (await request.json()).get("action")
        rows = [r for r in learn.pending(None) if r["id"] == cid]
        if not rows:
            return JSONResponse({"error": "not found"}, status_code=404)
        if action == "memory":
            memory.add(
                rows[0]["text"], project=rows[0]["project"], kind="preference", agent="learn"
            )
            learn.set_status([cid], "applied")
        elif action == "dismiss":
            learn.set_status([cid], "dismissed")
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
        data = await request.json()
        updates: dict[str, dict] = {}
        for section, key, kind, _ in EDITABLE:
            if key in data:
                try:
                    value = kind(data[key])
                except (TypeError, ValueError):
                    return JSONResponse(
                        {"error": f"{key} must be {kind.__name__}"}, status_code=400
                    )
                if kind is int and value < 0:
                    return JSONResponse({"error": f"{key} can't be negative"}, status_code=400)
                updates.setdefault(section, {})[key] = value
        config.save(updates)
        changed()
        return JSONResponse(current_settings())

    async def get_version(request: Request) -> Response:
        if not _host_ok(request):
            return _forbidden()
        from siftctx import __version__, update

        if request.query_params.get("check") != "1":  # no network unless asked
            return JSONResponse({"installed": __version__})
        return JSONResponse(await run_in_threadpool(update.check))

    return [
        Route("/siftctx/api/version", get_version, methods=["GET"]),
        Route("/siftctx/api/sessions", get_sessions, methods=["GET"]),
        Route("/siftctx/api/sessions/{sid}", delete_session, methods=["DELETE"]),
        Route("/siftctx/api/memories", get_memories, methods=["GET"]),
        Route("/siftctx/api/memories", add_memory, methods=["POST"]),
        Route("/siftctx/api/memories/{mid:int}", delete_memory, methods=["DELETE"]),
        Route("/siftctx/api/corrections", get_corrections, methods=["GET"]),
        Route("/siftctx/api/corrections/{cid:int}", act_correction, methods=["POST"]),
        Route("/siftctx/api/settings", get_settings, methods=["GET"]),
        Route("/siftctx/api/settings", save_settings, methods=["POST"]),
    ]
