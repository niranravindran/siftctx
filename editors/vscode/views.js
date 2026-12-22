"use strict";
// What the Savings and Setup views show, as plain objects (extension.js turns them
// into tree items). Pure, so it can be tested without VS Code.
//
// A node: { id, label, description?, tooltip?, status, action?, children? }
//   status: "ok" | "todo" (needs doing) | "optional" | "info" | "error"
//   action: { kind: "cmd", cmd }            copy or type a command
//           { kind: "integration", key, on }  POST /siftctx/api/integrations
//           { kind: "editor", key }           POST /siftctx/api/editors
//           { kind: "command", command }      one of our VS Code commands
//           { kind: "link", url }
//           { kind: "update" }                POST /siftctx/api/update
const { compact, money, toolName } = require("./format");
const { INSTALL, REINSTALL, SETUP, START, LINKS } = require("./help");

// ---------------------------------------------------------------- Savings

/** From /siftctx/api/dashboard?range=today: the same numbers the dashboard shows. */
function savingsNodes(data) {
  if (!data) return [];
  const m = data.money || {};
  const s = data.summary || {};
  const ses = data.session || {};
  const nodes = [
    {
      id: "today",
      label: "Today",
      description: `${compact(m.tokens_saved_today || 0)} tokens · ≈ ${money(m.usd_today || 0)}`,
      tooltip: "Tokens Siftctx kept out of requests since midnight, and their estimated cost at API prices.",
      status: "info",
      icon: "siftctx-logo",
      brand: true,
    },
    {
      id: "session",
      label: "This session",
      description: ses.since ? `${compact(ses.tokens_saved || 0)} tokens` : "–",
      tooltip: "Since the current run of agents started (all agents).",
      status: "info",
      icon: "history",
    },
    {
      id: "total",
      label: "All time",
      description: `${compact(m.tokens_saved || 0)} tokens · ≈ ${money(m.usd || 0)}`,
      tooltip: "Everything saved so far, with its estimated cost at API prices.",
      status: "info",
      icon: "graph",
    },
  ];
  if (m.month_estimate !== null && m.month_estimate !== undefined) {
    nodes.push({
      id: "month",
      label: "≈ per month",
      description: money(m.month_estimate),
      tooltip: `Average daily saving over the last ${m.estimate_days} days, times 30.`,
      status: "info",
      icon: "calendar",
    });
  }
  nodes.push({
    id: "tool",
    label: "Compressed tool output today",
    description: s.tool_tokens_before
      ? `${Number(s.tool_percent_saved) || 0}% smaller · ${(s.results_compressed || 0).toLocaleString("en-US")} results`
      : "nothing compressed yet",
    tooltip: "How much smaller the compressed tool results were, today.",
    status: "info",
    icon: "fold",
  });
  const top = (data.by_tool || []).filter((t) => t.saved > 0 && t.before > 0).slice(0, 5);
  if (top.length) {
    nodes.push({
      id: "top",
      label: "Most saved today",
      status: "info",
      icon: "list-ordered",
      children: top.map((t, i) => {
        const [server, tool] = toolName(t.name);
        const saved = `${compact(t.saved)} · −${Math.round((t.saved / t.before) * 100)}%`;
        return {
          id: `top-${i}`,
          label: tool,
          description: server ? `${saved} · ${server}` : saved,
          tooltip: String(t.name),
          status: "info",
          icon: server ? "plug" : "tools",
        };
      }),
    });
  }
  return nodes;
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
  return nodes;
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
