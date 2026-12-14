# Contributing to Slimctx

Thanks for helping. Bug reports, fixes, new compressors and support for more
agents are all welcome.

## Set up

```sh
git clone <your fork>
cd slimctx
uv sync --extra dev
uv run pytest
```

Python 3.10 or newer. No API key is needed for the test suite: the proxy tests
use a fake upstream.

## Before you open a pull request

```sh
uv run ruff check .
uv run ruff format .
uv run pytest
```

- **Bug fixes need a test that fails without the fix.**
- **Keep compression deterministic.** The same input must always produce the
  same output, or the provider's prompt cache stops working. There's a test for
  this (`test_deterministic_for_prompt_cache`); keep it green.
- **Never lose information silently.** Anything a compressor drops must be
  recoverable through `slimctx_retrieve`, or clearly marked as omitted.
- **Don't log or store credentials.** The proxy forwards auth headers and must
  never write them anywhere.
- **Show real behavior.** For changes to the proxy or a wrapper, include in the
  PR what you ran against a real agent and what you saw (redact anything
  private). Say what you couldn't test.

## Where things live

| Path | What it is |
|---|---|
| `slimctx/pipeline.py` | Walks Anthropic, OpenAI Chat/Responses and Gemini requests; result cache |
| `slimctx/compressors.py` | Content-type detection; log/line and JSON compressors |
| `slimctx/code.py` | Source code folding |
| `slimctx/prose.py` | Long-text compression (ranked sentences, optional LLMLingua-2) |
| `slimctx/images.py` | Image downscaling |
| `slimctx/search.py` | Passage search inside stored originals (BM25, optional embeddings) |
| `slimctx/proxy.py` | Local proxy, routing, steering, dashboard routes |
| `slimctx/dashboard_api.py` | Dashboard API for memories, corrections and settings |
| `slimctx/dashboard.html` | The dashboard (plain HTML/JS, no build step) |
| `slimctx/wrap.py` | `slimctx wrap <agent>` |
| `slimctx/setup.py` | `slimctx setup` wizard |
| `slimctx/connect.py` | `slimctx connect` / `disconnect` (always-on routing for CLI and IDE) |
| `slimctx/pricing.py` | Dollar estimates |
| `slimctx/mcp_server.py`, `mcp_install.py` | MCP tools, and registering them with agents |
| `slimctx/memory.py`, `learn.py` | Shared memory; correction detection |
| `slimctx/store.py` | SQLite store: originals, history, memories, corrections |
| `slimctx/config.py` | `config.toml` loading and saving |
| `slimctx/doctor.py`, `bench.py`, `service.py`, `tray.py` | Supporting commands |
| `slimctx/integrations.py` | Anthropic/OpenAI Python SDK wrappers |
| `sdk/typescript/` | TypeScript client |

## Debugging a client

`SLIMCTX_DUMP_DIR=/some/folder slimctx wrap <agent>` saves each request the
proxy receives as JSON. These files contain your conversation; don't attach
them to issues without removing anything private.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`,
`fix:`, `docs:`, `test:`, `refactor:`, `chore:`.

## License

By contributing, you agree your contributions are licensed under the
Apache License 2.0 (see `LICENSE`).
