"use strict";
// Install commands, help topics and links. Pure: testable without VS Code.
const path = require("path");

const REPO = "https://github.com/niranravindran/siftctx";

// Quoted: zsh reads an unquoted [all] as a file pattern.
const INSTALL = 'uv tool install "siftctx[all]"';
const REINSTALL = 'uv tool install --force "siftctx[all]"';
const SETUP = "siftctx setup";
const START = "siftctx service install";
const ENABLE = "siftctx enable";
const DISABLE = "siftctx disable";
const UNINSTALL = "siftctx uninstall";

const LINKS = {
  readme: `${REPO}#readme`,
  install: `${REPO}#install`,
  uv: "https://docs.astral.sh/uv/getting-started/installation/",
  setup: `${REPO}#first-time-setup`,
  connect: `${REPO}#terminal-and-ide-siftctx-connect`,
  agents: `${REPO}#agent-notes`,
  dashboard: `${REPO}#dashboard`,
  dollars: `${REPO}#dollars-saved-and-the-status-bar`,
  memory: `${REPO}#memory-and-learning`,
  sessions: `${REPO}#session-notes`,
  updating: `${REPO}#updating`,
  uninstall: `${REPO}#uninstalling`,
  config: `${REPO}#configuration`,
  extension: `${REPO}/tree/main/editors/vscode#readme`,
  discussions: `${REPO}/discussions`,
  issues: `${REPO}/issues/new/choose`,
};

/** Help view: groups of entries. An entry opens a link or runs one of our commands. */
const HELP = [
  {
    label: "Getting started",
    icon: "rocket",
    items: [
      { label: "Walkthrough", detail: "Install, set up, connect, open the dashboard", command: "siftctx.help" },
      { label: "Install Siftctx", detail: INSTALL, link: LINKS.install },
      { label: "First-time setup", detail: SETUP, link: LINKS.setup },
      { label: "Connect agents", detail: "Claude Code, Codex, their IDE extensions", link: LINKS.connect },
    ],
  },
  {
    label: "Commands",
    icon: "terminal",
    items: [
      { label: "All Siftctx commands", detail: "Command Palette", command: "siftctx.paletteCommands" },
      { label: "Open dashboard", command: "siftctx.openDashboard" },
      { label: "Turn features on or off", command: "siftctx.toggleSettings" },
      { label: "Turn Siftctx off", detail: DISABLE, command: "siftctx.disable" },
      { label: "Turn Siftctx on", detail: ENABLE, command: "siftctx.enable" },
      { label: "Uninstall Siftctx", detail: UNINSTALL, command: "siftctx.uninstall" },
      { label: "Search memories", command: "siftctx.searchMemory" },
      { label: "Recent sessions", command: "siftctx.recentSessions" },
      { label: "Show a stored original by ref", command: "siftctx.retrieve" },
      { label: "Run health check", command: "siftctx.doctor" },
    ],
  },
  {
    label: "Common problems",
    icon: "question",
    items: [
      {
        label: "The agent gets no answer",
        detail: "Turn Siftctx off, then restart the agent",
        tip: `Run \`${DISABLE}\`. Agents go straight to their provider until you run \`${ENABLE}\`.`,
        command: "siftctx.disable",
      },
      {
        label: "Status bar says Siftctx isn't running",
        detail: "Start it, or check the port",
        tip: `Start the background proxy with \`${START}\`, or run an agent with \`siftctx wrap claude\`. If it runs on another port, change the siftctx.port setting.`,
        link: LINKS.setup,
      },
      {
        label: "Savings stay at 0",
        detail: "The agent isn't sending requests through Siftctx",
        tip: "Connect the agent (Setup view), then start a new session. Agents without a configurable endpoint (Copilot in VS Code, Cursor's own models) get only the tools.",
        link: LINKS.agents,
      },
      {
        label: "\"siftctx: command not found\"",
        detail: "uv's tool folder isn't on PATH",
        tip: "Run `uv tool update-shell`, then open a new terminal.",
        link: LINKS.install,
      },
      {
        label: "Uninstalling, or \"connection refused\" after it",
        detail: "Use siftctx uninstall",
        tip: "`siftctx uninstall` gives connected agents their own settings back, then removes the package. If the package is already gone, install it again and run that. Restart agents that were open.",
        link: LINKS.uninstall,
      },
      {
        label: "Remote, WSL or containers",
        detail: "Install Siftctx where the agent runs",
        tip: "This extension talks to Siftctx on the machine where the workspace runs. Install Siftctx there too.",
        link: LINKS.extension,
      },
      {
        label: "Something else",
        detail: "Run the health check",
        command: "siftctx.doctor",
      },
    ],
  },
  {
    label: "Links",
    icon: "link",
    items: [
      { label: "README", link: LINKS.readme },
      { label: "What the dollar figures mean", link: LINKS.dollars },
      { label: "Memory and session notes", link: LINKS.memory },
      { label: "Configuration", link: LINKS.config },
      { label: "Ask a question (GitHub Discussions)", link: LINKS.discussions },
      { label: "Report a problem (GitHub issues)", link: LINKS.issues },
    ],
  },
];

/**
 * Where the siftctx command is, or null. VS Code started from the Dock may not have
 * the shell's PATH, so also look where uv and pipx put tools.
 */
function findSiftctx(env, home, platform, exists) {
  const win = platform === "win32";
  const names = win ? ["siftctx.exe", "siftctx.cmd", "siftctx"] : ["siftctx"];
  const sep = win ? ";" : ":";
  const join = win ? path.win32.join : path.posix.join;
  const dirs = String(env.PATH || env.Path || "")
    .split(sep)
    .filter(Boolean);
  if (env.UV_TOOL_BIN_DIR) dirs.push(env.UV_TOOL_BIN_DIR);
  if (env.XDG_BIN_HOME) dirs.push(env.XDG_BIN_HOME);
  if (home) dirs.push(join(home, ".local", "bin"));
  for (const dir of dirs) {
    for (const name of names) {
      const full = join(dir, name);
      if (exists(full)) return full;
    }
  }
  return null;
}

module.exports = { HELP, LINKS, INSTALL, REINSTALL, SETUP, START, ENABLE, DISABLE, UNINSTALL, findSiftctx };
