# Slimctx

**Spend fewer tokens on tool output.** Slimctx is a local proxy for Claude Code,
Codex and GitHub Copilot CLI. It compresses bulky tool output (logs, command
output, JSON) before it reaches the model. It keeps the lines that matter
(errors, warnings and anything matching what you asked) and stores the full
original locally, so the model can fetch it back when it needs it.

```sh
slimctx wrap claude      # or: codex, copilot
slimctx dashboard        # see what you saved
```

- **Runs on your machine.** Traffic goes from your agent to the local proxy and
  then to your provider, using your existing login. No telemetry.
- **Nothing is lost.** Every compressed result has a reference; the model can
  call the `slimctx_retrieve` tool to get the full text or search it.
- **Doesn't break prompt caching.** Compression is deterministic, and older tool
  results compress identically on every turn, so the provider's cache keeps
  hitting.
- **Leaves code alone.** File reads and edits (`Read`, `Edit`, `apply_patch`, …)
  are never compressed, because the model needs that exact text to make edits.

Licensed under Apache-2.0.

## Install

Requires Python 3.10+.

```sh
uv tool install "slimctx[all]"          # once published
uv tool install ".[all]"                # from a clone of this repo
```

`[all]` adds the MCP retrieval tool and exact token counting. Without it,
Slimctx still compresses; the model just can't fetch originals.

## Use it with your agent

| Agent | Command | How it's routed | Uses your |
|---|---|---|---|
| Claude Code | `slimctx wrap claude` | `ANTHROPIC_BASE_URL` | Claude login or API key |
| Codex | `slimctx wrap codex` | `-c model_provider=…` override | ChatGPT login or API key |
| Copilot CLI | `slimctx wrap copilot` | `COPILOT_API_URL` | GitHub Copilot seat |

Anything after the agent name is passed to the agent, e.g.
`slimctx wrap codex exec "fix the failing test"`. Your agent's own config files
are never modified; the settings apply to that launch only.

All wrapped sessions share one proxy (port 8787 by default; set it with
`--port`). It starts with the first session and stops when the last one exits.

### Agent notes

- **Codex** normally truncates long tool output to its first and last lines
  before sending it, which drops errors in the middle. The wrapper raises that
  limit (`tool_output_token_limit`, default 40,000; set
  `SLIMCTX_CODEX_TOOL_OUTPUT_LIMIT` to change it) so Slimctx gets the full output
  and keeps the important lines. Codex's shell tool also caps output itself
  (around 12,000 tokens), and anything Codex drops never reaches Slimctx.
- **Copilot CLI** Business, Enterprise or data-residency seats may use a
  different API host. Set `SLIMCTX_COPILOT_UPSTREAM` (or
  `GITHUB_COPILOT_API_URL`) to it.

## Dashboard

```sh
slimctx dashboard
```

Opens `http://127.0.0.1:8787/slimctx`. It shows tokens saved over time, by
agent, by content type and by tool, plus recent requests. Every chart has a
table view. It updates every 5 seconds and works without a proxy running.

## Use it as a library

```python
from slimctx import compress, compress_input

result = compress(messages)  # Anthropic or OpenAI Chat message lists
result = compress_input(input_items)  # OpenAI Responses API `input`
print(result.tokens_before, "->", result.tokens_after, result.compression_ratio)
send(result.messages)
```

## Other commands

| Command | What it does |
|---|---|
| `slimctx proxy` | Run the proxy yourself (`ANTHROPIC_BASE_URL=http://127.0.0.1:8787`, `OPENAI_BASE_URL=http://127.0.0.1:8787/v1`) |
| `slimctx stats` | Totals as JSON |
| `slimctx retrieve <ref> [--query text]` | Print a stored original |
| `slimctx compress file.json` | Compress a saved message list |
| `slimctx mcp` | Run the retrieval MCP server (stdio) |

## How it works

1. The proxy receives your agent's request. Only requests to `…/messages`,
   `…/chat/completions` and `…/responses` are looked at; everything else is
   passed through.
2. Each tool result over 400 tokens goes to a compressor for its content type:
   - **Logs and command output:** first and last lines, error and warning lines
     with context, and lines matching words from your latest message. Repeated
     lines are summarized as a pattern with a count.
   - **JSON:** the first and last items of long arrays, any items that mention
     errors, and the list of field names.
   - **Long text:** start and end.
3. If that saves at least 20%, the result is replaced. A header carries a
   reference the model can pass to `slimctx_retrieve`, and the original goes to
   `~/.slimctx/store.db`.
4. The request goes to your provider unchanged otherwise; the response streams
   straight back.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SLIMCTX_HOME` | `~/.slimctx` | Store, logs and temporary MCP configs |
| `SLIMCTX_ANTHROPIC_UPSTREAM` | `https://api.anthropic.com` | |
| `SLIMCTX_OPENAI_UPSTREAM` | `https://api.openai.com` | |
| `SLIMCTX_CHATGPT_UPSTREAM` | `https://chatgpt.com/backend-api/codex` | Codex signed in with ChatGPT |
| `SLIMCTX_COPILOT_UPSTREAM` | `https://api.githubcopilot.com` | |
| `SLIMCTX_CODEX_TOOL_OUTPUT_LIMIT` | `40000` | See Codex notes |
| `SLIMCTX_DUMP_DIR` | unset | Save incoming requests for debugging (contains your conversation) |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: [SECURITY.md](SECURITY.md).
