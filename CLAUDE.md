# Siftctx

Local proxy that compresses coding agents' tool output before it reaches the
model, stores the originals, and serves them back through MCP tools. Python
3.11+, managed with `uv`. Apache-2.0, open source: never add paid services,
telemetry, or anything that sends user data off the machine.

## Commands

```sh
uv sync --extra all --extra dev     # set up (`all` gives exact token counts for bench)
uv run ruff check . && uv run ruff format --check .
uv run pytest -q                    # no API key needed; proxy tests use a fake upstream
uv run siftctx bench                # per-output compression on synthetic samples
uv run siftctx bench --session      # 30-turn session, standard vs aggressive
```

CI runs ruff, pytest on 3.11–3.13 (Linux and Windows) and 3.13 (macOS), `uv build` (the wheel must
contain `siftctx/dashboard.html`), the TypeScript SDK tests and a Docker smoke test.

## Rules that must not break

- **Deterministic compression.** The same input always gives the same output,
  or the provider's prompt cache stops hitting (`test_deterministic_for_prompt_cache`).
  Anything that depends on position in the conversation must change a result
  at most once (see aggressive mode's `keep_fresh`).
- **Nothing lost silently.** Whatever a compressor drops is recoverable with
  `siftctx_retrieve` or clearly marked as omitted. Errors and lines matching
  the user's request are kept.
- **Edits stay exact.** Results of edit/write tools are never compressed; recent
  file reads are never compressed (`DEFAULT_PROTECTED_TOOLS`, `READ_TOOLS` in
  `siftctx/pipeline.py`). The one exception is `dedupe_reads` (on by default): a
  re-read may become a pointer only when its text is byte-identical to an
  earlier read of the same path that is still verbatim in the request, and no
  known edit in between (an edit/write call naming that file, an edit with an
  unknown target, or a Codex script that calls or could call an edit tool)
  could have touched it. Shell commands aren't tracked, so the guarantee is
  identical text, not an unchanged file history.
- **No credentials on disk or in logs.** The proxy forwards auth headers only.
- **Honest numbers.** Savings claims in the README, dashboard, posts and
  changelog must match `siftctx bench` or `siftctx stats`, and say which one
  (share of all tokens sent vs. share of compressed tool output).
- **Bug fixes come with a test that fails without the fix.**

## Layout

`siftctx/pipeline.py` walks Anthropic, OpenAI Chat/Responses and Gemini
requests; `sessions.py` records session notes; `compressors.py`, `code.py`, `prose.py`, `images.py` compress;
`proxy.py` routes and records; `store.py` is SQLite (originals, request and
item logs, memory); `dashboard.html` is plain HTML/JS with no build step;
`wrap.py`, `connect.py`, `setup.py` wire up agents; `mcp_server.py` serves the
tools. Full table in `CONTRIBUTING.md`.

## Conventions

- Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`).
- User-facing text is plain and short; no marketing claims.
- Releases: see `.claude/agents/release-manager.md`. Pushing a `v*` tag
  publishes to PyPI (trusted publishing) — only with the maintainer's go-ahead.
- Never put the maintainer's personal email in the repo.

## Agents

Project subagents live in `.claude/agents/`: `compression-engineer`,
`integrations-engineer`, `dashboard-engineer`, `qa`, `reviewer`,
`release-manager`, `docs-writer`. Use `qa` and `reviewer` after any change
before it is committed.
