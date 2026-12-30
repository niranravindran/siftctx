"use strict";
// What the Savings, Accounts and Setup views show, as plain objects (extension.js turns them
// into tree items). Pure, so it can be tested without VS Code.
//
// A node: { id, label, description?, tooltip?, status, action?, children?, collapsed?, account? }
//   status: "ok" | "todo" (needs doing) | "optional" | "info" | "error"
//   action: { kind: "cmd", cmd }            copy or type a command
//           { kind: "integration", key, on }  POST /siftctx/api/integrations
//           { kind: "editor", key }           POST /siftctx/api/editors
//           { kind: "command", command }      one of our VS Code commands
//           { kind: "link", url }
//           { kind: "update" }                POST /siftctx/api/update
//           { kind: "account", account }      start an agent with that account
const { compact, money, toolName, validPort } = require("./format");
const { INSTALL, REINSTALL, SETUP, START, LINKS } = require("./help");

// ---------------------------------------------------------------- Savings

/** From /siftctx/api/dashboard?range=today: the same numbers the dashboard shows.
 * Three figures; the rest is in their tooltips and the folded tool list. */
function savingsNodes(data) {
  if (!data) return [];
  const m = data.money || {};
  const s = data.summary || {};
  const ses = data.session || {};
  const today = ["Tokens Siftctx kept out of requests since midnight, and their estimated cost at API prices."];
  if (ses.since) today.push(`Since the current run of agents started: ${compact(ses.tokens_saved || 0)} tokens.`);
  const total = ["Everything saved so far, with its estimated cost at API prices."];
  if (m.month_estimate !== null && m.month_estimate !== undefined) {
    total.push(`About ${money(m.month_estimate)} per month, from the last ${m.estimate_days} days.`);
  }
  const nodes = [
    {
      id: "today",
      label: "Today",
      description: `${compact(m.tokens_saved_today || 0)} tokens · ≈ ${money(m.usd_today || 0)}`,
      tooltip: today.join("\n"),
      status: "info",
      icon: "siftctx-logo",
      brand: true,
    },
    {
      id: "total",
      label: "All time",
      description: `${compact(m.tokens_saved || 0)} tokens · ≈ ${money(m.usd || 0)}`,
      tooltip: total.join("\n"),
      status: "info",
      icon: "graph",
    },
    {
      id: "tool",
      label: "Compressed tool output",
      description: s.tool_tokens_before ? `${Math.round(Number(s.tool_percent_saved) || 0)}% smaller` : "none yet today",
      tooltip: `How much smaller the compressed tool results were, today: ${(s.results_compressed || 0).toLocaleString("en-US")} results.`,
      status: "info",
      icon: "fold",
    },
  ];
  const top = (data.by_tool || []).filter((t) => t.saved > 0 && t.before > 0).slice(0, 5);
  if (top.length) {
    nodes.push({
      id: "top",
      label: "Most saved today",
      status: "info",
      icon: "list-ordered",
      collapsed: true,
      children: top.map((t, i) => {
        const [server, tool] = toolName(t.name);
        const saved = `${compact(t.saved)} · −${Math.round((t.saved / t.before) * 100)}%`;
        return {
          id: `top-${i}`,
          label: tool === "(unknown)" ? "Unnamed tool" : tool,
          description: server ? `${saved} · ${server}` : saved,
          tooltip: tool === "(unknown)" ? "Results whose tool name wasn't in the request." : String(t.name),
          status: "info",
          icon: server ? "plug" : "tools",
        };
      }),
    });
  }
  return nodes;
}

// ---------------------------------------------------------------- Accounts

const ACCOUNT_AGENTS = new Set(["claude", "codex", "gemini", "copilot"]);
const ACCOUNT_NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/; // as in siftctx/wrap.py

/** The command that starts an agent with an account ("" is the normal login).
 * Built here from checked parts, never taken from a reply; null if they're odd. */
function accountCommand(agent, name, port = 8787) {
  if (!ACCOUNT_AGENTS.has(agent) || (name && !ACCOUNT_NAME.test(name))) return null;
  const parts = ["siftctx", agent];
  if (name) parts.push(name);
  if (port !== 8787) parts.push("--port", validPort(port));
  return parts.join(" ");
}

/** "16:00", "Fri 16:00" on another day, or "30 Nov, 16:00" further away. */
function clock(ts, now) {
  const d = new Date(ts * 1000);
  const opts = { hour: "2-digit", minute: "2-digit" };
  if (Math.abs(ts - now) > 6 * 86400) Object.assign(opts, { day: "numeric", month: "short" });
  else if (d.toDateString() !== new Date(now * 1000).toDateString()) opts.weekday = "short";
  return d.toLocaleString([], opts);
}

const CLAIMS = { five_hour: "5h", seven_day: "7d" };
// Same rule as siftctx/limits.py: the window itself, or the one Claude's reply names.
const isFull = (w, limits) =>
  w.status === "rejected" || Number(w.used) >= 1 || (limits.status === "rejected" && CLAIMS[limits.claim] === w.key);
/** Whole percent; 100 only when it is really used up. */
const usedPercent = (w) => Math.min(Number(w.used) >= 1 ? 100 : 99, Math.max(0, Math.round((Number(w.used) || 0) * 100)));
const SHORT = { "5h": "5h", "7d": "week" };

function limitNode(id, w, limits, now) {
  const pct = usedPercent(w);
  const full = isFull(w, limits);
  const parts = [full ? "limit reached" : `${100 - pct}% left`];
  if (w.expired) parts.push("reset since last seen");
  else if (w.reset) parts.push(`resets ${clock(w.reset, now)}`);
  const tip = [`${w.label} limit: ${pct}% used.`];
  if (w.runs_out && !full) tip.push(`At your average pace it runs out about ${clock(w.runs_out, now)}.`);
  return {
    id: `${id}/${w.key}`,
    label: w.label,
    description: parts.join(" · "),
    tooltip: tip.join("\n"),
    status: full ? "error" : "info",
    icon: pct >= 80 ? "warning" : "dashboard",
    warn: pct >= 80,
  };
}

function accountNode(a, now, port) {
  // "/" and ":" can't be in a name, so ids never clash.
  const id = `acct:${a.agent}:${a.name || ""}`;
  const limits = a.limits || {};
  const windows = limits.windows || [];
  const cmd = accountCommand(a.agent, a.name, port);
  const node = { id, label: a.name || a.agentLabel, agentLabel: a.agentLabel, status: "info", icon: "account" };
  const about = [];
  const tip = [a.name ? `${a.agentLabel} · ${a.name}` : `${a.agentLabel} · normal login`];
  if (a.login && a.login.email) tip.push(a.login.email);

  // The window that blocks longest is the one that decides when it works again.
  const full = windows.filter((w) => isFull(w, limits)).sort((x, y) => (y.reset || 0) - (x.reset || 0))[0];
  if (full) {
    about.push(`${SHORT[full.key] || full.label} limit reached` + (full.reset ? ` · ${clock(full.reset, now)}` : ""));
    tip.push(`${full.label} limit reached` + (full.reset ? `, resets ${clock(full.reset, now)}.` : "."));
    node.status = "error";
  } else if (windows.length) {
    about.push(windows.map((w) => `${SHORT[w.key] || w.label} ${100 - usedPercent(w)}%`).join(" · ") + " left");
    if (windows.some((w) => usedPercent(w) >= 80)) Object.assign(node, { icon: "warning", warn: true });
  } else {
    if (a.name && a.agent !== "claude") about.push(a.agentLabel);
    if (a.login && !a.login.logged_in) {
      about.push("no login found");
      tip.push("Switch to it to log in. Accounts that use an API key show this too.");
    } else if (a.agent === "claude") {
      about.push("no limits seen yet");
      tip.push("Limits show after this account's next request through Siftctx.");
    }
  }
  if (windows.length && limits.seen) tip.push(`Limits as of ${clock(limits.seen, now)}, from Claude's own replies.`);
  if (windows.some((w) => w.expired)) tip.push("Some limits have reset since then; use outside Siftctx isn't counted.");
  node.description = about.join(" · ");
  node.tooltip = tip.join("\n");
  if (cmd) node.account = { agent: a.agent, name: a.name || "", label: tip[0], cmd };
  if (windows.length) {
    node.collapsed = true;
    node.children = windows.map((w) => limitNode(id, w, limits, now));
    if (cmd) {
      node.children.push({
        id: `${id}/switch`,
        label: "Switch to this account",
        tooltip: `Runs ${cmd} in a new terminal here.`,
        status: "info",
        icon: "arrow-swap",
        action: { kind: "account", account: node.account },
      });
    }
  } else if (cmd) {
    node.action = { kind: "account", account: node.account };
  }
  return node;
}

/** From /siftctx/api/accounts: normal logins in use, then the accounts added. */
function accountNodes(data, { now = Date.now() / 1000, port } = {}) {
  if (!data) return [];
  if (data.error) return [{ id: "acct-error", label: "Can't show accounts", description: data.error, tooltip: data.error, status: "info" }];
  const labels = data.agents || {};
  const rows = [];
  for (const agent of Object.keys(labels)) {
    const info = (data.default_info || {})[agent] || {};
    const used = (data.default_usage || {})[agent];
    if (used || (info.login && info.login.logged_in)) {
      rows.push({ agent, name: "", agentLabel: labels[agent], login: info.login, limits: info.limits });
    }
    for (const a of data.accounts || []) {
      if (a.agent === agent) rows.push({ ...a, agentLabel: labels[agent] });
    }
  }
  if (!rows.length) {
    return [{ id: "acct-add", label: "Add an account", status: "info", icon: "add", action: { kind: "command", command: "siftctx.openAccounts" } }];
  }
  return rows.map((a) => accountNode(a, now, port));
}

/** Quick pick rows for "Switch account"; accounts at a limit go last. */
function accountPicks(nodes) {
  return nodes
    .filter((n) => n.account)
    .map((n) => ({ label: n.account.label, description: n.description === n.agentLabel ? "" : n.description, account: n.account, full: n.status === "error" }))
    .sort((a, b) => Number(a.full) - Number(b.full));
}

// ---------------------------------------------------------------- Setup

const AGENTS = { connect_claude: "Claude Code", connect_codex: "Codex" };

function check(doctor, name) {
  return ((doctor && doctor.checks) || []).find((c) => c.name === name) || null;
}

function cmdNode(id, label, cmd, status, extra = {}) {
  return { id, label, description: cmd, status, action: { kind: "cmd", cmd }, ...extra };
}

/** Install steps, for when Siftctx isn't on this computer. */
function installNodes() {
  return [
    {
      id: "missing",
      label: "Siftctx isn't installed",
      description: "3 steps",
      tooltip: "This extension shows what Siftctx does; Siftctx itself is a separate program.",
      status: "todo",
    },
    {
      id: "uv",
      label: "1. Get uv (if you don't have it)",
      description: "docs.astral.sh/uv",
      status: "optional",
      action: { kind: "link", url: LINKS.uv },
    },
    cmdNode("install", "2. Install Siftctx", INSTALL, "todo"),
    cmdNode("setup", "3. Run setup", SETUP, "todo", {
      tooltip: "Asks before each change: tools for agents, always-on proxy, tray icon, this extension.",
    }),
    { id: "recheck", label: "Done? Check again", status: "info", action: { kind: "command", command: "siftctx.refresh" } },
  ];
}

/**
 * The checklist. state:
 *   installed, running   booleans
 *   health               /siftctx/health
 *   doctor               /siftctx/api/doctor?network=0; undefined until the user asks,
 *                        null while it runs, {error} on failure
 *   quickDoctor          false when the proxy is too old for doctor?network=0
 *   integrations         /siftctx/api/integrations items
 *   editors              /siftctx/api/editors
 *   update               /siftctx/api/version?check=1, null until asked
 *   appKey               this editor's key in editors (e.g. "vscode"), if known
 */
function setupNodes(state) {
  if (!state.running) {
    if (!state.installed) return installNodes();
    return [
      { id: "installed", label: "Siftctx installed", description: state.path || "", status: "ok" },
      cmdNode("start", "Start the proxy", START, "todo", {
        tooltip: "Keeps Siftctx running in the background, starting at login.",
      }),
      cmdNode("setup", "Or run the full setup", SETUP, "optional"),
      { id: "recheck", label: "Check again", status: "info", action: { kind: "command", command: "siftctx.refresh" } },
    ];
  }

  const nodes = [];
  const doctor = state.doctor;
  const proxyCheck = check(doctor, "Proxy");
  const version = (state.health && state.health.version) || "";
  nodes.push({
    id: "proxy",
    label: "Proxy running",
    description: version ? `v${version}` : "",
    tooltip: proxyCheck ? proxyCheck.detail : undefined,
    status: proxyCheck && proxyCheck.status !== "ok" ? "todo" : "ok",
  });

  const items = state.integrations || [];
  const byKey = Object.fromEntries(items.map((i) => [i.key, i]));
  const power = byKey.power;
  if (power) {
    const on = power.state === "on";
    nodes.push({
      id: "power",
      label: on ? "Siftctx is on" : "Siftctx is off",
      description: on ? "Turn off" : "Turn on",
      tooltip: power.help,
      status: on ? "info" : "todo",
      icon: "circle-slash",
      action: { kind: "command", command: on ? "siftctx.disable" : "siftctx.enable" },
    });
  }
  for (const [key, label] of Object.entries(AGENTS)) {
    const item = byKey[key];
    if (!item) continue;
    const bin = check(doctor, label);
    if (item.state !== "on" && bin && bin.detail === "not installed") {
      nodes.push({ id: key, label, description: "not installed", status: "info", tooltip: item.help });
      continue;
    }
    nodes.push(
      item.state === "on"
        ? { id: key, label, description: "connected", status: "ok", tooltip: item.help }
        : {
            id: key,
            label,
            description: "Connect",
            // A to-do only once the doctor has seen the agent on this computer.
            status: bin && bin.status === "ok" ? "todo" : "optional",
            tooltip: item.help,
            action: { kind: "integration", key, on: true, label, help: item.help },
          },
    );
  }
  for (const key of ["service", "tray", "statusline"]) {
    const item = byKey[key];
    if (!item) continue;
    const verb = key === "service" ? "Start" : "Install";
    if (item.state === "on") {
      nodes.push({ id: key, label: item.label, status: "ok", tooltip: item.help });
    } else if (item.state === "off") {
      nodes.push({
        id: key,
        label: item.label,
        description: verb,
        status: key === "service" ? "todo" : "optional",
        tooltip: item.help,
        action: { kind: "integration", key, on: true, label: item.label, help: item.help },
      });
    } else {
      nodes.push({ id: key, label: item.label, description: item.note || item.state, status: "info", tooltip: item.help });
    }
  }

  // MCP tools: from the doctor's "MCP in <agent>" lines.
  if (doctor === undefined && state.quickDoctor === false) {
    // Older proxies can't check without contacting the providers.
    nodes.push(
      cmdNode("check-update", "Agents and tools: needs Siftctx 0.6.0+", "siftctx update", "optional", {
        tooltip: "Update Siftctx to see which agents have its tools and whether token counts are exact.",
      }),
    );
  } else if (doctor === undefined) {
    // Runs the agents' own commands, so only when asked.
    nodes.push({
      id: "check",
      label: "Check agents and tools",
      description: "Run",
      tooltip: "Asks each agent which tools it has (e.g. claude mcp list). Nothing leaves this computer.",
      status: "optional",
      action: { kind: "command", command: "siftctx.checkSetup" },
    });
  } else if (doctor === null) {
    nodes.push({ id: "checking", label: "Checking agents and tools…", status: "info" });
  } else if (doctor.error) {
    nodes.push({
      id: "doctor-error",
      label: "Couldn't run the health check",
      description: doctor.error,
      status: "error",
      action: { kind: "command", command: "siftctx.checkSetup" },
    });
  } else {
    const mcp = doctor.checks.filter((c) => c.name.startsWith("MCP in "));
    if (mcp.length) {
      const children = mcp.map((c) => {
        const agent = c.name.slice("MCP in ".length);
        if (c.status === "ok") return { id: `mcp-${agent}`, label: agent, description: "registered", status: "ok" };
        if (!/^[a-z0-9-]{1,40}$/.test(agent)) return { id: `mcp-${agent}`, label: agent, description: c.detail, status: "todo" };
        return cmdNode(`mcp-${agent}`, agent, `siftctx mcp install --agent ${agent}`, "todo", { tooltip: c.detail });
      });
      nodes.push({
        id: "mcp",
        label: "Tools for agents (MCP)",
        description: children.every((c) => c.status === "ok") ? "all registered" : "",
        status: children.every((c) => c.status === "ok") ? "ok" : "todo",
        tooltip: "siftctx_retrieve, siftctx_search, memory and session notes, in each agent.",
        children,
      });
    }
    const tk = check(doctor, "Optional: tiktoken");
    if (tk) {
      nodes.push(
        tk.status === "ok"
          ? { id: "tiktoken", label: "Exact token counts", status: "ok", tooltip: "tiktoken is installed." }
          : cmdNode("tiktoken", "Exact token counts", REINSTALL, "optional", {
              tooltip: "Without tiktoken, token counts are estimates. Reinstalling with [all] adds it.",
            }),
      );
    }
  }

  const eds = (state.editors && state.editors.editors) || [];
  if (eds.length) {
    const children = eds.map((e) => {
      const here = e.key === state.appKey ? " (this editor)" : "";
      if (e.state === "on") return { id: `ed-${e.key}`, label: e.label + here, description: e.installed || "", status: "ok" };
      const verb = e.state === "update" ? "Update" : "Install";
      if (!e.can) return { id: `ed-${e.key}`, label: e.label + here, description: "no command-line launcher", status: "info" };
      return {
        id: `ed-${e.key}`,
        label: e.label + here,
        description: verb,
        status: e.state === "update" ? "todo" : "optional",
        action: { kind: "editor", key: e.key, label: e.label, verb },
      };
    });
    nodes.push({
      id: "editors",
      label: "Editor extension",
      status: children.some((c) => c.status === "todo") ? "todo" : "ok",
      children,
    });
  }

  const u = state.update;
  if (!u) {
    nodes.push({
      id: "update",
      label: "Updates",
      description: "Check",
      tooltip: "Asks PyPI for the latest version. Nothing else is sent.",
      status: "optional",
      action: { kind: "command", command: "siftctx.checkUpdate" },
    });
  } else if (u.error) {
    nodes.push({ id: "update", label: "Updates", description: u.error, status: "info", action: { kind: "command", command: "siftctx.checkUpdate" } });
  } else if (u.update_available) {
    nodes.push(
      u.can_update
        ? cmdNode("update", `Update to ${u.latest}`, u.command || "siftctx update", "todo", {
            tooltip: u.can_update,
          })
        : {
            id: "update",
            label: `Update to ${u.latest}`,
            description: "Update now",
            status: "todo",
            action: { kind: "update", latest: u.latest },
          },
    );
  } else {
    nodes.push({ id: "update", label: "Up to date", description: `v${u.installed}`, status: "ok" });
  }
  if (power) {
    nodes.push({
      id: "uninstall",
      label: "Uninstall Siftctx",
      tooltip: "Types siftctx uninstall in a terminal. It asks before removing anything.",
      status: "info",
      icon: "trash",
      action: { kind: "command", command: "siftctx.uninstall" },
    });
  }
  return nodes;
}

/** The checklist as shown: finished steps fold into one row, what's left stays in view. */
function foldDone(nodes) {
  const done = nodes.filter((n) => n.status === "ok");
  if (done.length < 2) return nodes;
  const rest = nodes.filter((n) => n.status !== "ok");
  const proxy = done.find((n) => n.id === "proxy");
  const setUp =
    done.some((n) => n.id.startsWith("connect_")) && !needsSetup(rest) && !rest.some((n) => n.status === "error");
  const group = {
    id: "done",
    label: setUp ? "Siftctx is set up" : `${done.length} steps done`,
    description: proxy ? proxy.description : "",
    tooltip: done.map((n) => n.label).join("\n"),
    status: "ok",
    collapsed: true,
    children: done.map((n) => (n.children ? { ...n, collapsed: true } : n)),
  };
  return setUp ? [group, ...rest] : [...rest, group];
}

function needsSetup(nodes) {
  return nodes.some((n) => n.status === "todo" || (n.children && needsSetup(n.children)));
}

/** This editor's key in /siftctx/api/editors, from vscode.env.appName. */
function appKey(appName) {
  const n = String(appName || "").toLowerCase();
  if (n.includes("cursor")) return "cursor";
  if (n.includes("windsurf")) return "windsurf";
  if (n.includes("vscodium")) return "vscodium";
  if (n.includes("antigravity")) return n.includes("ide") ? "antigravity-ide" : "antigravity";
  if (n.includes("visual studio code")) return n.includes("insiders") ? "vscode-insiders" : "vscode";
  return null;
}

// ---------------------------------------------------------------- quick picks and documents

/** Bool settings the API exposes, for a multi-select quick pick. */
function settingPicks(settings) {
  return (settings || [])
    .filter((s) => s.type === "bool")
    .map((s) => ({ key: s.key, label: s.label, detail: s.group, picked: Boolean(s.value), value: Boolean(s.value) }));
}

/** {key: newValue} for the toggles that changed. */
function settingChanges(picks, chosenKeys) {
  const chosen = new Set(chosenKeys);
  const out = {};
  for (const p of picks) {
    if (chosen.has(p.key) !== p.value) out[p.key] = chosen.has(p.key);
  }
  return out;
}

function when(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toISOString().slice(0, 16).replace("T", " ");
}

function memoryPicks(rows) {
  return (rows || []).map((r) => ({
    label: String(r.text).replace(/\s+/g, " ").slice(0, 120),
    description: [r.kind, r.project || "global"].filter(Boolean).join(" · "),
    detail: `#${r.id} · ${when(r.updated)}`,
    row: r,
  }));
}

function sessionPicks(rows) {
  return (rows || []).map((r) => ({
    label: r.title || r.id,
    description: [r.agent, r.project].filter(Boolean).join(" · "),
    detail: `${when(r.updated)} · ${r.turns} turns · ${r.edited} files edited · ${r.errors} errors`,
    row: r,
  }));
}

function memoryDocument(r) {
  return [`# Memory #${r.id}`, "", `${r.kind} · ${r.project || "global"} · ${when(r.updated)}`, "", String(r.text), ""].join("\n");
}

/** The doctor's checks as output-channel lines. */
function doctorLines(checks) {
  const mark = { ok: "✓", warn: "!", fail: "✗" };
  const width = Math.max(0, ...(checks || []).map((c) => c.name.length));
  const lines = (checks || []).map((c) => `${mark[c.status] || "?"}  ${c.name.padEnd(width)}  ${c.detail}`);
  const fails = (checks || []).filter((c) => c.status === "fail").length;
  lines.push("", fails ? `${fails} problem(s) to fix.` : "Everything needed is in place.");
  return lines;
}

module.exports = {
  savingsNodes,
  accountNodes,
  accountPicks,
  accountCommand,
  foldDone,
  setupNodes,
  installNodes,
  needsSetup,
  appKey,
  settingPicks,
  settingChanges,
  memoryPicks,
  sessionPicks,
  memoryDocument,
  doctorLines,
};
