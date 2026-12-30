"""Local proxy that compresses requests before forwarding them to the real provider.

Routing (first match wins):
  /copilot/<path>                        -> GitHub Copilot API     (siftctx wrap copilot)
  /gemini/<path>                         -> Gemini API             (siftctx wrap gemini, API key)
  /gemini-code-assist/<path>             -> Gemini Code Assist     (Gemini CLI, Google login)
  /u/<name>/<path>                       -> an upstream from [upstreams] in config.toml
  /v1/<path> + chatgpt-account-id header -> ChatGPT Codex backend  (Codex signed in with ChatGPT)
  /v1/chat/*, /v1/responses, ...         -> OpenAI API
  everything else                        -> Anthropic API          (Claude Code)

Requests to .../messages, .../chat/completions, .../responses and Gemini
...:generateContent are compressed; everything else passes through untouched.
Auth headers are forwarded as-is and are never stored or logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import json
import logging
import os
import re
import threading
import time
from importlib import resources

import anyio
import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from siftctx import config as config_mod
from siftctx import learn, limits, memory, sessions, tokens, usage
from siftctx.pipeline import Settings, compress, compress_contents, compress_input, dedupe_tools
from siftctx.store import default_store
from siftctx.tokens import count_messages

log = logging.getLogger("siftctx.proxy")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).rstrip("/")


ANTHROPIC_UPSTREAM = _env("SIFTCTX_ANTHROPIC_UPSTREAM", "https://api.anthropic.com")
OPENAI_UPSTREAM = _env("SIFTCTX_OPENAI_UPSTREAM", "https://api.openai.com")
CHATGPT_UPSTREAM = _env("SIFTCTX_CHATGPT_UPSTREAM", "https://chatgpt.com/backend-api/codex")
COPILOT_UPSTREAM = _env(
    "SIFTCTX_COPILOT_UPSTREAM",
    os.environ.get("GITHUB_COPILOT_API_URL", "https://api.githubcopilot.com"),
)
GEMINI_UPSTREAM = _env("SIFTCTX_GEMINI_UPSTREAM", "https://generativelanguage.googleapis.com")
CODE_ASSIST_UPSTREAM = _env("SIFTCTX_CODE_ASSIST_UPSTREAM", "https://cloudcode-pa.googleapis.com")

OPENAI_PREFIXES = ("/v1/chat/", "/v1/completions", "/v1/responses", "/v1/models", "/v1/embeddings")
COMPRESS_SUFFIXES = (
    "/messages",
    "/chat/completions",
    "/responses",
    ":generateContent",
    ":streamGenerateContent",
)
PREFIX_ROUTES = (  # path prefix -> (upstream name, base URL)
    ("/copilot", "copilot", lambda: COPILOT_UPSTREAM),
    ("/gemini-code-assist", "gemini", lambda: CODE_ASSIST_UPSTREAM),
    ("/gemini", "gemini", lambda: GEMINI_UPSTREAM),
)
AGENT_HEADER = "x-siftctx-agent"
PROJECT_HEADER = "x-siftctx-project"
PROFILE_HEADER = "x-siftctx-profile"

# Compressing takes milliseconds. If it ever takes this long something is stuck, and
# the agent matters more than the savings: the request goes out as it came in.
COMPRESS_TIMEOUT = 15.0
MODEL_TIMEOUT = 120.0  # with `prose_model`, the first request loads the model

HOP_BY_HOP = {
    "host",
    "content-length",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "proxy-authorization",
    "proxy-authenticate",
    AGENT_HEADER,
    PROJECT_HEADER,
    PROFILE_HEADER,
}

RANGES = {  # range -> (seconds back, bucket size); "today" starts at local midnight
    "today": (None, 3600),
    "24h": (86400, 3600),
    "7d": (7 * 86400, 6 * 3600),
    "30d": (30 * 86400, 86400),
    "all": (None, 86400),
}


def route_for(path: str, headers, upstreams: dict[str, str] | None = None) -> tuple[str, str]:
    """Return (upstream name, full upstream URL without query)."""
    for prefix, name, base in PREFIX_ROUTES:
        if path == prefix or path.startswith(prefix + "/"):
            return name, base() + (path[len(prefix) :] or "/")
    if path.startswith("/u/"):
        _, _, rest = path.partition("/u/")
        name, _, tail = rest.partition("/")
        base = (upstreams or {}).get(name)
        if base:
            return name, base + "/" + tail
    if path.startswith("/v1/") and "chatgpt-account-id" in headers:
        return "chatgpt", CHATGPT_UPSTREAM + path[len("/v1") :]
    if path.startswith(OPENAI_PREFIXES) and "anthropic-version" not in headers:
        return "openai", OPENAI_UPSTREAM + path
    return "anthropic", ANTHROPIC_UPSTREAM + path


def agent_for(upstream: str, headers) -> str:
    if headers.get(AGENT_HEADER):
        return headers[AGENT_HEADER].strip().lower()[:32]
    if upstream in ("copilot", "gemini"):
        return upstream
    ua = headers.get("user-agent", "").lower()
    for name in ("claude", "codex", "copilot", "gemini", "opencode"):
        if name in ua:
            return name
    return "other"


def subagent_of(headers) -> str:
    """Which sub-agent sent a request (Claude Code, Codex), or "" for the main conversation."""
    for name in ("x-claude-code-agent-id", "x-codex-parent-thread-id", "x-openai-subagent"):
        if headers.get(name):
            return headers[name][:128]
    return ""


def _profile_name(value: str) -> str:
    """The profile a wrapped agent tagged its request with; anything malformed is ignored."""
    value = value.strip()
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", value) else ""


def _forward_headers(headers, drop: set[str] = frozenset()) -> dict[str, str]:
    """Headers to send upstream. Siftctx's own (x-siftctx-*, such as the dashboard
    token) never leave this machine."""
    return {
        k: v
        for k, v in headers.items()
        if k.lower() not in HOP_BY_HOP | drop and not k.lower().startswith("x-siftctx-")
    }


def _decode_body(body: bytes, encoding: str) -> bytes | None:
    """Decode a compressed request body, or None if we can't (then it's forwarded as-is)."""
    try:
        if encoding == "gzip":
            return gzip.decompress(body)
        if encoding == "zstd":
            import zstandard

            return zstandard.ZstdDecompressor().decompressobj().decompress(body)
    except Exception:
        log.warning("could not decode %s request body; forwarding untouched", encoding)
    return None


def build_app(
    settings: Settings | None = None,
    store=None,
    transport: httpx.AsyncBaseTransport | None = None,
    cfg: config_mod.Config | None = None,
) -> Starlette:
    fixed = cfg is not None or settings is not None  # tests pass their own; don't reload
    state = {
        "cfg": cfg or config_mod.current(),
        "settings": settings,
        "mtime": _config_mtime(),
    }
    state["settings"] = settings or Settings.from_config(state["cfg"])
    store = store or default_store()
    client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=15.0), transport=transport)
    running: set[int] = set()  # compressions in progress
    stuck: set[int] = set()  # the ones given up on that are still running

    async def compress_body(plain: bytes, meta: dict, settings: Settings, *args, **kwargs):
        """`process_request` off the event loop (big conversations mustn't stall other
        requests), or the body unchanged if that fails or gets stuck."""
        if stuck:
            return plain  # don't make every request wait for the same problem
        job = id(meta)
        limit = MODEL_TIMEOUT if settings.prose_model else COMPRESS_TIMEOUT

        def work() -> bytes:
            running.add(job)
            try:
                return process_request(plain, settings, *args, meta=meta, **kwargs)
            finally:
                running.discard(job)
                stuck.discard(job)

        with anyio.move_on_after(limit):
            try:
                return await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
            except Exception:
                log.exception("compression failed; forwarding the request unchanged")
                meta.clear()
                return plain
        meta["abandoned"] = True  # the thread still has `meta`: it must not record savings
        stuck.add(job)
        if job not in running:  # it finished (or never started) just now
            stuck.discard(job)
        log.warning("compression took over %.0f s; forwarding unchanged", limit)
        return plain

    def reload() -> None:
        config_mod.current.cache_clear()
        state["cfg"] = config_mod.current()
        state["settings"] = Settings.from_config(state["cfg"])
        state["mtime"] = _config_mtime()
        log.info("settings reloaded from %s", config_mod.config_path())

    def current() -> tuple:
        # Pick up hand edits to config.toml without a restart.
        if not fixed and _config_mtime() != state["mtime"]:
            try:
                reload()
            except Exception:
                log.exception("config.toml has an error; keeping the previous settings")
                state["mtime"] = _config_mtime()
        return state["cfg"], state["settings"]

    async def proxy(request: Request) -> Response:
        cfg, settings = current()
        path = request.url.path
        lower = path.lower()  # routes match exactly; /SIFTCTX/... must not slip through
        if lower == "/siftctx" or lower.startswith("/siftctx/"):
            # Siftctx's own pages and API: a path this version doesn't know (say, from a
            # newer editor extension) is answered here, never sent to a provider.
            return JSONResponse({"error": "not found"}, status_code=404)
        upstream_name, url = route_for(path, request.headers, cfg.upstreams)
        if request.url.query:
            url += "?" + request.url.query
        body = await request.body()
        drop: set[str] = set()
        meta: dict = {}

        on = cfg.get("compression", "enabled", True)  # `siftctx disable` turns it off
        if on and request.method == "POST" and body and path.endswith(COMPRESS_SUFFIXES):
            encoding = request.headers.get("content-encoding", "").lower()
            plain = _decode_body(body, encoding) if encoding else body
            if plain is not None:
                new = await compress_body(
                    plain,
                    meta,
                    settings,
                    store,
                    cfg,
                    agent=agent_for(upstream_name, request.headers),
                    upstream=upstream_name,
                    project=request.headers.get(PROJECT_HEADER, ""),
                    profile=_profile_name(request.headers.get(PROFILE_HEADER, "")),
                    subagent=subagent_of(request.headers),
                )
                if new is not plain or encoding:
                    body = new
                    drop.add("content-encoding")  # we forward the decoded body

        upstream_req = client.build_request(
            request.method, url, headers=_forward_headers(request.headers, drop), content=body
        )
        try:
            upstream = await client.send(upstream_req, stream=True)
        except httpx.HTTPError as exc:
            # DNS, refused connection, TLS, timeout: one log line, and nothing from
            # the request (headers carry credentials) in the reply or the log.
            host = upstream_req.url.host
            log.warning("upstream %s unreachable: %s", host, type(exc).__name__)
            return JSONResponse({"error": f"upstream unreachable: {host}"}, status_code=502)
        label = agent_for(upstream_name, request.headers)
        profile = _profile_name(request.headers.get(PROFILE_HEADER, ""))
        limits.record(f"{label}:{profile}" if profile else label, upstream.headers)
        headers = {k: v for k, v in upstream.headers.items() if k.lower() not in HOP_BY_HOP}

        # Read the provider's usage figures from replies we can read as they pass.
        tap = None
        if meta.get("row") and upstream.is_success:
            tap = usage.Tap(encoding=upstream.headers.get("content-encoding", "identity"))
            tap = tap if tap.ok else None

        async def body():
            # Close the upstream on every exit, including a dropped connection
            # mid-stream (Starlette skips background tasks when the body raises).
            broken = False
            try:
                async for chunk in upstream.aiter_raw():
                    if tap is not None:
                        tap.feed(chunk)
                    yield chunk
            except httpx.HTTPError as exc:
                broken = True
                # The status line is already sent, so it can't become a 502: end the
                # body here (the client sees a cut-off reply) without a traceback.
                log.warning(
                    "upstream %s broke off mid-reply: %s", upstream_req.url.host, type(exc).__name__
                )
            finally:
                await upstream.aclose()
                if not broken and tap is not None and tap.ok:
                    # A SQLite write and a regex scan: keep them off the event loop.
                    asyncio.get_running_loop().run_in_executor(
                        None, _save_usage, store, meta["row"], tap, upstream_name
                    )

        # Pass bytes through exactly as received (including any gzip encoding).
        return StreamingResponse(body(), status_code=upstream.status_code, headers=headers)

    async def compress_api(request: Request) -> Response:
        """POST {"messages"|"input"|"contents": [...]} -> the compressed list and stats."""
        try:
            payload = _loads(await request.body())
        except ValueError:
            return JSONResponse({"error": "body must be JSON"}, status_code=400)
        for key, fn in (
            ("messages", compress),
            ("input", compress_input),
            ("contents", compress_contents),
        ):
            if isinstance(payload.get(key), list):
                result = fn(payload[key], settings=current()[1], store=store)
                return JSONResponse(
                    {
                        key: result.messages,
                        "tokens_before": result.tokens_before,
                        "tokens_after": result.tokens_after,
                        "tokens_saved": result.tokens_saved,
                        "compression_ratio": result.compression_ratio,
                        "items": [i.__dict__ for i in result.items],
                    }
                )
        return JSONResponse({"error": "expected messages, input or contents"}, status_code=400)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # Load the tokenizer now (~70 ms) rather than on the first request. A
        # daemon thread nobody waits for: offline, fetching the encoding can hang,
        # and that must not hold up shutdown (the default executor is joined).
        threading.Thread(target=tokens._encoder, name="siftctx-warm-tokenizer", daemon=True).start()
        yield
        await client.aclose()

    routes = dashboard_routes(store, on_change=None if fixed else reload) + [
        Route("/siftctx/api/compress", compress_api, methods=["POST"]),
        Route("/{path:path}", proxy, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]),
    ]
    return Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(CountRequests)])


# Requests in flight, for the automatic updater: it only restarts when quiet.
ACTIVITY = {"active": 0, "last_done": time.time()}


def _request_done() -> None:
    ACTIVITY["active"] = max(0, ACTIVITY["active"] - 1)
    ACTIVITY["last_done"] = time.time()


class CountRequests:
    """ASGI middleware counting proxied requests in flight. Counting at this layer
    covers every way a request ends: finished, failed, cancelled or disconnected."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith("/siftctx"):
            return await self.app(scope, receive, send)
        ACTIVITY["active"] += 1
        try:
            await self.app(scope, receive, send)
        finally:
            _request_done()


def activity() -> tuple[int, float]:
    return ACTIVITY["active"], ACTIVITY["last_done"]


def _config_mtime() -> float:
    try:
        return config_mod.config_path().stat().st_mtime
    except OSError:
        return 0.0


def _alerts_for(request, now: float | None = None) -> list[dict]:
    """Usage-limit alerts; account names only for this machine (see _client_ok)."""
    from siftctx import dashboard_api

    alerts = limits.alerts(now)
    if dashboard_api._client_ok(request):
        return alerts
    return [{**a, "label": "", "account": "An account"} for a in alerts]


def dashboard_routes(store, on_change=None) -> list[Route]:
    from siftctx import dashboard_api

    def forbidden() -> Response:
        return JSONResponse({"error": "forbidden"}, status_code=403)

    async def health(_: Request) -> Response:
        from siftctx import __version__

        return JSONResponse({"ok": True, "service": "siftctx", "version": __version__})

    async def stats(request: Request) -> Response:
        if not dashboard_api._host_ok(request):
            return forbidden()
        return JSONResponse(store.stats())

    async def api(request: Request) -> Response:
        if not dashboard_api._host_ok(request):
            return forbidden()
        key = request.query_params.get("range", "today")
        if key not in RANGES:
            key = "today"
        back, bucket = RANGES[key]
        now = time.time()
        if key == "today":  # same window as the tray and status line
            since = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        else:
            since = now - back if back else 0.0
        from siftctx import power, savings

        return JSONResponse(
            {
                "range": key,
                "enabled": power.is_on(),
                "since": since,
                "money": savings.overview(store, now),
                "context": store.context(since),
                "session": store.current_session(now=now),
                "alerts": _alerts_for(request, now),
                **store.dashboard(since, bucket),
            }
        )

    async def status(request: Request) -> Response:
        """Small summary for editor status bars and the tray: today, total, alerts."""
        if not dashboard_api.page_ok(request):
            return forbidden()
        from siftctx import __version__, power, savings

        m = savings.overview(store)
        cfg = config_mod.current()
        return JSONResponse(
            {
                "version": __version__,
                "money": m,
                "today": {"tokens_saved": m["tokens_saved_today"], "usd_saved": m["usd_today"]},
                "session": store.current_session(),
                "enabled": power.is_on(),
                "alerts": _alerts_for(request),
                "notify_limits": bool(cfg.get("notifications", "limits", True)),
            }
        )

    async def page(request: Request) -> Response:
        # The page carries the write token, so only serve it to localhost names
        # (a DNS-rebinding site would otherwise be able to read it).
        if not dashboard_api.page_ok(request):
            return forbidden()
        html = resources.files("siftctx").joinpath("dashboard.html").read_text("utf-8")
        html = html.replace("__SIFTCTX_TOKEN__", dashboard_api.dashboard_token())
        return HTMLResponse(html, headers={"cache-control": "no-store"})

    async def popover(request: Request) -> Response:
        # The menu-bar popover: read-only, carries no write token.
        if not dashboard_api.page_ok(request):
            return forbidden()
        html = resources.files("siftctx").joinpath("popover.html").read_text("utf-8")
        return HTMLResponse(html, headers={"cache-control": "no-store"})

    async def manifest(request: Request) -> Response:
        from siftctx import brand

        # Lets Chrome and Edge install the dashboard as its own app window.
        if not dashboard_api._host_ok(request):
            return forbidden()
        # Chrome keeps an installed app's icon until the manifest names a new URL,
        # so the URL carries a hash of the icon: a new logo replaces the old one.
        data = resources.files("siftctx").joinpath("app-icon.png").read_bytes()
        icon = "/siftctx/app-icon.png?v=" + hashlib.sha256(data).hexdigest()[:12]
        return JSONResponse(
            {
                "id": "/siftctx",
                "name": "Siftctx",
                "short_name": "Siftctx",
                "description": "Tokens your coding agents didn't have to send",
                "start_url": "/siftctx",
                "scope": "/siftctx",
                "display": "standalone",
                "background_color": brand.PAGE_DARK,
                "theme_color": brand.ACCENT,
                # "any" only: the tile has its own rounded corners and margin, which
                # a maskable crop would cut into.
                "icons": [{"src": icon, "sizes": "512x512", "type": "image/png"}],
            },
            media_type="application/manifest+json",
        )

    async def app_icon(request: Request) -> Response:
        if not dashboard_api._host_ok(request):
            return forbidden()
        data = resources.files("siftctx").joinpath("app-icon.png").read_bytes()
        return Response(data, media_type="image/png", headers={"cache-control": "max-age=86400"})

    return [
        Route("/siftctx/manifest.webmanifest", manifest),
        Route("/siftctx/app-icon.png", app_icon),
        Route("/siftctx/health", health),
        Route("/siftctx/popover", popover),
        Route("/siftctx/stats", stats),
        Route("/siftctx/api/dashboard", api),
        Route("/siftctx/api/status", status),
        Route("/siftctx", page),
        Route("/siftctx/dashboard", page),
        *dashboard_api.routes(on_change, store),
    ]


# ---------------------------------------------------------------- request processing


# Requests carry untrusted tool output, so they are parsed and written with the
# standard library only: orjson has unfixed memory-safety bugs (CVE-2026-120506,
# CVE-2026-111186) and can mix up object keys (CVE-2026-111182).
def _finite(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")):
        raise ValueError(f"number out of range: {text[:40]}")
    return value


def _not_json(name: str):
    raise ValueError(f"{name} is not valid JSON")


def _loads(body: bytes):
    """Parse a body, or raise ValueError if it couldn't be written back faithfully."""
    try:
        return json.loads(body, parse_float=_finite, parse_constant=_not_json)
    except RecursionError:
        raise ValueError("JSON is nested too deeply") from None


def _dumps(payload) -> bytes:
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:
        # ASCII escapes keep lone surrogates valid (UTF-8 can't encode them).
        return json.dumps(payload, separators=(",", ":")).encode("ascii")


def _conversation(payload: dict) -> tuple[dict, str, object] | None:
    """Find the conversation list: (container, key, compress function)."""
    if isinstance(payload.get("messages"), list):
        return payload, "messages", compress
    if isinstance(payload.get("input"), list):
        return payload, "input", compress_input
    if isinstance(payload.get("contents"), list):
        return payload, "contents", compress_contents
    inner = payload.get("request")  # Gemini Code Assist wraps the request
    if isinstance(inner, dict) and isinstance(inner.get("contents"), list):
        return inner, "contents", compress_contents
    return None


def process_request(
    body: bytes,
    settings: Settings,
    store,
    cfg: config_mod.Config,
    agent: str,
    upstream: str,
    project: str = "",
    profile: str = "",
    meta: dict | None = None,
    subagent: str = "",
) -> bytes:
    """Compress a request body. `meta` gets the request's log row ("row")."""
    started = time.perf_counter()
    try:
        payload = _loads(body)
    except ValueError:
        return body
    if not isinstance(payload, dict):
        return body
    found = _conversation(payload)
    if not found:
        return body
    container, key, fn = found
    original = container[key]
    # Before steering adds anything (concise mode, memories, session notes).
    system, tools = _overhead(payload, container, key)
    try:
        result = fn(original, settings=settings, store=store)
    except Exception:  # never break a request because compression failed
        log.exception("compression failed; forwarding the conversation uncompressed")
        result = None

    changed = bool(result and result.items)
    if changed:
        container[key] = result.messages
    try:
        holder = payload if isinstance(payload.get("tools"), list) else container
        deduped = dedupe_tools(holder.get("tools"), settings)
        if deduped:
            holder["tools"] = deduped[0]
            changed = True
            log.info("%s: tool definitions %d -> %d tokens", agent, deduped[1], deduped[2])
    except Exception:
        log.exception("tool definition dedupe failed; continuing")
    session_context = ""
    if not project:
        try:
            project = sessions.project_from_request(payload, original)
        except Exception:
            log.exception("couldn't read the project; continuing")
    try:
        if cfg.get("sessions", "record", False):
            session_context = sessions.observe(
                original,
                key,
                agent,
                project,
                store=store,
                inject=bool(cfg.get("sessions", "inject", False)),
                has_tools=bool(payload.get("tools") or container.get("tools")),
                client_id=sessions.client_conversation_id(payload),
                after_compaction=bool(cfg.get("sessions", "after_compaction", False)),
                subagent=subagent,
            )
    except Exception:
        log.exception("session notes failed; continuing")
    try:
        # A sub-agent's instructions come from the agent that started it, not the person.
        if cfg.get("learning", "detect_corrections", True) and not subagent:
            _learn(payload, original, key, project, agent, store)
        changed |= _steer(payload, container, key, cfg, project, store, upstream, session_context)
    except Exception:
        log.exception("learning/steering failed; continuing")

    latency = (time.perf_counter() - started) * 1000
    if result is None and not changed:
        return body
    try:  # before recording, so savings are only counted for what is really sent
        out = _dumps(payload)
    except (ValueError, RecursionError):
        log.exception("could not write the compressed request; forwarding the original")
        return body
    if result is None or (meta is not None and meta.get("abandoned")):
        return out  # abandoned: the original was sent, so nothing was saved
    model = str(payload.get("model", ""))
    from siftctx import pricing

    usd = pricing.dollars_saved(model, result.fresh_saved, result.repeat_saved, cfg)
    row = store.record(
        agent,
        upstream,
        model,
        result,
        latency_ms=latency,
        project=project,
        usd_saved=usd,
        profile=profile,
        system_tokens=system,
        tools_tokens=tools,
    )
    if meta is not None:
        meta["row"] = row
    _debug_dump(payload, agent)
    if not changed:
        return body
    if result.items:
        log.info(
            "%s/%s %s: %d -> %d tokens (%d compressed, %.1f ms)",
            agent,
            upstream,
            model,
            result.tokens_before,
            result.tokens_after,
            len(result.items),
            latency,
        )
    return out


def _save_usage(store, row: int, tap, upstream: str) -> None:
    try:
        store.set_usage(row, usage.parse(tap.text(), upstream))
    except Exception:
        log.debug("couldn't read usage from the reply", exc_info=True)


def _overhead(payload: dict, container: dict, key: str = "") -> tuple[int, int]:
    """Tokens in the agent's system prompt and tool definitions for a request.

    Called before Siftctx adds anything. Agents send the same ones every turn,
    and token counts are cached per string. OpenAI Chat sends the system prompt
    as the first message(s), which are counted here too.
    """
    system = (
        payload.get("system")
        or payload.get("instructions")
        or container.get("systemInstruction")
        or container.get("system_instruction")
        or payload.get("systemInstruction")
    )
    if not system and key == "messages":
        system = [
            m
            for m in container.get("messages", [])[:2]
            if isinstance(m, dict) and m.get("role") in ("system", "developer")
        ] or None
    tools = payload.get("tools") or container.get("tools")
    return count_messages(system) if system else 0, count_messages(tools) if tools else 0


def _learn(payload: dict, conv: list, key: str, project: str, agent: str, store) -> None:
    """Record corrections from the latest turn the agent has replied to, once per turn."""
    if payload.get("previous_response_id"):
        # Only new items are sent, so an answered turn is never seen again: use it now.
        learn.record(sessions.last_typed(conv, key), project=project, agent=agent, store=store)
        return
    text, nth = sessions.settled_turn(conv, key)
    if text:
        chat = sessions.client_conversation_id(payload) or sessions.session_key(
            conv, key, agent, project
        )
        learn.record(
            text, project=project, agent=agent, store=store, turn=f"{agent}\0{chat}\0{nth}\0{text}"
        )


def _steer(
    payload: dict,
    container: dict,
    key: str,
    cfg,
    project: str,
    store,
    upstream: str = "",
    session_context: str = "",
) -> bool:
    """Append concise-mode, memory and earlier-session notes to the system prompt, if enabled."""
    extra = []
    if cfg.get("steering", "concise", False):
        extra.append(learn.CONCISE_INSTRUCTION)
    if cfg.get("steering", "inject_memories", False):
        notes = memory.as_prompt(project, store=store)
        if notes:
            extra.append(notes)
    if session_context:  # fixed when the session started, so the prompt cache keeps hitting
        extra.append(session_context)
    if not extra:
        return False
    anthropic_style = "system" in payload or upstream == "anthropic"
    # Never add a note twice: a client may send back a system prompt that already has it.
    present = _system_text(payload, container, key, anthropic_style)
    extra = [e for e in extra if e not in present]
    if not extra:
        return False
    text = "\n\n".join(extra)
    if key == "messages" and anthropic_style:
        system = payload.get("system")
        if isinstance(system, list):
            system.append({"type": "text", "text": text})
        else:
            payload["system"] = (system + "\n\n" if system else "") + text
    elif key == "messages":
        msgs = container[key]
        first = msgs[0] if msgs and isinstance(msgs[0], dict) else {}
        content = first.get("content")
        if first.get("role") in ("system", "developer") and isinstance(content, str):
            first["content"] = (content + "\n\n" if content else "") + text
        elif first.get("role") in ("system", "developer") and isinstance(content, list):
            content.append({"type": "text", "text": text})
        else:
            msgs.insert(0, {"role": "system", "content": text})
    elif key == "input":
        instructions = payload.get("instructions")
        payload["instructions"] = (instructions + "\n\n" if instructions else "") + text
    elif key == "contents":
        # The Gemini API also accepts the snake_case name; add to whichever the client used.
        name = "system_instruction" if "system_instruction" in container else "systemInstruction"
        si = container.get(name)
        if not isinstance(si, dict):
            si = container[name] = {}
        if not isinstance(si.get("parts"), list):
            si["parts"] = []
        si["parts"].append({"text": text})
    return True


def _system_text(payload: dict, container: dict, key: str, anthropic_style: bool) -> str:
    """The system prompt's text as the client sent it, in any wire format."""

    def text_of(value) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return "\n".join(text_of(v) for v in value)
        if isinstance(value, dict):
            return text_of(value.get("text")) + text_of(value.get("parts"))
        return ""

    if key == "messages" and anthropic_style:
        return text_of(payload.get("system"))
    if key == "messages":
        msgs = container[key]
        first = msgs[0] if msgs and isinstance(msgs[0], dict) else {}
        if first.get("role") in ("system", "developer"):
            return text_of(first.get("content"))
        return ""
    if key == "input":
        return text_of(payload.get("instructions"))
    return text_of(container.get("systemInstruction")) + text_of(
        container.get("system_instruction")
    )


def _debug_dump(payload: dict, agent: str) -> None:
    """Opt-in (SIFTCTX_DUMP_DIR): save the request as received, for debugging a client.

    Request bodies contain your conversation, so this is off unless you set it.
    """
    folder = os.environ.get("SIFTCTX_DUMP_DIR")
    if not folder:
        return
    os.makedirs(folder, exist_ok=True)
    name = f"{time.time():.3f}-{agent}.json"
    with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)


def serve(host: str = "127.0.0.1", port: int = 8787, settings: Settings | None = None) -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    from siftctx import update

    update.start_auto_updater(activity)
    uvicorn.run(build_app(settings), host=host, port=port, log_level="warning")


def serve_dashboard(host: str = "127.0.0.1", port: int = 8788) -> None:
    """Dashboard only (no proxy), for viewing history when no proxy is running."""
    import uvicorn

    uvicorn.run(
        Starlette(routes=dashboard_routes(default_store())),
        host=host,
        port=port,
        log_level="warning",
    )
