# Changelog

## 0.2.0 (unreleased)

Easier to use:

- `slimctx setup`: guided first-time setup that finds your agents, registers
  Slimctx's tools, and can add a login service and shell aliases. `--undo`
  removes it all.
- Running `slimctx` with no command shows status and next steps.
- Dashboard tabs for Memory, Learned corrections and Settings. Settings apply
  without a restart, including hand edits to `config.toml`.
- `slimctx doctor`, `slimctx perf`, `slimctx bench`.
- Estimated dollars saved on the dashboard, in `stats` and the tray, using
  API list prices (repeats priced as cache reads). Claude prices built in;
  others via `[pricing]` in `config.toml`.
- Savings in Claude Code's status bar when wrapped, and `slimctx statusline`
  for tmux and shell prompts.

More agents:

- `slimctx connect` / `disconnect`: route every Claude Code and Codex session
  through Slimctx, including their VS Code and JetBrains extensions, by editing
  their settings reversibly and running the proxy as a login service.

- `slimctx wrap gemini` (Gemini API and Google login) and `slimctx wrap opencode`.
- `slimctx wrap copilot --byok anthropic|openai` to use your own API key.
- `slimctx mcp install` registers the tools with Claude Code, Codex, Gemini CLI,
  Copilot CLI, OpenCode, Cursor, VS Code, Windsurf and Antigravity.

Better compression:

- Source code folding (signatures and docstrings kept, unrelated bodies folded).
- Ranked sentence selection for long text; optional LLMLingua-2.
- Screenshot downscaling for Anthropic, OpenAI and Gemini image formats.
- `slimctx_retrieve` with a query returns the best-matching passages;
  `slimctx_search` searches every stored original.
- `protect_recent`, `budget_tokens` and `protected_tools` settings.

Memory and learning:

- Shared memory across agents (`slimctx_memory_save` / `_search`,
  `slimctx memory`), optionally added to every request.
- Corrections you give agents are noticed and can be applied to an
  instructions file or saved as memories (`slimctx learn`).
- Optional "shorter answers" instruction.

Faster:

- Compression results are cached, so a long conversation costs about 20 ms per
  turn after the first pass instead of re-compressing everything.
- Faster line matching and token counting.

Agent fixes:

- Claude Code: the wrapper raises `bashOutputMaxChars` so Slimctx sees whole
  command output instead of Claude Code's 30,000-character cut.
- Codex: Slimctx's tools are pre-approved (non-interactive `codex exec` couldn't
  use them), and the MCP server gets the data folder it needs.

Also: Gemini request support in the proxy and library (`compress_contents`),
custom upstreams in `config.toml`, Python SDK integrations
(`slimctx.integrations`), a TypeScript client (`sdk/typescript`), a Dockerfile,
a background service (`slimctx service`) and a tray icon (`slimctx tray`).

## 0.1.0 (unreleased)

First public version.

- `compress()` and `compress_input()` library functions for Anthropic Messages,
  OpenAI Chat and OpenAI Responses requests.
- Compressors for logs and command output, JSON and long text; originals stored
  locally and retrievable with the `slimctx_retrieve` MCP tool.
- Local proxy for Anthropic, OpenAI, ChatGPT (Codex) and GitHub Copilot traffic.
- `slimctx wrap claude`, `slimctx wrap codex`, `slimctx wrap copilot`.
- Savings dashboard (`slimctx dashboard`).
