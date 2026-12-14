# Security policy

Slimctx sits between your coding agent and your model provider, so it sees your
prompts, tool output and auth headers. Security reports are taken seriously.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private
[security advisory](../../security/advisories/new) form on this repository.
We aim to reply within 3 working days.

## What Slimctx does with your data

- The proxy listens on `127.0.0.1` only, by default.
- Auth headers (API keys, OAuth and Copilot tokens) are forwarded to the
  provider and never written to disk or logs.
- Original tool output is stored locally in `~/.slimctx/store.db` so the model
  can retrieve it. Delete that file to clear it.
- Request bodies are only written to disk if you set `SLIMCTX_DUMP_DIR`.
- Slimctx sends no telemetry.

## Supported versions

Only the latest release gets security fixes while the project is in alpha.
