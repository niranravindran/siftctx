# Siftctx for VS Code

[Siftctx](https://github.com/niranravindran/siftctx) is a local proxy that
compresses coding agents' tool output (logs, test runs, JSON, long files)
before it reaches the model. This extension shows what it saves, what is left
to set up, and help. Siftctx itself is a separate program; the extension tells
you how to install it if it isn't there.

## Install Siftctx first

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install "siftctx[all]"
siftctx setup        # connects your agents; if you accept, keeps the proxy running
```

`siftctx setup` offers to install this extension in VS Code, Cursor, Windsurf
and other editors built on VS Code that it finds.

## What it adds

**Status bar.** Today's tokens saved, e.g. a pulse icon and `4.8M`. Hover for today's
figure, an hourly chart, this session, all time, results compressed, the
estimated dollars saved and the tools that saved most. Click to open the
Siftctx side panel. A warning icon appears when a Claude plan's usage limit is
close (and a warning background once it's reached), with a **Switch account**
link. When Siftctx isn't running or isn't installed, the status bar says so.

**Side panel** (Siftctx icon in the activity bar):

- **Savings:** today and all time, with dollars at API prices, how much smaller
  compressed tool output got, and the tools that saved most today (folded). Hover
  for the current session and the per-month estimate. The same numbers as the
  dashboard.
- **Accounts:** your normal logins and the accounts added with
  `siftctx accounts add`. Claude Code accounts show how much of the 5-hour and
  weekly limits is left and when they reset. **Switch** starts the agent with that
  account in a new terminal (`siftctx claude work`); a session that is already
  open keeps its account.
- **Setup:** a checklist of what isn't done yet, with finished steps folded: proxy running,
  Claude Code and Codex connected, proxy starting at login, tray icon, Claude
  Code status line, tools (MCP) registered in each agent, the extension in each
  editor, exact token counts (tiktoken) and updates. Each open item has an
  action: Connect, Start, Install, or a command to copy or type into a
  terminal. If Siftctx isn't installed it shows the install steps instead.
- **Help:** getting started, commands, common problems, and links to the
  README, GitHub Discussions and issues.

**Commands** (Command Palette, "Siftctx: …"): open the dashboard in an editor
tab or the browser, connect or disconnect an agent, turn features on or off
(aggressive mode, repeated-read pointers, concise replies, images and the
other on/off settings), search memories, recent sessions, search stored tool
output, show a stored original by ref, run the health check (doctor), check
for an update, and a Get started walkthrough.

**Updates:** an open window keeps running the version it started with. Within an
hour of a newer one being installed, the status bar shows "Reload to update";
click it to reload the window.

## What it does on your computer

- It talks only to the Siftctx service on `127.0.0.1` (port `siftctx.port`).
  Nothing is sent anywhere else. Checking for an update asks the service, which
  asks PyPI for the latest version number; that only happens when you click
  Check.
- Changes (connecting an agent, installing the extension elsewhere, updating)
  ask first. Install and setup commands are typed into a terminal for you to
  run; nothing is installed without you pressing Enter.
- It asks Siftctx for its version first and calls only what that version
  has. Searching and showing stored output, and the agents-and-tools check,
  need Siftctx 0.6.0 or newer.
- The agents-and-tools check asks each agent which tools it has (e.g.
  `claude mcp list`), so it runs only when you click it.
- Changes use the dashboard's access token, read from the dashboard page the
  same way your browser gets it. It's kept in memory only.
- In a remote window (SSH, WSL, containers) the extension runs where the
  workspace is, so Siftctx needs to be installed there too.

Dollar figures are estimates at API prices, not money billed.

## Settings

| Setting | Default | |
| --- | --- | --- |
| `siftctx.port` | `8787` | Port of the local Siftctx service |
| `siftctx.refreshSeconds` | `15` | How often the status bar and Savings view update |

## Install from a clone

```sh
cd editors/vscode
npx @vscode/vsce package
code --install-extension siftctx-*.vsix     # or cursor / windsurf / antigravity-ide
```
