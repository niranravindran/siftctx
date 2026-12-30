# Siftctx

[![PyPI](https://img.shields.io/pypi/v/siftctx)](https://pypi.org/project/siftctx/)
[![Python](https://img.shields.io/pypi/pyversions/siftctx)](https://pypi.org/project/siftctx/)
[![License](https://img.shields.io/github/license/niranravindran/siftctx)](https://github.com/niranravindran/siftctx/blob/main/LICENSE)
[![CI](https://github.com/niranravindran/siftctx/actions/workflows/ci.yml/badge.svg)](https://github.com/niranravindran/siftctx/actions/workflows/ci.yml)
[![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.niranravindran%2Fsiftctx-blue)](https://registry.modelcontextprotocol.io/v0/servers?search=io.github.niranravindran/siftctx)

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-niranravindran-siftctx-2c10bf52/badge.svg)](https://www.tensorblock.co/mcp/servers/github-niranravindran-siftctx-2c10bf52)

**Spend fewer tokens on tool output.** Siftctx is a local proxy for coding
agents: Claude Code, Codex, GitHub Copilot CLI, Gemini CLI (API key or
Workspace login; [see note](#agent-notes)) and OpenCode. It compresses bulky tool output
(logs, command output, JSON, source files, long documents, screenshots) before
it reaches the model. It keeps the parts that matter (errors, warnings and
anything matching what you asked) and stores the full original locally, so the
model can fetch it back when it needs it.

**A 5,000-line build log goes from 145,062 tokens to 1,159 (99% smaller)**, with
the error lines kept. On the built-in samples, logs, JSON and grep output shrink
by 97–99% and source files by 72%; real pytest, Node test, npm and uv output
captured for the benchmark shrinks by 55–95% (`siftctx bench`).

In real use, `siftctx stats` on the maintainer's machine (5,753 requests over
about 6 days of Claude Code, measured December 2026) shows tool output 56.9%
smaller (77.6M → 33.4M tokens) and 5.1% fewer tokens sent overall
(874.2M → 830.0M; Siftctx's own tiktoken counts, not billed tokens). The
overall figure is small because tool output was only about 9% of all tokens
sent; the rest is the conversation, system prompt and tool definitions, which
Siftctx doesn't shrink.
[Aggressive mode](#aggressive-mode) goes further (see [Performance](#performance)).
Your numbers depend on your tools and sessions.

![siftctx bench: a 5,000-line build log shrinks from 145,062 to 1,159 tokens](https://raw.githubusercontent.com/niranravindran/siftctx/main/docs/images/demo.gif)

```sh
uv tool install "siftctx[all]"   # install (Python 3.11+)
siftctx setup            # once: finds your agents and connects them
claude                   # Claude Code and Codex then use Siftctx on their own
siftctx wrap copilot     # other agents: gemini, opencode
siftctx dashboard        # dollars and tokens saved, memory, settings
```

- **Runs on your machine.** Traffic goes from your agent to the local proxy and
  then to your provider, using your existing login. No telemetry. The only
  other request is a once-a-day version check to PyPI (see [Updating](#updating)).
- **Nothing is lost.** Every compressed result carries a reference. The model
  can call `siftctx_retrieve` to get the full text back, or search it.
- **Keeps prompt caching working.** Compression is deterministic, so older tool
  results compress the same way on every turn and the provider's cache keeps
  hitting. Results are also cached, so a long session adds very little time
  (see [Performance](#performance)).
- **Leaves your edits alone.** Output from file reads and edits (`Read`, `Edit`,
  `apply_patch`, …) is never compressed, because the model needs that exact
  text to change files.
- **Shared memory across agents.** A decision saved from Claude Code is there
  when you open Codex.

Licensed under Apache-2.0.

<!-- mcp-name: io.github.niranravindran/siftctx -->

## Install

Requires Python 3.11+.

```sh
uv tool install "siftctx[all]"          # from PyPI
uv tool install ".[all]"                # from a clone of this repo
siftctx setup
```

`[all]` adds the MCP tools (retrieve, search, memory) and exact token
counting. Image compression and the menu-bar / system-tray icon are part of
every install (`siftctx setup` turns the icon on; set `images = false` under
`[compression]` to keep images as they are). Other extras: `embeddings` (semantic search over
originals), `prose` (model-based text compression with LLMLingua-2, a large
download). `siftctx doctor` shows what's installed.

### Claude Code plugin

```text
/plugin install siftctx --marketplace niranravindran/siftctx
```

Adds Siftctx's MCP tools (`siftctx_retrieve`, `siftctx_search`, memories) and a
`siftctx` skill that checks whether the proxy is running, reports savings and
walks through setup. A plugin can't route Claude Code's requests through the
proxy, so run `siftctx setup` once as well (the skill offers to). If you already
registered the MCP server with `siftctx mcp install`, you'll see the tools
twice; remove one of them.

### First-time setup

`siftctx setup` walks you through it, one question at a time:

1. Finds the agents installed on this machine.
2. Registers Siftctx's tools with each one, so they can fetch originals and
   share memory even outside `siftctx wrap`.
3. Connects Claude Code and Codex permanently (`siftctx connect`; the default
   answer is yes), so plain `claude` / `codex` and their IDE extensions use
   Siftctx with no `siftctx wrap`. This also starts the proxy at login.
4. Shows today's tokens saved in the macOS menu bar or the Windows / Linux
   system tray, starting at login (the default answer is yes). Skipped over
   SSH, in CI, in containers, in WSL and on Linux without a display.
5. Asks whether agents should give shorter answers, and whether your saved
   memories should be given to them automatically.
6. Optionally adds shell aliases, so typing `claude` runs `siftctx wrap claude`
   (zsh, bash, fish, or PowerShell functions on Windows).

Undo all of it with `siftctx setup --undo`. Your memories and history are kept.
Run `siftctx` with no command any time to see status and the next steps.

### Updating

```sh
siftctx update          # upgrade the way you installed it (uv, pipx or pip)
siftctx update --check  # only check
```

It restarts the background proxy and tray so the new version is the one
running. Sessions started with `siftctx wrap` keep the old version until
they exit.

It also updates the editor extension in every editor that already has it; reload
the editor's window afterwards. (VS Code can't do this itself: it only updates
extensions from Microsoft's Marketplace, and this one is on Open VSX.)

On Windows, files in use can't be replaced. `siftctx update` stops the Siftctx
tool servers that open agents started, so restart those agents afterwards, and
it asks you to close `siftctx wrap` sessions first. Automatic updates wait until
no agent is using Siftctx's tools.

**Automatic updates are on by default** for the background service
(`siftctx service install`, which `siftctx setup` runs) when Siftctx was
installed with uv or pipx. Once a day it requests
`https://pypi.org/pypi/siftctx/json`; PyPI sees your IP address, as with any
download, and nothing else is sent. When a new version is out, it waits until
no agent request is in progress, installs it and restarts. This means a new
release from PyPI runs on your machine within about a day without you
reviewing it; turn it off if you'd rather update by hand. In the dashboard's
Settings, with `SIFTCTX_AUTO_UPDATE=0` or `SIFTCTX_OFFLINE=1`, or:

```toml
[updates]
auto = false
```

Proxies started by `siftctx wrap` or by hand, pip installs into your own
environments, installs from a local folder and Docker images are never updated
automatically (and make no PyPI request).

### Turning it off and on

```sh
siftctx disable            # agents go straight to their provider
siftctx enable             # back on, with the same agents connected
```

`disable` gives connected agents their own settings back and makes a running proxy
pass every request through unchanged, so open sessions keep working. While it's
off, `siftctx wrap` starts the agent without Siftctx. The dashboard has the same switch in its
top bar, and the VS Code extension in its Setup view and commands ("Siftctx: Turn off"). If an agent gets no answer at all, run `siftctx disable`
and restart that agent.

### Uninstalling

```sh
siftctx uninstall          # asks first; --purge also deletes ~/.siftctx
```

Or use Uninstall in the dashboard's Settings (macOS and Linux, uv and pipx installs).

This gives your agents their own settings back, stops the background proxy and
tray icon, removes the tools, editor extension and shortcuts setup added, and
then removes the package. (On Windows, and for pip installs, it prints the last
command for you to run.) Restart agents that were open: they still send requests
to the proxy, which has stopped. Accounts you made with `siftctx accounts` keep
their folders and logins.

Don't start with `uv tool uninstall siftctx`: connected agents would be left with
"connection refused" errors. Already did? Install it again and run
`siftctx uninstall`, or delete the
`ANTHROPIC_BASE_URL` line with `127.0.0.1:8787` from `~/.claude/settings.json`
(Codex: the Siftctx provider in `~/.codex/config.toml`).

### Windows

Siftctx runs on Windows: the proxy, `siftctx wrap`, the dashboard and the
MCP tools are the same code on every platform, and the tests run on Windows in
CI. Newer and less tried, so please report problems:

- `siftctx service install` and `siftctx tray --install` start the proxy and
  the system-tray icon at login, using a value under your user's Run key in
  the registry (no admin rights). They run without a console window and log to
  `~/.siftctx/proxy.log` and `tray.log`. Unlike macOS and Linux, a proxy that
  crashes isn't restarted until you sign in again or run `siftctx service
  install`.
- `siftctx setup` adds shortcut functions to your PowerShell profiles (both
  Windows PowerShell and PowerShell 7 if you have them). If PowerShell says
  running scripts is disabled, it isn't loading your profile at all; running
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` lets your own scripts
  run while downloaded ones still need a signature. That's your call.

## Use it with your agent

| Agent | Command | How it's routed | Uses your |
|---|---|---|---|
| Claude Code | `siftctx wrap claude` | `ANTHROPIC_BASE_URL` | Claude login or API key |
| Codex | `siftctx wrap codex` | `-c model_provider=…` override | ChatGPT login or API key |
| Copilot CLI | `siftctx wrap copilot` | `COPILOT_API_URL` | GitHub Copilot seat |
| Copilot CLI, own key | `siftctx wrap copilot --byok anthropic --model …` | `COPILOT_PROVIDER_*` | `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` |
| Gemini CLI | `siftctx wrap gemini` | `GOOGLE_GEMINI_BASE_URL`, `CODE_ASSIST_ENDPOINT` | Gemini API key or Workspace Code Assist login, not personal Google accounts (see [Agent notes](#agent-notes)) |
| OpenCode | `siftctx wrap opencode` | `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL` | its configured providers |

Anything after the agent name is passed to the agent, e.g.
`siftctx wrap codex exec "fix the failing test"`. The wrapper doesn't modify
your agent's config files; its settings apply to that launch only. Each
launch also gets Siftctx's MCP tools.

All wrapped sessions share one proxy (port 8787 by default; set it with
`--port`). It starts with the first session and stops when the last one exits.

### Several accounts (Claude Code, Codex, Gemini CLI, Copilot CLI)

Use another login when one reaches its usage limit, or keep work and personal
apart. Manage them in the dashboard's **Accounts** tab, or:

![The dashboard's Accounts tab: add an account, the command that starts each one, and switches for what it shares with your normal login](https://raw.githubusercontent.com/niranravindran/siftctx/main/docs/images/accounts.png)

```sh
siftctx accounts add claude work     # then run `siftctx claude work` once and log in
siftctx claude work                  # start Claude Code with that account
siftctx claude                       # your normal login
siftctx codex personal               # same for codex, gemini and copilot
siftctx accounts                     # list them
```

To switch, press **Switch to this account** on the one you want: a new
terminal window opens running it (log in there the first time), in the
project folder you pick at the top of the list. Then type `/exit` in the old
session.

Each account in the tab shows which email it's logged in as (Claude Code and
Gemini CLI) and, for Claude Code, how much of the 5-hour and weekly limits is
left and when they reset. The limits come from the
`anthropic-ratelimit-unified-*` headers on Claude's own replies, so they
update whenever that account makes a request through Siftctx; only those
numbers are kept (`~/.siftctx/limits.json`).

To switch in the same terminal, exit the agent and start it with the other
account; arguments pass through (`siftctx claude work --continue`). Different
accounts can also run at the same time in separate terminals. The long form is
`siftctx wrap claude --account work`.

Each account is the agent's own config folder, set with the agent's own
setting: `~/.claude-<name>` (`CLAUDE_CONFIG_DIR`), `~/.codex-<name>`
(`CODEX_HOME`), `~/.gemini-<name>` (`GEMINI_CLI_HOME`), `~/.copilot-<name>`
(`COPILOT_HOME`). The agent keeps that account's login there. Siftctx never
reads or stores logins. Codex accounts always use their own login, even if
`OPENAI_API_KEY` is set. Usage per account shows in the dashboard for Claude
Code and Codex.

An account starts fresh. To give it what your normal login has, share it
(dashboard switches, or `siftctx accounts share claude work <what>`):

| Share | Claude Code | Codex | Gemini CLI | Copilot CLI |
|---|---|---|---|---|
| `instructions` | `CLAUDE.md` | `AGENTS.md` | `GEMINI.md` | – |
| `settings` | `settings.json` | – | `settings.json` | `mcp-config.json` |
| `extras` | `commands`, `agents`, `skills` | `prompts` | `commands`, `extensions` | – |
| `history` | `projects` | `sessions` | – | – |

Sharing puts links in the account folder pointing at `~/.claude` (and so on),
so a change shows up in both. It never replaces the account's own copy; chats
from an account's first sessions are moved into the shared folder when you
share history (never overwriting). Claude deletes old chats based on the running
account's `cleanupPeriodDays`, so sharing Claude's history also shares its
settings; if the account has its own settings, both must have the same
`cleanupPeriodDays`, and settings can't be unshared while history is shared.
Claude can replace a shared settings file with its own copy when it saves
settings; the dashboard then shows it as the account's own. Shared settings include any `env` entries, such as an API
key, which would then apply to the account too. On Windows, folders are
shared with junctions; files need Developer Mode.

`siftctx accounts remove claude work` deletes the account's folder and login,
never the files it shared. Session notes (`siftctx sessions on`) help when you
switch: a new session sees what the last one did, whichever account or agent it
used.

Siftctx doesn't switch accounts for you when one reaches its limit: that would
mean storing your logins. OpenCode and Antigravity aren't supported here:
OpenCode can only separate accounts by moving its whole data folder, and
Antigravity keeps its login in the system keychain with no supported way to
have a second one.

### Terminal and IDE: `siftctx connect`

`siftctx wrap` covers one launch. To use Siftctx in **every** session,
including the IDE extensions, run:

```sh
siftctx connect            # Claude Code and Codex, whichever are installed
siftctx disconnect         # put everything back
```

This starts the proxy at login and points the agents' own settings at it.
The Claude Code extension for VS Code and JetBrains uses the same
`~/.claude/settings.json` as the CLI, and the Codex IDE extension uses the same
`~/.codex/config.toml`, so the IDE and terminal are both covered. Restart open
IDE windows afterwards. Siftctx records exactly what it changed and keeps a
backup, and it won't replace a gateway or model provider you've already set.
While connected, those agents need the proxy running; `siftctx doctor` checks.

| IDE agent | What Siftctx can do |
|---|---|
| Claude Code (VS Code, JetBrains) | Full compression with `siftctx connect`, plus tools |
| Codex (VS Code, Cursor, Windsurf extension) | Full compression with `siftctx connect`, plus tools |
| Cline, Roo Code, Continue, Kilo Code | Full compression: point the provider's base URL at the proxy (settings below), with the service running |
| GitHub Copilot in VS Code, Cursor's own models, Antigravity | Tools only (memory, search, retrieve): their model requests don't go through a configurable endpoint |

`siftctx mcp install --agent cursor` (or `vscode`, `windsurf`, `antigravity`)
adds the tools; `siftctx setup` does this for every agent it finds.

Base URLs for agents you configure yourself (your own API key stays in the
extension; Siftctx only forwards it):

| Agent | Provider setting | Base URL |
|---|---|---|
| Cline, Roo Code | Anthropic → Use custom base URL | `http://127.0.0.1:8787` |
| Kilo Code 7 | `anthropic` provider, `options.baseURL` | `http://127.0.0.1:8787/v1` |
| Cline, Roo Code, Kilo Code | OpenAI Compatible → Base URL | `http://127.0.0.1:8787/v1` |
| Continue (`config.yaml`) | `provider: anthropic`, `apiBase:` | `http://127.0.0.1:8787/v1/` |
| Continue (`config.yaml`) | `provider: openai`, `apiBase:` | `http://127.0.0.1:8787/v1/` |

The Anthropic SDK adds `/v1/messages` itself, so leave `/v1` off for Cline and
Roo; Kilo Code 7 and Continue add only `messages`, so keep it there. `/v1` routes go
to `api.anthropic.com` (requests with an `anthropic-version` header) or
`api.openai.com`. For another OpenAI-compatible provider, add it under
`[upstreams]` in the config (see [Configuration](#configuration)) and use
`http://127.0.0.1:8787/u/<name>` in place of its address, e.g.
`http://127.0.0.1:8787/u/openrouter/v1` for `openrouter = "https://openrouter.ai/api"`. Siftctx
compresses tool results sent as tool calls (`tool_result` blocks, `role: "tool"`
messages); tool output an agent pastes into a plain user message passes through
unchanged.

**Tested so far** (macOS, December 2026):

- Claude Code 2.1.352 and Codex 0.172 run end to end with `siftctx wrap`:
  tool output compressed, the original fetched back with `siftctx_retrieve`,
  replies streamed. Both also work with `siftctx connect`'s settings.
- The Claude Code VS Code extension (2.1.348): its bundled `claude` was run
  with `siftctx connect`'s settings and its requests reached the proxy. The
  extension's side panel itself hasn't been clicked through. The Codex IDE
  extension hasn't been tried.
- Copilot CLI 1.0.128 (with a Copilot Free seat) runs through `siftctx wrap
  copilot`: requests reach the proxy and succeed. Copilot saved long command
  output to a file instead of sending it, so nothing was compressed in that run.
- Gemini CLI 0.74 with a personal Google login reaches the proxy, but Google
  then refuses the login ("This client is no longer supported for Gemini Code
  Assist for individuals"), with or without Siftctx. The model request through
  Siftctx is covered by unit tests only. API-key and Workspace logins haven't
  been tried.
- The Siftctx VS Code extension 0.4.0 installs into VS Code 1.151 with
  `code --install-extension`. Its status bar, views and API calls were checked
  against a running proxy with a stand-in for the VS Code API; it hasn't been
  clicked through in an editor window yet.
- Gemini CLI 0.74.0 (API key), OpenCode 1.19.6 (Anthropic), and the command-line
  versions of Kilo Code 7.11.2 (Anthropic and OpenAI Compatible), Continue 1.5.47
  (Anthropic) and Cline 3.0.77 (OpenAI Compatible) were run against a stand-in
  provider, not a real model: each ran a command and its output reached the
  provider compressed, with the error line kept.
- Roo Code and the editor extensions of Cline, Continue and Kilo Code haven't been
  run. Their requests are covered by unit tests, and the proxy's `/v1/messages`,
  `/v1/chat/completions` and `/v1/responses` routes were checked against the
  real APIs.

Reports are welcome.

### Agent notes

- **Claude Code** normally keeps only the first 30,000 characters of command
  output and saves the rest to a file. The wrapper raises this to Claude Code's
  maximum (128,000; set `SIFTCTX_CLAUDE_BASH_OUTPUT_CHARS` to change it, or `0`
  to leave it alone), so Siftctx sees the whole output and keeps the lines
  that matter instead of a blind cut.
- **Codex** does the same kind of truncation. The wrapper raises its
  `tool_output_token_limit` to 40,000 (`SIFTCTX_CODEX_TOOL_OUTPUT_LIMIT`).
  Codex's shell tool also caps output at around 12,000 tokens on its own, and
  anything Codex drops never reaches Siftctx. Siftctx's tools are pre-approved
  in Codex because they only read stored output or save a local note.
  Newer Codex versions run tools from a script (one `exec` tool); Siftctx
  reads the script to tell which tools it called, so `siftctx_retrieve` and
  `apply_patch` results stay exact.
- **Copilot CLI** Business, Enterprise or data-residency seats may use a
  different API host. Set `SIFTCTX_COPILOT_UPSTREAM` to it. Copilot can save
  long command output to a temporary file and give the model only the path
  (it did so for 42 KB of output in testing); Siftctx doesn't see output saved
  that way.
- **Gemini CLI** still works with a Gemini API key or Vertex AI, but Google
  currently rejects it for personal "Login with Google" accounts (Gemini Code
  Assist for individuals) with "This client is no longer supported", with or
  without Siftctx (checked December 2026). A Gemini API key
  (`GEMINI_API_KEY`) goes through Siftctx. Workspace and paid Code Assist
  logins are also routed (`CODE_ASSIST_ENDPOINT`) but haven't been tested.
  `siftctx wrap gemini` doesn't route Vertex AI requests, so those reach Google
  uncompressed. Gemini CLI has no per-launch option
  for MCP servers: run `siftctx mcp install --agent gemini` once to add
  `siftctx_retrieve`.

## Dashboard

![Siftctx dashboard: money saved so far, today, tool-output savings, where tokens go and the prompt-cache share](https://raw.githubusercontent.com/niranravindran/siftctx/main/docs/images/dashboard.png)

```sh
siftctx dashboard
```

Opens `http://127.0.0.1:8787/siftctx`. Light and dark themes; press `?` for
the built-in guide (what each number means, commands, privacy), and every
figure has an ⓘ explaining it. New installs get a short checklist to get
started. It has six tabs:

- **Savings:** money saved so far, an estimate per month at your current rate,
  and today, and what is left of each Claude Code account's usage limits. Below that, for the range you pick: how much smaller tool output
  got, tokens saved and their share of everything sent, savings over time, by
  agent and account, by content type and by tool, recent requests and the time
  Siftctx adds. Every chart has a table view. It updates every 5 seconds.
- **Sessions:** notes on earlier coding sessions (when session notes are on).
- **Memory:** search, add and delete the notes your agents share.
- **Learned:** corrections you've given your agents ("don't use mocks here").
  Keep one as a memory with a click, or dismiss it.
- **Accounts:** add logins for Claude Code, Codex, Gemini CLI or Copilot CLI,
  copy the command that starts each one, choose what each shares with your
  normal login, and see usage per account (see
  [Several accounts](#several-accounts-claude-code-codex-gemini-cli-copilot-cli)).
- **Settings:** a **Connections** section with switches for using Siftctx in
  every Claude Code or Codex session, starting the proxy at login, the tray
  icon and Claude Code's status bar, each with the matching terminal command.
  Below it: shorter answers, memory injection, session notes, aggressive mode
  and automatic updates, with help text and the default for each. **Show
  advanced settings** adds the compression thresholds, image size, tools never
  to compress and search by meaning. Search finds any setting; each changed
  setting has a reset link. Changes apply right away, with no restart.

The dashboard only answers to connections from this machine on
`127.0.0.1`/`localhost`, and changes need a token that's embedded in the page,
so other websites and other machines can't read or change anything. (The Docker
image publishes the port on the host's `127.0.0.1` only and sets
`SIFTCTX_DASHBOARD_ANY_CLIENT=1`.)

## Dollars saved and the status bar

The dashboard, `siftctx stats`, the tray icon and the status bar estimate what
the removed tokens would have cost at API list prices. Output that's resent on
later turns is usually a prompt-cache hit, so those repeats are counted at the
cheaper cache-read price, not the full input price. On a subscription plan
(Claude Pro/Max, ChatGPT, Copilot) it's what the same usage would cost on the
API, not money you were billed.

The dashboard and menu bar lead with the total saved so far. They also show:

- **≈ per month:** your average daily saving over the last 7 days (or since
  you started, if sooner) times 30, shown once there's a day of history.
- **List-price value:** every saved token at the full input price, with no
  cache discount. Useful for comparing with tools that count this way, but
  it's an upper bound, not money taken off your bill.

`siftctx stats` prints all of these under `money`.

Claude model prices are built in. For other models, add them (USD per million
tokens, `[input, cache read]`); the dashboard lists models without a price:

```toml
[pricing]
"gpt-5" = [1.25, 0.125]   # applies to any model name containing "gpt-5"
```

On macOS the menu bar shows today's tokens saved (`siftctx setup` turns it on;
`siftctx tray --install` / `--uninstall` on its own);
clicking it opens a panel with an hourly chart, this session, all-time tokens
and the tools that saved most; right-click for the menu. On Windows the tray
icon itself shows today's figure (`6.7M`), its tooltip has the details,
clicking it opens the same panel in a small window (Edge or Chrome in app mode,
otherwise your browser) and right-clicking opens the menu. Windows 11 hides new
tray icons under the **^** arrow; to keep it visible, turn Siftctx on in
Settings → Personalization → Taskbar → Other system tray icons.

On Linux the icon also shows today's figure and clicking it opens the panel,
but with a pip or uv install it uses pystray's plain X11 backend, which has no
menu: quit it with `siftctx tray --uninstall`. Usage-limit alerts appear only if
`notify-send` is installed. It starts at login through
`~/.config/autostart/siftctx-tray.desktop`. Plain GNOME shows tray icons only
with the AppIndicator extension (Ubuntu has it on by default). `siftctx setup`
doesn't add the icon over SSH, in WSL, in containers or without a display.

When a Claude plan's 5-hour or weekly limit reaches 80% or 95%, or is hit, the
tray shows a desktop notification once, and the dashboard, the panel and the
VS Code status bar show a warning with a **Switch account** link. Turn the
notifications off in Settings → Notifications.

Chrome and Edge can install the dashboard as an app with its own window and
taskbar or Dock icon: use **Install app** at the top of the dashboard.

`siftctx wrap claude` shows savings in Claude Code's status bar
(`siftctx ↓ $0.38 saved this session | $4.10 today`), unless you already have
a status line of your own. Anything else can show the same line with
`siftctx statusline`, e.g. in tmux:
`set -g status-right '#(siftctx statusline --today)'`.

### VS Code, Cursor and Windsurf

Claude Code's chat panel in VS Code (and Cursor, Antigravity) can't show a
custom status line. The [Siftctx extension](editors/vscode) puts today's
tokens saved (`4.8M`) in the editor's status bar instead; hover it for today's
figure, an hourly chart, all-time totals and the tools that saved most. It also
adds a Siftctx side panel:

- **Savings:** the dashboard's numbers for today and all time.
- **Accounts:** each account with what is left of its usage limits (Claude Code),
  and a button that starts the agent with it in a new terminal.
- **Setup:** a checklist of what is in place and what isn't (proxy, connected
  agents, tools in each agent, tray icon, the extension in each editor, exact
  token counts, updates), each with a Connect, Start or Install action or a
  command to copy. Without Siftctx installed, it shows the install steps.
- **Help:** getting started, common problems and links.

Commands ("Siftctx: …" in the Command Palette) open the dashboard in an editor
tab, connect or disconnect agents, turn features on or off, search memories and
stored output, show recent sessions, run the health check and check for
updates. The extension talks only to Siftctx on `127.0.0.1`, asks before any
change, and types install commands into a terminal rather than running them.

`siftctx setup` offers to install it in every VS Code-style editor it finds
(`siftctx setup --undo` removes it; `siftctx doctor` lists it per editor). Or
use the dashboard: Settings → **Editor extension** → Install, or from a clone:
`cd editors/vscode && npx @vscode/vsce package && code --install-extension siftctx-*.vsix`.

## Memory and learning

Agents get two tools: `siftctx_memory_save` and `siftctx_memory_search`.
Memories are stored per project (the folder name) or for all projects, in
`~/.siftctx/store.db`, and every agent sees the same ones.

```sh
siftctx memory add "Migrations need a data-team review" --kind decision
siftctx memory search migrations
siftctx memory list
```

Turn on **Give agents your saved memories automatically** (dashboard Settings,
or `inject_memories = true`) to add them to every request.

Siftctx also notices when you correct an agent ("don't…", "always…", "stop…",
"use X instead") and keeps a list. Review it in the dashboard, or:

```sh
siftctx learn                      # list what's been noticed
siftctx learn --apply CLAUDE.md    # add them to an instructions file
siftctx learn --to-memory          # or save them as shared memories
```

Near-duplicates are listed once and settled together. A turn counts once the
agent has replied to it, so prompts agents send themselves in the background
aren't recorded; nor are sub-agents' instructions, or a chat with one message
and no follow-up. Sentences that don't look typed by you, such as those from a
message with more than three (usually a pasted document), are kept but hidden:
`siftctx learn --show-hidden` lists them. Text inside `<private>…</private>` is
never stored.

### Project advisor

```sh
siftctx advise                  # top five suggestions for this folder
siftctx advise --show ID        # one suggestion, with its draft
siftctx advise --apply ID       # write that draft
```

It looks at the project's files (languages, tests, existing instructions, skills,
agents and hooks) and suggests what is missing. With session notes on, it also uses
what your sessions did repeatedly: the same steps run in several sessions become a
draft skill, and errors that keep coming back are listed. Each suggestion shows its
reason and evidence. These are rules of thumb, not measurements.

No model is called and nothing leaves your machine. Only `--apply` writes, and it
never overwrites existing text. Read a draft before you use it: skills, agents and
hooks change what your agent does. The dashboard's Project tab shows the same list for
projects it finds from Claude Code, Codex and Gemini CLI, or a folder you browse to,
and agents can ask for it with the `siftctx_advise` tool.

### Shorter replies

Output tokens cost several times as much as input tokens (five times on
Anthropic's price list). Turn on **Ask agents for shorter answers** (dashboard
Settings, `siftctx setup`, or `concise = true` under `[steering]`) and Siftctx
appends one fixed instruction to the system prompt of every request (Anthropic `system`, OpenAI Chat
system/developer message, OpenAI Responses `instructions`, Gemini
`systemInstruction`):

> Keep prose replies concise: no preamble, no recap of what you just did, no
> restating the question. Code, commands and tool calls are unaffected; write
> them in full.

It's the same text on every request, so prompt caching keeps working, and it is
never added twice. User messages, tool results and `max_tokens` are left alone.
Off by default. How much it saves is untested: `siftctx bench` measures input
compression only.

### Session notes

Off by default. Turn it on with `siftctx sessions on` (or in the dashboard's
Settings tab). The proxy then keeps a note on each coding session: what you
asked, files read and edited, commands and the error lines they printed, and
the agent's last answer. It builds the note from the conversation it already
forwards, so there are no extra model calls. Notes are stored only in
`~/.siftctx/store.db`. Text inside `<private>…</private>` is never stored.

When a new session starts, the agent gets a short list of the latest sessions
in the same project (date, agent, first request, files edited), and can read
any of them in full with the `siftctx_sessions` tool. **That text goes to the
new session's model provider**, like anything else in the conversation, and
the list covers every agent in the project: a note from a Claude Code session
can be shown to a Codex session. Use `siftctx sessions on --no-inject` to keep
notes without sending them.

The list is decided when a session starts and stays the same for the rest of
it, so prompt caching keeps working. Sessions that were already running when
you turned this on, and helper calls such as title generation, get no list.

```sh
siftctx sessions on              # record, and show agents earlier sessions
siftctx sessions on --no-inject  # record only
siftctx sessions list            # this project (--all for every project)
siftctx sessions show <id>
siftctx sessions search "refund"
siftctx sessions search --file refunds.py --error timeout   # one line each, id first
siftctx sessions delete <id>     # or: clear
siftctx sessions off
```

The dashboard's Sessions tab lists, searches and deletes notes. Deleting a
note also removes it from the lists other sessions were given (their next
request changes once), and a session you delete while it's running isn't
recorded again. Each conversation is identified by the first thing you typed
in it, plus the conversation id the agent sends where there is one (Claude
Code and Codex include one). If an agent compacts or restarts a conversation,
it starts a new note.

**After compaction** (off by default): `siftctx sessions on --after-compaction`,
or `after_compaction = true` under `[sessions]`. When Claude Code or Codex
compacts a conversation, the shorter one gets one note of up to about 500 tokens
in its system prompt: your first request, instructions you gave, files edited,
and errors from commands that haven't run without errors since. It is built from
the session note, with no model call, and **is sent to that agent's model
provider**. It is written once and stays the same until the next compaction, so
prompt caching keeps working. Session notes must have been on before the
compaction. Gemini CLI, Copilot and other agents aren't covered.

## Use it as a library

```python
from siftctx import compress, compress_input, compress_contents

result = compress(messages)  # Anthropic or OpenAI Chat message lists
result = compress_input(input_items)  # OpenAI Responses API `input`
result = compress_contents(contents)  # Gemini `contents`
print(result.tokens_before, "->", result.tokens_after, result.compression_ratio)
```

Or have an existing SDK client compress automatically, in your own process
(no proxy needed; works with sync and async clients):

```python
from anthropic import Anthropic
from siftctx.integrations import wrap_anthropic

client = wrap_anthropic(Anthropic())  # also wrap_openai(OpenAI())
```

A TypeScript client is in [`sdk/typescript`](sdk/typescript). The proxy also
runs in Docker: `docker compose up` (it's published on `127.0.0.1:8787` only).

## Other commands

| Command | What it does |
|---|---|
| `siftctx connect` / `disconnect` | Use Siftctx in every Claude Code / Codex session, including IDE extensions |
| `siftctx claude\|codex\|gemini\|copilot [account]` | Start an agent through Siftctx, optionally with another login |
| `siftctx accounts [add\|share\|remove]` | Manage those logins |
| `siftctx update [--check]` | Update Siftctx the way you installed it |
| `siftctx doctor` | Check Python, optional extras, the proxy and installed agents |
| `siftctx perf` | Time Siftctx adds per request (median, p90, p99) |
| `siftctx bench` | Compression on built-in sample outputs (`--quality` checks that errors and asked-for facts survive) |
| `siftctx advise [folder]` | Suggest skills, agents, hooks and fixes for a project |
| `siftctx discover` | Which tool output still costs tokens, why, and the setting that would help (`--days N`, `--json`) |
| `siftctx rules test out.txt` | Try your keep/drop rules on a saved output (`--tool`, `--command`) |
| `siftctx stats` | Totals as JSON, including estimated dollars saved |
| `siftctx statusline` | One-line savings summary for status bars |
| `siftctx search <text>` | Search every stored original |
| `siftctx retrieve <ref> [--query text]` | Print a stored original |
| `siftctx mcp install\|uninstall\|status [--agent name]` | Register the MCP tools with agents permanently |
| `siftctx service install\|uninstall\|status` | Start the proxy at login |
| `siftctx tray` | Savings in the menu bar / system tray |
| `siftctx proxy` | Run the proxy yourself (`ANTHROPIC_BASE_URL=http://127.0.0.1:8787`, `OPENAI_BASE_URL=http://127.0.0.1:8787/v1`) |
| `siftctx compress file.json` | Compress a saved message list |
| `siftctx config` | Show the config file and its contents |

## How it works

1. The proxy receives your agent's request. Only model calls (`…/messages`,
   `…/chat/completions`, `…/responses`, Gemini `…:generateContent`) are looked
   at; everything else passes straight through.
2. Each tool result over 400 tokens goes to a compressor for its content type:
   - **Logs and command output:** first and last lines, error and warning
     lines with context, and lines matching words from your latest message.
     Runs of similar lines become one summary line.
   - **JSON:** the first and last items of long arrays, items that mention
     errors or your search words, and the field names.
   - **Source code** (over 2,500 tokens): every signature, class and docstring
     is kept, and function bodies are folded unless they mention what you
     asked about.
   - **Long text:** the most informative sentences, chosen with a ranking
     method, or LLMLingua-2 if installed and enabled.
   - **Images:** screenshots larger than the model will use are scaled down.
3. If that saves at least 20%, the result is replaced. A header carries a
   reference the model can pass to `siftctx_retrieve` (optionally with a
   search query, which returns the best-matching passages), and the original
   goes to `~/.siftctx/store.db`.
4. The request goes on to your provider; the response streams straight back.

Two more things happen to every request:

- **Repeated file reads:** if the agent reads a file again and gets exactly the
  same text as an earlier read that is still in the conversation in full, with
  no edit or write naming that file in between, the later copy becomes a
  one-line pointer to the earlier one (with a `siftctx_retrieve` reference).
  The earlier copy is never changed. Turn off with `dedupe_reads = false`.
- **Duplicate tool definitions:** a tool definition that appears twice,
  byte for byte, in the same request is sent once. Turn off with
  `dedupe_tools = false`. With `share_tool_descriptions = true` (off by
  default), a long description shared by several tools is kept on the first
  tool only.

### Aggressive mode

Off by default. Turn it on in the dashboard's Settings tab, or with
`aggressive = true` under `[compression]`. It:

- compresses smaller tool results (above about 130 tokens instead of 400) and
  source code above about 800 tokens;
- compresses tool results older than the latest 8 (`keep_fresh`) more tightly;
- compresses old file reads too. Recent reads and every edit or write stay
  exact, and the model can re-read the file or fetch the original with
  `siftctx_retrieve`.

A result is compressed harder once, when it stops being one of the latest 8,
and the same way on every turn after that, so prompt caching keeps working
apart from that one change. `siftctx bench --session` compares the two modes
on a simulated 30-turn session; there aggressive mode sends 15% fewer tokens
than standard.

### Performance

Agents resend the whole conversation on every turn. Siftctx remembers what it
has already compressed (text and images), so only new tool output costs time.
In one local measurement on a real 383,000-token Claude Code conversation
(3.6 MB, with screenshots, replayed through `process_request` on an M-series
Mac), each turn took about 80 ms, down from about 250 ms before images were
cached. Your numbers depend on your conversations and machine.
`siftctx perf` and the dashboard's **Time added** tile show the real numbers
for your sessions. The test suite fails if a 60-turn session takes more than
a few seconds to compress, so a change that redoes work every turn is caught,
and if the p90 time added per request on a replayed 30-turn simulated session
reaches 50 ms (about 5 ms on an M1 Pro).

The dashboard's **Where your tokens go** card shows what an average request
carried (system prompt, tool definitions, conversation, what Siftctx removed)
and how much of the input the provider served from its prompt cache, read from
the usage figures in its replies. For a worked example from 576 real requests,
see [What fills a Claude Code request? I measured 576 of them](https://dev.to/niran_ravindran_92a5c2248/what-fills-a-claude-code-request-i-measured-576-of-them-5a58).

`siftctx bench` runs the compressors on sample tool outputs and checks that the
key lines (failing test names, error messages, the one broken pod or stopped
server) survive. *Synthetic* samples are generated in the tool's format and are
repetitive by design. *Real* samples were captured by running the tool locally
(paths and names scrubbed); they live in `siftctx/bench_samples/`. Expect lower
savings on your own output. The table uses exact token counts from tiktoken,
which comes with `siftctx[all]` (`uv sync --extra all` in a clone). Without it,
`siftctx bench` estimates tokens as characters / 4, says so under its table,
and its numbers won't match these. Saved = share of that one tool result:

| Sample | Source | Saved | Key lines kept |
|---|---|---|---|
| Build log, 5,000 lines | synthetic | 99.2% | yes |
| JSON API response, 800 rows | synthetic | 99.1% | yes |
| grep results, 1,500 matches | synthetic | 97.2% | yes |
| Source file, 120 functions | synthetic | 72.0% | yes |
| Long document, 40 paragraphs | synthetic | 91.8% | yes |
| `pytest -v`, 2 failures | real | 55.8% | yes |
| `node --test`, 2 failures | real | 75.1% | yes |
| `go test -v`, 1 failure | synthetic | 90.0% | yes |
| `cargo test`, 1 failure | synthetic | 84.9% | yes |
| `npm install --verbose`, failed | real | 81.2% | yes |
| `uv pip install -v`, no solution | real | 95.8% | yes |
| `docker build`, failed step | synthetic | 94.7% | yes |
| `kubectl get pods -A`, 420 pods | synthetic | 97.2% | yes |
| `aws ec2 describe-instances`, 150 | synthetic | 92.1% | yes |
| `terraform plan`, 60 resources | synthetic | 92.3% | yes |
| `git diff`, 24 files | synthetic | 74.7% | yes (every file listed) |
| `ruff check`, 320 findings | synthetic | 86.6% | yes |
| `docker ps`, 45 containers | synthetic | 76.9% | yes |

In a diff, changed lines are shown first; past about 120 changed lines the rest
are left out, and a marker gives the number of added and removed lines.

## Works well with

Siftctx shrinks tool output. Other free tools cut different tokens and can run
alongside it:

- **Code lookup** — [Serena](https://github.com/oraios/serena) or a code index
  lets the agent read one function instead of whole files.
- **Library docs** — [Context7](https://github.com/upstash/context7) fetches
  current docs, which saves turns spent on outdated APIs.
- **Office files** — [MarkItDown](https://github.com/microsoft/markitdown)
  turns PDF, Word and Excel into Markdown before the agent reads them.
- **Usage reports** — [ccusage](https://github.com/ryoppippi/ccusage) reads
  Claude Code's own logs, a second opinion on what you spent.

Don't run two compressing proxies in a row: each would rewrite the other's
output and the prompt cache would hit less often.

## Configuration

Settings live in `~/.siftctx/config.toml`. The dashboard's Settings tab edits
it, or you can edit it by hand. Changes are picked up without a restart.

```toml
[compression]
min_tokens = 400          # leave smaller tool results alone
code_min_tokens = 2500    # fold source code only above this size
min_saving = 0.2          # only replace a result if it shrinks by 20%+
protect_recent = 0        # leave the N latest tool results untouched
budget_tokens = 0         # compress harder above this request size (0 = off)
aggressive = false        # see "Aggressive mode" below
keep_fresh = 8            # aggressive mode: the latest N tool results aren't "old"
protected_tools = []      # extra tools whose output is never compressed
dedupe_reads = true       # an unchanged re-read of a file points to the earlier copy
dedupe_tools = true       # send byte-identical tool definitions once
share_tool_descriptions = false  # long shared tool descriptions: keep the first only
images = true
prose_model = ""          # "llmlingua" to use LLMLingua-2 for long text

[retrieval]
embeddings = false        # semantic search over originals (needs [embeddings])

[steering]
concise = false           # ask agents for shorter answers
inject_memories = false   # give agents your saved memories

[learning]
detect_corrections = true

[upstreams]
# Route http://127.0.0.1:8787/u/local/... to another endpoint:
local = "http://127.0.0.1:11434"
```

### Keep and drop rules

Say which lines of a command's output you always or never want:

```toml
[[rules]]                 # repeat for more rules
tool = "Bash"             # optional; * and ? allowed
command = "terraform *"   # optional; also matches inside `cd infra && terraform plan`
keep = ["^Plan:"]         # regular expressions, matched per line
drop = ["Refreshing state"]
```

Keep wins over drop. Error lines and lines matching your request are never
dropped, protected tools (file reads and edits) are never affected, and the full
output can still be fetched. Rules apply when Siftctx compresses an output, so
not to small ones (`min_tokens`). In JSON they apply to long text inside it.

A rule can't hang a request: patterns are checked in time proportional to the
text, whatever the pattern. Backreferences and lookaround aren't supported, and
patterns that are too complex are refused. `siftctx doctor` and
`siftctx rules test` list the rules that were ignored and why.

Environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `SIFTCTX_HOME` | `~/.siftctx` | Data folder: store, config, logs |
| `SIFTCTX_ANTHROPIC_UPSTREAM` | `https://api.anthropic.com` | |
| `SIFTCTX_OPENAI_UPSTREAM` | `https://api.openai.com` | |
| `SIFTCTX_CHATGPT_UPSTREAM` | `https://chatgpt.com/backend-api/codex` | Codex signed in with ChatGPT |
| `SIFTCTX_COPILOT_UPSTREAM` | `https://api.githubcopilot.com` | |
| `SIFTCTX_GEMINI_UPSTREAM` | `https://generativelanguage.googleapis.com` | Gemini API key |
| `SIFTCTX_CODE_ASSIST_UPSTREAM` | `https://cloudcode-pa.googleapis.com` | Gemini signed in with Google |
| `SIFTCTX_CLAUDE_BASH_OUTPUT_CHARS` | `128000` | See Claude Code notes |
| `SIFTCTX_CODEX_TOOL_OUTPUT_LIMIT` | `40000` | See Codex notes |
| `SIFTCTX_PROJECT` | current folder name | Project name for memories and the dashboard |
| `SIFTCTX_DUMP_DIR` | unset | Save incoming requests for debugging (contains your conversation) |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: [SECURITY.md](SECURITY.md).
