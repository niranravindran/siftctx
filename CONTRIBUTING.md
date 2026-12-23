# Contributing to Siftctx

Thanks for helping. Bug reports, fixes, new compressors and support for more
agents are all welcome.

## Set up

```sh
git clone <your fork>
cd siftctx
uv sync --extra dev
uv run pytest
```

Python 3.11 or newer. No API key is needed for the test suite: the proxy tests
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
  recoverable through `siftctx_retrieve`, or clearly marked as omitted.
- **Don't log or store credentials.** The proxy forwards auth headers and must
  never write them anywhere.
- **Show real behavior.** For changes to the proxy or a wrapper, include in the
  PR what you ran against a real agent and what you saw (redact anything
  private). Say what you couldn't test.

## Where things live

| Path | What it is |
|---|---|
| `siftctx/pipeline.py` | Walks Anthropic, OpenAI Chat/Responses and Gemini requests; result cache |
| `siftctx/compressors.py` | Content-type detection; log/line and JSON compressors |
| `siftctx/formats.py` | Diffs, lint findings, `kubectl get` / `docker ps` listings |
| `siftctx/rules.py`, `linematch.py` | Keep/drop rules from config.toml, and the regex matcher that can't hang |
| `siftctx/discover.py` | `siftctx discover` report and advice (query in `store.py`) |
| `siftctx/code.py` | Source code folding |
| `siftctx/prose.py` | Long-text compression (ranked sentences, optional LLMLingua-2) |
| `siftctx/images.py` | Image downscaling |
| `siftctx/search.py` | Passage search inside stored originals (BM25, optional embeddings) |
| `siftctx/proxy.py` | Local proxy, routing, steering, dashboard routes |
| `siftctx/dashboard_api.py` | Dashboard API for memories, corrections and settings |
| `siftctx/dashboard.html` | The dashboard (plain HTML/JS, no build step) |
| `siftctx/wrap.py` | `siftctx wrap <agent>` |
| `siftctx/setup.py` | `siftctx setup` wizard |
| `siftctx/connect.py` | `siftctx connect` / `disconnect` (always-on routing for CLI and IDE) |
| `siftctx/pricing.py` | Dollar estimates |
| `siftctx/mcp_server.py`, `mcp_install.py` | MCP tools, and registering them with agents |
| `siftctx/memory.py`, `learn.py` | Shared memory; correction detection |
| `siftctx/sessions.py` | Session notes recorded by the proxy |
| `siftctx/store.py` | SQLite store: originals, history, memories, corrections |
| `siftctx/config.py` | `config.toml` loading and saving |
| `siftctx/doctor.py`, `bench.py` (captured samples in `bench_samples/`), `service.py`, `tray.py` | Supporting commands |
| `siftctx/integrations.py` | Anthropic/OpenAI Python SDK wrappers |
| `siftctx/accounts.py` | Agent accounts (separate logins) and what they share |
| `siftctx/connections.py` | The dashboard's Connections switches |
| `siftctx/update.py` | `siftctx update` and automatic updates |
| `siftctx/savings.py` | Dollars saved for the dashboard, tray and stats |
| `siftctx/oscompat.py` | Windows and POSIX differences (login items, background processes) |
| `sdk/typescript/` | TypeScript client |
| `editors/vscode/` | VS Code status-bar extension (plain JS, `npm test`) |

## Debugging a client

`SIFTCTX_DUMP_DIR=/some/folder siftctx wrap <agent>` saves each request the
proxy receives as JSON. These files contain your conversation; don't attach
them to issues without removing anything private.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`,
`fix:`, `docs:`, `test:`, `refactor:`, `chore:`.

## License

By contributing, you agree your contributions are licensed under the
Apache License 2.0 (see `LICENSE`).
