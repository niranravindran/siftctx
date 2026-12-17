---
name: siftctx
description: Set up, check or explain Siftctx, the local proxy that compresses tool output before it reaches the model. Use when the user asks to install or set up Siftctx, asks how many tokens or how much money Siftctx saved, whether it is running, why output shows "[siftctx ref=...]", or how to switch accounts or see usage limits.
---

# Siftctx

Siftctx is a local proxy (127.0.0.1:8787). It compresses large tool results
(logs, JSON, search results, long files) before they are sent to the model,
stores the originals on this machine, and serves them back through the
`siftctx_retrieve` and `siftctx_search` tools. Nothing leaves the machine
except the requests the agent was already sending to its provider.

## Is it running?

Run `curl -s http://127.0.0.1:8787/siftctx/health`. "ok" means the proxy is up.
For savings, run `siftctx stats` (or `uvx siftctx stats` if `siftctx` isn't on
PATH). Report tokens saved and say which figure it is: share of all tokens
sent, or share of compressed tool output. Dollar figures are estimates at API
prices, not money billed.

## Set it up (needs the user's go-ahead: it changes their shell and Claude Code settings)

1. Install: `uv tool install "siftctx[mcp,tokens,images]"` (or `pipx install "siftctx[mcp,tokens,images]"`).
2. Run `siftctx setup`. It starts the proxy at login and points Claude Code at it.
3. Open the dashboard: `siftctx dashboard` (http://127.0.0.1:8787/siftctx). Everything
   else (accounts, limits, editor status bar, health check, settings) is there.
4. New Claude Code sessions go through Siftctx; restart open ones.

Undo with `siftctx disconnect` and `siftctx service uninstall`.

## "[siftctx ref=...]" in tool output

That result was compressed. If the omitted part matters, call `siftctx_retrieve`
with that ref (add a `query` to get only matching lines). Errors and lines
matching the user's request are always kept in the compressed version.

## Usage limits and accounts

The dashboard's Accounts tab shows each Claude login's 5-hour and weekly limit
use, and has a Switch account button that opens a terminal on another account.
