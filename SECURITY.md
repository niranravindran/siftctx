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
- Memories and noticed corrections are stored in the same local file. They're
  added to requests only if you turn on memory injection.
- The dashboard and its API answer only on `127.0.0.1`/`localhost` (this blocks
  DNS rebinding), and changes need a per-install token stored in
  `~/.slimctx/dashboard-token`, so other websites can't change your settings or
  memories.
- `slimctx mcp install` and `slimctx setup` change agent config files. JSON
  files are backed up first (`*.slimctx-backup`), files with comments are left
  alone, and `slimctx setup --undo` reverses the changes.
- `slimctx connect` edits `~/.claude/settings.json` and `~/.codex/config.toml`.
  It records each change in `~/.slimctx/connected.json`, keeps a backup, and
  `slimctx disconnect` restores the previous values.
- Request bodies are only written to disk if you set `SLIMCTX_DUMP_DIR`.
- Slimctx sends no telemetry.

## Supported versions

Only the latest release gets security fixes while the project is in alpha.
