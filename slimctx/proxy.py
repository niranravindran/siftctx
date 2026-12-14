"""Local proxy that compresses requests before forwarding them to the real provider.

Routing (first match wins):
  /copilot/<path>                       -> GitHub Copilot API   (slimctx wrap copilot)
  /v1/<path> + chatgpt-account-id header -> ChatGPT Codex backend (Codex signed in with ChatGPT)
  /v1/chat/*, /v1/responses, ...         -> OpenAI API
  everything else                        -> Anthropic API        (Claude Code)

Requests to .../messages, .../chat/completions and .../responses are compressed;
everything else passes through untouched. Auth headers are forwarded as-is and
are never stored or logged.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import logging
import os
import time
from importlib import resources

import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from slimctx.pipeline import Settings, compress, compress_input
from slimctx.store import default_store

log = logging.getLogger("slimctx.proxy")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).rstrip("/")


ANTHROPIC_UPSTREAM = _env("SLIMCTX_ANTHROPIC_UPSTREAM", "https://api.anthropic.com")
OPENAI_UPSTREAM = _env("SLIMCTX_OPENAI_UPSTREAM", "https://api.openai.com")
CHATGPT_UPSTREAM = _env("SLIMCTX_CHATGPT_UPSTREAM", "https://chatgpt.com/backend-api/codex")
COPILOT_UPSTREAM = _env(
    "SLIMCTX_COPILOT_UPSTREAM",
    os.environ.get("GITHUB_COPILOT_API_URL", "https://api.githubcopilot.com"),
)

OPENAI_PREFIXES = ("/v1/chat/", "/v1/completions", "/v1/responses", "/v1/models", "/v1/embeddings")
COMPRESS_SUFFIXES = ("/messages", "/chat/completions", "/responses")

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
}

RANGES = {  # range -> (seconds back, bucket size)
    "24h": (86400, 3600),
    "7d": (7 * 86400, 6 * 3600),
    "30d": (30 * 86400, 86400),
    "all": (None, 86400),
}


def route_for(path: str, headers) -> tuple[str, str]:
    """Return (upstream name, full upstream URL without query)."""
    if path == "/copilot" or path.startswith("/copilot/"):
        return "copilot", COPILOT_UPSTREAM + (path[len("/copilot") :] or "/")
    if path.startswith("/v1/") and "chatgpt-account-id" in headers:
        return "chatgpt", CHATGPT_UPSTREAM + path[len("/v1") :]
    if path.startswith(OPENAI_PREFIXES) and "anthropic-version" not in headers:
        return "openai", OPENAI_UPSTREAM + path
    return "anthropic", ANTHROPIC_UPSTREAM + path


def agent_for(upstream: str, headers) -> str:
    if upstream == "copilot":
        return "copilot"
    ua = headers.get("user-agent", "").lower()
    for name in ("claude", "codex", "copilot"):
        if name in ua:
            return name
    return "other"


def _forward_headers(headers, drop: set[str] = frozenset()) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP | drop}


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
) -> Starlette:
    settings = settings or Settings()
    store = store or default_store()
    client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=15.0), transport=transport)

    async def proxy(request: Request) -> Response:
        path = request.url.path
        upstream_name, url = route_for(path, request.headers)
        if request.url.query:
            url += "?" + request.url.query
        body = await request.body()
        drop: set[str] = set()

        if request.method == "POST" and body and path.endswith(COMPRESS_SUFFIXES):
            encoding = request.headers.get("content-encoding", "").lower()
            plain = _decode_body(body, encoding) if encoding else body
            if plain is not None:
                new = _maybe_compress(
                    plain,
                    settings,
                    store,
                    agent_for(upstream_name, request.headers),
                    upstream_name,
                )
                if new is not plain or encoding:
                    body = new
                    drop.add("content-encoding")  # we forward the decoded body

        upstream_req = client.build_request(
            request.method, url, headers=_forward_headers(request.headers, drop), content=body
        )
        upstream = await client.send(upstream_req, stream=True)
        headers = {k: v for k, v in upstream.headers.items() if k.lower() not in HOP_BY_HOP}
        # Pass bytes through exactly as received (including any gzip encoding).
        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            headers=headers,
            background=BackgroundTask(upstream.aclose),
        )

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await client.aclose()

    routes = dashboard_routes(store) + [
        Route("/{path:path}", proxy, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]),
    ]
    return Starlette(routes=routes, lifespan=lifespan)


def dashboard_routes(store) -> list[Route]:
    async def health(_: Request) -> Response:
        return JSONResponse({"ok": True, "service": "slimctx"})

    async def stats(_: Request) -> Response:
        return JSONResponse(store.stats())

    async def api(request: Request) -> Response:
        key = request.query_params.get("range", "24h")
        back, bucket = RANGES.get(key, RANGES["24h"])
        since = time.time() - back if back else 0.0
        return JSONResponse({"range": key, **store.dashboard(since, bucket)})

    async def page(_: Request) -> Response:
        html = resources.files("slimctx").joinpath("dashboard.html").read_text("utf-8")
        return HTMLResponse(html, headers={"cache-control": "no-store"})

    return [
        Route("/slimctx/health", health),
        Route("/slimctx/stats", stats),
        Route("/slimctx/api/dashboard", api),
        Route("/slimctx", page),
        Route("/slimctx/dashboard", page),
    ]


def _maybe_compress(body: bytes, settings: Settings, store, agent: str, upstream: str) -> bytes:
    try:
        payload = json.loads(body)
    except ValueError:
        return body
    if not isinstance(payload, dict):
        return body
    try:
        if isinstance(payload.get("messages"), list):
            key, result = "messages", compress(payload["messages"], settings=settings, store=store)
        elif isinstance(payload.get("input"), list):
            key, result = "input", compress_input(payload["input"], settings=settings, store=store)
        else:
            return body
    except Exception:  # never break a request because compression failed
        log.exception("compression failed; forwarding original request")
        return body
    model = str(payload.get("model", ""))
    store.record(agent, upstream, model, result)
    _debug_dump(payload, agent)
    if not result.items:
        return body
    payload[key] = result.messages
    log.info(
        "%s/%s %s: %d -> %d tokens (%d results compressed)",
        agent,
        upstream,
        model,
        result.tokens_before,
        result.tokens_after,
        len(result.items),
    )
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _debug_dump(payload: dict, agent: str) -> None:
    """Opt-in (SLIMCTX_DUMP_DIR): save the request as received, for debugging a client.

    Request bodies contain your conversation, so this is off unless you set it.
    """
    folder = os.environ.get("SLIMCTX_DUMP_DIR")
    if not folder:
        return
    os.makedirs(folder, exist_ok=True)
    name = f"{time.time():.3f}-{agent}.json"
    with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)


def serve(host: str = "127.0.0.1", port: int = 8787, settings: Settings | None = None) -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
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
