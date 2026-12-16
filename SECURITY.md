# Security policy

Siftctx sits between your coding agent and your model provider, so it sees your
prompts, tool output and auth headers. Security reports are taken seriously.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private
[security advisory](../../security/advisories/new) form on this repository, or
email **siftctx@gmail.com**.
We aim to reply within 3 working days.

## What Siftctx does with your data

- The proxy listens on `127.0.0.1` only, by default.
- Auth headers (API keys, OAuth and Copilot tokens) are forwarded to the
  provider and never written to disk or logs.
- Original tool output is stored locally in `~/.siftctx/store.db` so the model
  can retrieve it. Delete that file to clear it.
- Memories and noticed corrections are stored in the same local file. They're
  added to requests only if you turn on memory injection.
- The dashboard and its API answer only on `127.0.0.1`/`localhost` (this blocks
  DNS rebinding), and changes need a per-install token stored in
  `~/.siftctx/dashboard-token`, so other websites can't change your settings or
  memories.
- `siftctx mcp install` and `siftctx setup` change agent config files. JSON
  files are backed up first (`*.siftctx-backup`), files with comments are left
  alone, and `siftctx setup --undo` reverses the changes.
- `siftctx connect` edits `~/.claude/settings.json` and `~/.codex/config.toml`.
  It records each change in `~/.siftctx/connected.json`, keeps a backup, and
  `siftctx disconnect` restores the previous values.
- Request bodies are only written to disk if you set `SIFTCTX_DUMP_DIR`.
- Siftctx sends no telemetry. The background service checks
  `https://pypi.org/pypi/siftctx/json` once a day (PyPI sees your IP address)
  and, for uv and pipx installs, installs and runs a new release automatically
  within about a day. Turn this off with `[updates] auto = false` in
  `~/.siftctx/config.toml`, `SIFTCTX_AUTO_UPDATE=0` or `SIFTCTX_OFFLINE=1`.

## Supported versions

Only the latest release gets security fixes while the project is in alpha.
