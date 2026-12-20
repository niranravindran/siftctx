# Connect your agents

Connecting points an agent's own settings at Siftctx, so every session goes
through it, including the agent's VS Code and JetBrains extensions.

- **Claude Code:** edits `~/.claude/settings.json` (a backup is kept).
- **Codex:** adds a provider to `~/.codex/config.toml` (a backup is kept).

Disconnect from the Setup view, the Command Palette
(**Siftctx: Disconnect an agent**) or with `siftctx disconnect`.

Start a new agent session afterwards. The Setup view in the Siftctx side panel
shows what is connected and what is left to do.
