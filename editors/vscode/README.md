# Siftctx for VS Code

Shows how much [Siftctx](https://github.com/niranravindran/siftctx) saved today
in the editor's status bar:

```
siftctx · 4.8M tokens saved today
```

Claude Code's chat panel can't show a custom status line (that is a terminal
feature), so this puts the figure in the status bar under it instead. It works
in VS Code and editors built on it, such as Cursor and Antigravity.

- Hover for a panel: tokens saved today, an hourly chart, all-time tokens,
  results compressed, the tools that saved most, and links to the dashboard.
- Click to open the Siftctx dashboard.
- Shows "siftctx off" when the local service isn't running.

Dollar figures are estimates at API prices, the same ones the dashboard shows.

The extension reads only the local Siftctx service on `127.0.0.1`; it sends
nothing anywhere else. It needs Siftctx installed and running
(`siftctx service install`).

## Settings

| Setting | Default | |
| --- | --- | --- |
| `siftctx.port` | `8787` | Port of the local Siftctx service |
| `siftctx.refreshSeconds` | `15` | How often the status bar updates |

## Install from a clone

```sh
cd editors/vscode
npx @vscode/vsce package
code --install-extension siftctx-*.vsix     # or cursor / antigravity-ide
```
