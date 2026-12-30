# Changelog

## 0.11.0 (2026-12-30)

- **Turn Siftctx off or uninstall it from the dashboard.** The top bar has a Turn off / Turn on
  button on every tab, with a banner while it's off. Settings starts with a "Turn off or
  uninstall" card; uninstalling asks first and can also delete your saved data. On Windows
  and for pip installs, uninstalling still needs a terminal.
- The menu-bar popover says "Off" while Siftctx is off, and the VS Code side panel's Setup view
  has on/off and uninstall rows (0.8.1).
- `siftctx uninstall` stops before removing anything if it can't change an agent's settings.
- Windows: accented and other non-English characters in agent settings, `CLAUDE.md` and
  `config.toml` are no longer garbled when Siftctx changes those files.

## 0.10.0 (2026-12-30)

- **Fixed: agents could wait forever after a restart or a macOS update.** The tokenizer's
  vocabulary was kept in the temp folder, which macOS empties. It was then downloaded
  again during a request, with no time limit, so a stalled download (a firewall waiting
  for an answer, for example) held up every request. It is now kept in `~/.siftctx`, and
  after 5 seconds Siftctx estimates token counts instead.
- If compressing a request ever takes over 15 seconds, the request is sent unchanged.
- **New: `siftctx disable` and `siftctx enable`.** Off sends agents straight to their
  provider; on connects the same agents again. Also in the dashboard (Settings >
  Connections) and the VS Code extension (0.8.0).
- **New: `siftctx uninstall`** undoes the setup and removes the package in one step.
  `--purge` also deletes your saved data.
- Disconnecting an agent keeps settings you changed after connecting it. Before, it could
  remove your own status line or server address.
- `siftctx wrap` starts the agent without Siftctx when the proxy can't start, unless the
  agent's own settings point at the proxy; it then says how to turn that off.
- **The VS Code extension says when it needs a reload** (0.7.0). After an update, open
  windows kept running the old version with no sign of it. Within an
  hour they now show a "Reload to update" button in the status bar, and one message per
  version offers the same.

## 0.9.0 (2026-12-23)

### Changes you'll notice

- **Pick a project instead of typing its path.** The dashboard's Project tab lists the
  projects you've used with Claude Code, Codex or Gemini CLI, has a Browse button, and
  accepts a project's name.
- **Usage limits on the dashboard's Savings tab:** what is left of each Claude Code
  account's 5-hour and weekly limits, and when they reset. Before, this was only in
  the Accounts tab.

### Fixes

- The dashboard and notifications could show 0% left or 100% used just before a
  limit was reached. They now say so only when Claude does or the limit is used up.
- The bar of a limit that is reached was empty in the Accounts tab. It is now red.
- The README gave the wrong Anthropic address for Kilo Code 7: it needs `/v1` at the
  end, or every request fails.

## 0.8.0 (2026-12-23)

### Changes you'll notice

- **Project advisor: `siftctx advise`.** Suggests skills, agents, hooks, instruction
  changes and structure fixes for a project, each with its reason and evidence. It
  reads the project's files and, if session notes are on, what your sessions did
  repeatedly. It runs on your machine and calls no model. Nothing is written until
  you run `--apply`, which never overwrites existing text. Also in the dashboard's
  new Project tab, and for agents as the `siftctx_advise` tool.
- **Open a request** in the dashboard's recent list to see which results were
  shortened, with each original next to its shortened version.
- **Search the dashboard** with ⌘K or Ctrl K: tabs, settings, sessions and stored outputs.
- **Usage-limit warnings say when you'd run out** if that is before the limit resets,
  going by your average pace in the current window. It's an estimate.
- **A shorter Savings tab:** the share of tool output removed and the share of all
  tokens saved sit side by side, and the breakdowns fold away.
- **`siftctx discover`** shows which tool output still costs tokens, why it was
  left alone or shrank little, and the setting that would help. Siftctx now notes
  the size, tool and reason of larger results it leaves alone, never their text.
- **Accounts in the VS Code extension** (0.6.0): each account with what is left of its
  5-hour and weekly limits (Claude Code) and when they reset, and a button to start
  the agent with it in a new terminal. The side panel is shorter: finished setup
  steps, the tool list and help are folded.
- **Keep and drop rules**: `[[rules]]` in config.toml says which lines of a
  command's output to always keep or leave out. Try them with
  `siftctx rules test`. Errors are always kept. The dashboard's Settings list them.
- **Diffs, lint findings, `kubectl get` and `docker ps`** have their own
  compressors. Diffs list every file and count any changed line left out, lint
  findings are grouped by rule, and unhealthy pods and containers are shown first.
  Large diffs shrink less than before, because more of the change is shown
  (`siftctx bench`, synthetic samples: git diff 74.7%, ruff check 86.6%,
  docker ps 76.9%, kubectl get pods 97.2%).
- **See what agents fetch back.** A "Fetched back" card on the dashboard shows,
  per tool, how often agents asked for more of an output Siftctx shortened.
  Only the output's id and the time are stored, on your machine.
- **`siftctx bench --quality`** hides an error and an asked-for fact at random
  places in synthetic output and checks that both survive, and that the original
  can be recovered. It needs no API key and doesn't measure how well a model answers.
- **Projects are recorded for more Claude Code and Codex sessions,** including ones
  not started with `siftctx wrap`: Siftctx reads the working folder's name from the
  agent's own setup text. If you've turned on automatic memories or earlier-session
  lists, those sessions now get the ones for their project.
- **Search session notes by file or error.** `siftctx sessions search --file` and
  `--error`, and the same options in the `siftctx_sessions` tool, list matching
  sessions one per line with their id; then ask for the ones you want.
- **A note after compaction** (off by default, `after_compaction` under `[sessions]`).
  When Claude Code or Codex compacts a conversation, it gets one short note of your
  instructions, files edited and errors still open. The note goes to the model provider.
- **`siftctx learn` lists what you typed.** Near-duplicates are grouped, and sentences
  that don't look like yours are hidden (`--show-hidden` lists them; nothing is deleted).
  Prompts agents send in the background and to sub-agents are no longer recorded. A
  correction is now noted once the agent has replied to it.

### Fixes

- Session notes, once turned on, weren't recorded if Siftctx's database was created by
  an early development version. The database is now updated when Siftctx starts.
- Session notes could use a coding agent's own background text as a session's title,
  when the agent marked that text with an id.
- Session notes could miss a message you typed right after an agent sent a
  background request, such as a suggested next prompt.
- Learned corrections could include text inside `<private>` tags. New ones never do.
- A new large screenshot no longer holds up a request for as long:
  PNGs are saved without the slow extra pass (4–6 times
  faster on sample screenshots, files a few percent larger).
- `siftctx setup` could fail if the terminal output had been replaced.
- Commands could stop with an error on Windows when their output was piped and had
  characters the code page lacks. Those now show as `?`.

## 0.7.2 (2026-12-22)

### Changes you'll notice

- **The editor extension updates with Siftctx.** `siftctx update` and automatic
  updates now bring it up to date in every editor that already has it. Reload
  the editor's window to use the new version.
- **The extension can be installed in VS Code Insiders** from `siftctx setup` and
  the dashboard (VS Code extension 0.5.2). VS Code installed for all users on
  Windows is found too.
- **Updating to this version on Windows:** close your agents and editors first,
  because the older updater can still fail on files in use. If the extension is
  still old afterwards, run `siftctx update` once more.
- The README explains how to uninstall without leaving agents unable to connect.

### Fixes

- Windows: `siftctx update` could fail because Siftctx's tool servers, started by
  open agents, kept its files in use. It now stops them first, retries, and asks
  you to close `siftctx wrap` sessions. Automatic updates wait until agents are closed.
- Windows: `siftctx setup --undo` stops those tool servers, so the package can be
  removed afterwards.

## 0.7.1 (2026-12-22)

### Security

- **orjson is no longer used or installed by Siftctx.** Its current release
  (3.13.0) has unfixed bugs that a crafted request could use to corrupt memory
  or swap JSON fields. The proxy now uses Python's built-in JSON parser, which
  adds a few milliseconds per megabyte of request.

### Fixes

- A request with extremely deep nesting or an out-of-range number (`1e999`) is
  forwarded unchanged instead of failing or being altered.

## 0.7.0 (2026-12-22)

### Changes you'll notice

- **One look everywhere.** The logo is defined once (`siftctx/brand.py`) and used
  by the menu bar, tray, dashboard, popover, installed dashboard app, VS Code
  extension and social preview. Colours follow the logo's indigo and mint.
- **The macOS menu bar shows only today's figure** next to the logo (`2.7M`).
- **The popover is smaller** and shortens MCP tool names to `server · tool`.
- **VS Code extension 0.5.1**: the logo on the Today row and the dashboard
  button, short MCP tool names.
- **An installed dashboard app picks up a new icon**: the manifest's icon URL
  changes with the icon.

### Fixes

- A `siftctx wrap` inside another wrapped session no longer sends the outer
  session's project and profile headers.
- Settings no longer offers `siftctx service uninstall` while connected agents
  need the service.
- VS Code: "Updates → Check" failed with "api.version is not a function".

## 0.6.0 (2026-12-20)

### Security

- **Update if you run Siftctx 0.5.1 or older.** Those versions forwarded any
  `/siftctx` or `/siftctx/...` path they didn't have a route for to the
  configured model provider, with its query string and the request's headers,
  including the dashboard token header (`x-siftctx-token`). A newer editor
  extension asking an older proxy for a new route could trigger this. The
  proxy now answers those paths with a local 404 (the check ignores case, so
  `/SIFTCTX/...` too) and never forwards Siftctx's own `x-siftctx-*` headers
  on any route.

### Changes you'll notice

- **The menu-bar / system-tray icon comes with every install**, and
  `siftctx setup` offers to start it now and at login (default yes) on macOS,
  Windows, and Linux with `DISPLAY` or `WAYLAND_DISPLAY` set. It's skipped over
  SSH, in CI, in containers and in WSL; a failure only warns; `siftctx setup
  --undo` removes it. pystray, Pillow and (on macOS) PyObjC's WebKit are now
  regular dependencies, imported only when the tray starts, so the proxy and
  the Docker image don't need a display. `siftctx[tray]` still installs (empty
  alias).
- **Image compression is on in every install**, since Pillow now comes with
  it. Set `images = false` to keep originals. `siftctx[images]` is an empty
  alias.
- **`siftctx setup` offers the editor extension** (new "Editor extension"
  step, default yes) and installs it in the VS Code, Cursor, Windsurf and other
  VS Code-style editors it finds. Skipped in CI, containers and plain SSH
  sessions, but not in a VS Code Remote-SSH terminal; a failure only warns.
  `siftctx setup --undo` removes it only from the editors setup installed it
  in (noted in `~/.siftctx/setup-editors.txt`; editors it couldn't remove stay
  listed for the next undo) and says how to remove other copies. `siftctx
  doctor` lists it per editor; not installed is shown as information, not a
  warning. The wheel now ships every file the extension needs.
- **Repeated file reads become pointers, on by default** (`[compression]
  dedupe_reads`; a switch in the dashboard's Settings). A read that returns
  exactly the same text as an earlier read of the same file, still in the
  request in full and with no edit or write to that file in between, becomes a
  short pointer to the earlier copy. The earlier copy is never changed, and the
  original stays retrievable. In aggressive mode the earlier copy is then kept
  exact instead of being compressed once it is old.
- **Tool definitions that appear twice, byte for byte, in one request are sent
  once** (`dedupe_tools`, on by default). Opt-in `share_tool_descriptions`
  keeps a long description shared by several tools on the first tool only.
- When a provider can't be reached (DNS, refused connection, TLS, timeout) the
  proxy answers `502 {"error": "upstream unreachable: <host>"}` and logs one
  line, instead of a 500 with a traceback. If a reply breaks off after it has
  started, the body ends there without an error in the log.

### New

- VS Code extension 0.4.0 (also for Cursor, Windsurf and other editors using
  Open VSX): a Siftctx side panel with **Savings** (the dashboard's numbers),
  a **Setup** checklist (proxy, connected agents, tools in each agent, tray,
  status line, the extension in each editor, exact token counts, updates; each
  open item has an action or a command to copy) and **Help**; install steps
  when Siftctx isn't installed; a Get started walkthrough; commands to open the
  dashboard in an editor tab, connect and disconnect agents, turn features on
  or off, search memories and stored output, show recent sessions and stored
  originals, run the health check and check for updates. The status bar is
  shorter (an icon and today's tokens), its hover is laid out as one figure, a
  chart, a small table and a row of links, and clicking it opens the side
  panel. Commands are typed into a terminal, never run for you; changes ask
  first. The agents-and-tools check runs only when you click it. The extension
  checks the proxy's version first (again before every call that sends the
  dashboard token, and whenever the port changes) and calls only routes that
  version has: searching and showing stored output and the agents-and-tools
  check need Siftctx 0.6.0 or newer. Showing an original reads it page by
  page, up to 2 MB, and says when it's cut off. The listing says what Siftctx
  is and that the extension needs the siftctx proxy; it's listed under AI.
- Dashboard API: `GET /siftctx/api/originals?q=` and
  `/siftctx/api/originals/{ref}` (search stored originals, or read one in
  pages with `offset`/`end`/`total`; need the dashboard token), and
  `/siftctx/api/doctor?network=0` skips contacting the providers. The
  dashboard card for the extension is now called "Editor extension".
- Linux: `siftctx tray --install` starts the tray at login through
  `~/.config/autostart/siftctx-tray.desktop` (it used to be macOS and Windows
  only), and the dashboard's Settings can turn it on and off there too.
  Without PyGObject the Linux icon has no menu (click opens the details panel;
  quit with `siftctx tray --uninstall`).
- Shorter replies (`[steering] concise`, off by default): the instruction now
  says code, commands and tool calls are unaffected, so only prose gets
  shorter. It's never added twice when a request already has it, is added to an
  existing OpenAI system/developer message with content parts instead of a
  second system message, follows Gemini's `system_instruction` spelling when a
  client uses it, and no longer starts OpenAI Responses `instructions` with
  blank lines. With it on, the system prompt changes once after updating, so
  the first request misses the prompt cache. The output-token saving isn't
  measured yet.
- `siftctx bench` has ten more samples: test runners (pytest, `node --test`,
  `go test`, `cargo test`), package managers (npm, uv) and container and cloud
  tools (docker build, kubectl, aws, terraform). Four are real output captured
  locally (scrubbed); the rest are synthetic. Each checks that the failing test
  names and error lines survive. `siftctx bench` and `siftctx bench --session`
  now say when token counts are estimates (characters / 4, without tiktoken),
  so they aren't mistaken for the exact counts in the README; install
  `siftctx[all]` for exact counts.

### Faster

- Less time added per request, with byte-identical output. On a simulated
  60-turn session (Anthropic format, M1 Pro, median of `process_request`
  including store writes), a request whose history was already compressed
  went from about 4.4 ms to 2.4 ms, and the first request after a restart
  from about 133 ms to 84 ms. Token counts of history not seen before are
  computed on several threads, line matching and templating use faster
  equivalent regexes, and the proxy loads the tokenizer at start-up instead
  of on the first request (~70 ms).

### Fixes

- Errors that were dropped on some real tool output are now kept: exception
  names like `ValueError`, Rust panics, uv's "No solution found", Kubernetes
  `CrashLoopBackOff`/`OOMKilled`, Terraform "must be replaced", and failure
  marks (`✖`, `×`). Error lines now take priority over lines that only match
  the question, so a question word matching every line can't crowd them out.
- Long tool lines (kubectl tables, docker build steps, npm's verbose log) were
  treated as prose; they now get line compression, which always keeps errors.
- JSON lists keep the odd item out, e.g. the one stopped server among running
  ones, even when nothing in it looks like an error.
- `siftctx wrap claude --port N` sent requests to port 8787 anyway when
  `siftctx connect` was on, because Claude Code prefers `env` in
  settings.json over the environment. The wrapper now also passes the address
  with `--settings`.
- With Codex 0.172's script-based tool calls, a `siftctx_retrieve` result was
  compressed again, so the original never came back in full. Results of
  scripts that call a protected tool are now left alone, and a script that
  calls an edit tool counts as changing files for repeated-read detection.
- Codex requests showed 0 input and output tokens on the dashboard: the
  ChatGPT backend's per-tool counts were read instead of the totals.

### Docs and project

- README: the quick start begins with the install command; real-use figures
  updated from `siftctx stats` on the maintainer's machine (tool output 56.9%
  smaller, 5.1% of all tokens sent); Gemini CLI note: it works through Siftctx
  with a Gemini API key (Workspace logins are routed but untested), and Google
  currently rejects the Gemini CLI for personal "Login with Google" accounts,
  with or without Siftctx.
- Base URL settings for Cline, Roo Code, Kilo Code and Continue, and what has
  been tested with each agent.
- Issue templates for bugs and for output that compresses badly; questions
  and "I use it with X" reports go to Discussions.
- Tests: CI checks that p90 added latency stays under 50 ms on a replayed
  30-turn session, and that compressed output for the bench samples doesn't
  change.

## 0.5.1 (2026-12-17)

- Fix: the dashboard showed an empty limit-warning bar (and sometimes the
  Install app button) when there was nothing to show.

## 0.5.0 (2026-12-17)

- **Python 3.11 or newer is now required.** Python 3.10 reached end of life in
  October 2026, and the fixed releases of Pillow (13) and filelock (4.3) no
  longer support it. On 3.10, Siftctx 0.4.0 keeps working but won't update.

- Claude Code plugin: `/plugin install siftctx --marketplace niranravindran/siftctx`
  adds the MCP tools and a `siftctx` skill for setup and savings.
- Usage-limit alerts: at 80% and 95% of a Claude plan's 5-hour or weekly limit,
  and when it's hit, a desktop notification (once each) and a warning with a
  **Switch account** link in the dashboard, the menu-bar panel and the VS Code
  status bar. Settings → Notifications turns them off.
- Windows and Linux tray: the icon shows today's tokens saved; clicking it
  opens the same details panel as on macOS, in a small window. Windows shows a
  one-time tip on keeping the icon visible.
- Dashboard: **Where your tokens go** (system prompt, tool definitions,
  conversation and what was removed, per average request) and the share of
  input served from the provider's prompt cache.
- "This session" savings (all agents, since the last 30-minute break) in the
  menu-bar panel and VS Code hover.
- The dashboard can be installed as an app from Chrome or Edge.
- Faster: screenshots in the history are shrunk once instead of every turn,
  statistics read on their own database connection (WAL), and large requests
  are parsed with orjson. In one local measurement, a real 383k-token
  conversation went from about 250 ms to about 80 ms per turn; `siftctx perf`
  shows yours.
- Fix: tool results with no content are no longer sent on with `"content": null`.
- VS Code extension 0.3.0: limit warning and this session in the hover;
  publishing workflow for Open VSX and the Visual Studio Marketplace.
- GitHub: CodeQL scanning and Dependabot.

- Help: the dashboard's Guide has a "Several accounts" section (adding more
  accounts, switching, sharing), and `siftctx --help`, `siftctx accounts
  --help` and the `siftctx` home screen show how to add and switch accounts.
- Dashboard → Settings → **Health check**: runs what `siftctx doctor` checks and
  lists the results.
- Dashboard → Settings → **Status bar in your editor**: finds VS Code, Cursor,
  Antigravity, Windsurf and VSCodium and installs, updates or removes the
  Siftctx extension in each. The extension ships inside the package; the
  .vsix is built locally, nothing is downloaded.
- Fix: the background service starts with a bare PATH (on macOS launchd gives
  `/usr/bin:/bin:/usr/sbin:/sbin`), so it couldn't find `uv`, `pipx` or the
  agents in `~/.local/bin`, Homebrew, npm or nvm folders, and npm-installed
  agents couldn't find `node`. Automatic updates could fail and the health
  check reported installed agents as missing. Programs are now looked for in
  the usual install folders and run with those folders on PATH.
- Menu bar and tray: show tokens saved today ("6.7M tokens") instead of
  dollars; the menu lists tokens today, tokens all time, then the dollar
  estimate.
- Tray: the savings summary in the menu is now normal, readable text (it was a
  faint grey disabled item), one figure per line; clicking it opens the dashboard.
- VS Code extension (`editors/vscode`): shows "saved … tokens ($…) today" in the
  status bar of VS Code, Cursor or Antigravity, for people who use Claude Code's
  chat panel, which can't show a custom status line. Reads only the local service.
- macOS menu bar: clicking the Siftctx icon opens a popover with tokens saved
  today (large), an hourly chart, all-time tokens, results compressed and the
  tools that saved most; dollars are a small estimate line. Right-click for the
  menu. The `tray` extra now installs PyObjC's WebKit on macOS.
- Accounts tab: each account shows the email it's logged in as (Claude Code,
  Gemini CLI) or that it isn't logged in yet, and for Claude Code how much of
  the 5-hour and weekly limits is left, when they reset, and "Limit reached"
  when one is hit. Limits are read from the `anthropic-ratelimit-unified-*`
  headers on Claude's replies as they pass through. A note appears when an
  account uses the same login as the normal one. `/siftctx/api/accounts` now
  answers local clients only, since it includes emails.
- Accounts tab: **Switch to this account** opens a new terminal window already
  running that account (log in there the first time), in a project folder you
  pick from the ones Claude Code has been used in, most recent first.
- Dashboard: **Update now** installs a new version and restarts the background
  service, after "Check for updates" finds one (uv tool and pipx installs).
- VS Code extension 0.2.0: hovering the status-bar item shows a panel like the
  macOS one: tokens saved today, an hourly chart, all-time tokens, results
  compressed, top tools, and links to the dashboard. The status bar leads with
  tokens.
- `/siftctx/api/status`: a small JSON summary (running total and today) for
  editor status bars.

## 0.4.0 (2026-12-16)

- Settings page: a Connections section with switches for routing every Claude
  Code or Codex session through Siftctx, starting the proxy at login, the
  tray icon and Claude Code's status line (each shows the matching command);
  search; "Show advanced settings" with the options that were only in
  config.toml (minimum saving, image size, tools never to compress, semantic
  search); a reset link on each changed setting.

- Accounts tab in the dashboard: add Claude Code, Codex, Gemini CLI or
  Copilot CLI accounts, copy the
  command to start each one, see usage per account, share instructions,
  settings, commands/agents/skills and chat history with your normal login
  (so `--continue` works after switching), turn on session notes, and remove
  an account. Same from the terminal: `siftctx accounts add|share|remove`.
- `siftctx claude work` (also codex, gemini, copilot) starts an agent with an account
  (short for `siftctx wrap claude --account work`); `siftctx claude` uses
  your normal login.

- `siftctx update` upgrades Siftctx the way it was installed (uv, pipx or
  pip) and restarts the background proxy and tray; `--check` only checks.
  The dashboard's Guide shows the installed version and can check for updates.
- Automatic updates, on by default for the background service when installed
  with uv or pipx: once a day it requests pypi.org/pypi/siftctx/json (PyPI
  sees your IP address; nothing else is sent) and installs a new version when
  no agent request is in progress, then restarts. Turn off in Settings, with
  `[updates] auto = false`, `SIFTCTX_AUTO_UPDATE=0` or `SIFTCTX_OFFLINE=1`.
  Wrapped or hand-started proxies, pip installs, local folders and Docker are
  never auto-updated.
- Fix: a provider dropping the connection mid-stream no longer leaves the
  upstream connection open.
- Security: the dashboard page and its changes now also require the
  connection to come from this machine (with `--host 0.0.0.0` the Host header
  alone could be faked from the network). Docker sets
  `SIFTCTX_DASHBOARD_ANY_CLIENT=1` since its port is published on 127.0.0.1.
- Fix: special characters in a setting no longer write a config.toml that
  can't be read.

## 0.3.0 (2026-12-16)

- Fix: `siftctx --version` and the home screen showed 0.2.1 in 0.2.2 and 0.2.3.
- Windows support: `siftctx service install` and `siftctx tray --install`
  start the proxy and the system-tray icon at login (per-user Run key, no
  admin rights, no console window); `siftctx setup` adds PowerShell
  shortcuts (keeping the profile's encoding) and `--undo` removes them; the
  Claude Code status line command works with Windows paths. CI now runs the
  tests on Windows.
- Fix: shell aliases from `siftctx setup` broke when the siftctx path needed
  quoting (spaces, or Windows paths in Git Bash).

- Fix: `siftctx wrap` crashed on Windows (`module 'signal' has no attribute
  'SIGHUP'`). Also on Windows: checking whether another wrapped session was
  still running could end that process, and the shared proxy now starts in
  its own process group without a console window.

- Redesigned dashboard: light and dark themes (switch in the top bar), a
  built-in guide (`?`), an explanation behind every figure, a getting-started
  checklist, grouped settings with help text, and empty states that say what
  to do next.
- Money: the dashboard, menu bar and `siftctx stats` now lead with the total
  saved so far, plus an estimate per month at your current rate and a
  clearly labelled list-price value (no cache discount; an upper bound).

- `siftctx wrap claude|codex --account NAME` runs the agent with its own login
  folder, so you can keep several accounts and switch by name. `siftctx
  accounts` lists them; the dashboard shows usage per account. The name stays
  on this machine.

- Dashboard, tray and `siftctx doctor` lead with how much smaller compressed
  tool output is, next to dollars saved and the share of everything sent.
  `siftctx stats` adds `tool_tokens_before`, `tool_tokens_after` and
  `tool_percent_saved`.
- Aggressive mode (`[compression] aggressive = true`, or the dashboard
  Settings tab): lower thresholds, tighter limits for tool results older than
  the latest `keep_fresh` (8), and compression of old file reads. Off by
  default.
- `siftctx bench --session` simulates a 30-turn session and compares standard
  and aggressive mode.
- Session notes (`siftctx sessions on`, off by default): the proxy records what
  each coding session did and shows agents the latest sessions when a new one
  starts (that list is sent to the new session's model provider; `--no-inject`
  records only). Stored locally, no model calls; `<private>` text is never
  stored. New
  `siftctx_sessions` MCP tool, `siftctx sessions` command and a Sessions tab in
  the dashboard.
- The dashboard opens on "Today", the same window as the tray and status line,
  so their dollar figures match. Token figures say whether they're before or
  after compression.

## 0.2.3 (2026-12-15)

- README: benchmark headline, demo GIF, dashboard screenshot and badges, so
  the PyPI page shows them too.
- Releases are published to PyPI with trusted publishing (no stored token).

## 0.2.2 (2026-12-15)

- Tray: the menu bar title and menu are updated on the main thread, so they
  refresh reliably on macOS.
- Package metadata links to the source, issues and changelog.
- Listed in the official MCP Registry as `io.github.niranravindran/siftctx`.

## 0.2.1 (2026-12-14)

- README: install from PyPI with `uv tool install "siftctx[all]"`.
- Releases are built, tested and published to PyPI by GitHub Actions when a
  version tag is pushed.

## 0.2.0 (2026-12-14)

Renamed from "Slimctx" to **Siftctx** (that name was already used by other
packages). The command is now `siftctx`, and an existing `~/.slimctx` data
folder is moved to `~/.siftctx` automatically on first run.

Easier to use:

- `siftctx setup`: guided first-time setup that finds your agents, registers
  Siftctx's tools, and can add a login service and shell aliases. `--undo`
  removes it all.
- Running `siftctx` with no command shows status and next steps.
- Dashboard tabs for Memory, Learned corrections and Settings. Settings apply
  without a restart, including hand edits to `config.toml`.
- `siftctx doctor`, `siftctx perf`, `siftctx bench`.
- Estimated dollars saved on the dashboard, in `stats` and the tray, using
  API list prices (repeats priced as cache reads). Claude prices built in;
  others via `[pricing]` in `config.toml`.
- Savings in Claude Code's status bar when wrapped, and `siftctx statusline`
  for tmux and shell prompts.
- The status line also shows whether the proxy is running, tokens saved,
  context used, and what's left of the 5-hour and weekly plan limits, coloured
  green, yellow or red by how much is left. `siftctx statusline --install`
  adds it to Claude Code on its own.
- `siftctx tray --install` starts the tray icon at login.

More agents:

- `siftctx connect` / `disconnect`: route every Claude Code and Codex session
  through Siftctx, including their VS Code and JetBrains extensions, by editing
  their settings reversibly and running the proxy as a login service.
  `siftctx setup` now does this by default.

- `siftctx wrap gemini` (Gemini API and Google login) and `siftctx wrap opencode`.
- `siftctx wrap copilot --byok anthropic|openai` to use your own API key.
- `siftctx mcp install` registers the tools with Claude Code, Codex, Gemini CLI,
  Copilot CLI, OpenCode, Cursor, VS Code, Windsurf and Antigravity.

Better compression:

- Source code folding (signatures and docstrings kept, unrelated bodies folded).
- Ranked sentence selection for long text; optional LLMLingua-2.
- Screenshot downscaling for Anthropic, OpenAI and Gemini image formats.
- `siftctx_retrieve` with a query returns the best-matching passages;
  `siftctx_search` searches every stored original.
- `protect_recent`, `budget_tokens` and `protected_tools` settings.

Memory and learning:

- Shared memory across agents (`siftctx_memory_save` / `_search`,
  `siftctx memory`), optionally added to every request.
- Corrections you give agents are noticed and can be applied to an
  instructions file or saved as memories (`siftctx learn`).
- Optional "shorter answers" instruction.

Faster:

- Compression results are cached, so a long conversation costs about 20 ms per
  turn after the first pass instead of re-compressing everything.
- Faster line matching and token counting.

Agent fixes:

- Claude Code: the wrapper raises `bashOutputMaxChars` so Siftctx sees whole
  command output instead of Claude Code's 30,000-character cut.
- Codex: Siftctx's tools are pre-approved (non-interactive `codex exec` couldn't
  use them), and the MCP server gets the data folder it needs.

Also: Gemini request support in the proxy and library (`compress_contents`),
custom upstreams in `config.toml`, Python SDK integrations
(`siftctx.integrations`), a TypeScript client (`sdk/typescript`), a Dockerfile,
a background service (`siftctx service`) and a tray icon (`siftctx tray`).

## 0.1.0 (unreleased)

First public version.

- `compress()` and `compress_input()` library functions for Anthropic Messages,
  OpenAI Chat and OpenAI Responses requests.
- Compressors for logs and command output, JSON and long text; originals stored
  locally and retrievable with the `siftctx_retrieve` MCP tool.
- Local proxy for Anthropic, OpenAI, ChatGPT (Codex) and GitHub Copilot traffic.
- `siftctx wrap claude`, `siftctx wrap codex`, `siftctx wrap copilot`.
- Savings dashboard (`siftctx dashboard`).
