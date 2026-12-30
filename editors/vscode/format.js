"use strict";
// Pure helpers, kept apart from extension.js so they can be tested without VS Code.
// Status bar layout follows https://code.visualstudio.com/api/ux-guidelines/status-bar

function compact(n) {
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(n);
}

/** compact() read aloud, for screen readers: 1.2M -> "1.2 million". */
function spoken(n) {
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(1) + " million";
  if (a >= 1e3) return (n / 1e3).toFixed(1) + " thousand";
  return String(n);
}

// Same rules as siftctx.pricing.money.
function money(usd) {
  if (usd < 0.01) return usd > 0 ? "<$0.01" : "$0.00";
  const opts = usd < 100 ? { minimumFractionDigits: 2, maximumFractionDigits: 2 } : { maximumFractionDigits: 0 };
  return "$" + usd.toLocaleString("en-US", opts);
}

/** Settings, checked: the port must be a real port (the URL is always 127.0.0.1)
 * and the refresh interval stays between 5 seconds and an hour. */
function readSettings(get) {
  const every = Number(get("refreshSeconds"));
  return {
    port: validPort(get("port")),
    every: Number.isFinite(every) ? Math.min(Math.max(5, every), 3600) : 15,
  };
}

function validPort(value) {
  const port = Number(value);
  return Number.isInteger(port) && port > 0 && port < 65536 ? port : 8787;
}

/** Always a URL on this computer, whatever the settings say. */
function localUrl(port, path) {
  return `http://127.0.0.1:${validPort(port)}${path}`;
}

// Tool names and account names come from elsewhere: escape them before they go into Markdown.
function md(text) {
  return String(text)
    .replace(/[\r\n]+/g, " ")
    .replace(/[\\`*_{}\[\]()#+\-.!|<>&~$"]/g, (c) => "\\" + c);
}

function clip(text, max) {
  const s = String(text);
  return s.length > max ? s.slice(0, max - 1) + "…" : s;
}

const BLOCKS = "▁▂▃▄▅▆▇█";

/** Hourly savings as a one-line chart. The server groups by whole UTC hours,
 * so start at the hour holding local midnight (as the dashboard does). */
function sparkline(series, since, nowSec) {
  const start = Math.floor(since / 3600) * 3600;
  const nowIndex = Math.floor((nowSec - start) / 3600);
  // A day can be 23 or 25 hours (daylight saving): never drop the current hour.
  const hours = Math.max(Math.ceil((since + 86400 - start) / 3600), nowIndex + 1);
  const per = new Array(hours).fill(0);
  for (const p of series || []) {
    const i = Math.floor((p.t - start) / 3600);
    if (i >= 0 && i < hours) per[i] += p.saved;
  }
  const max = Math.max(...per, 1);
  return per
    .map((v, i) => (i > nowIndex ? " " : v <= 0 ? "▁" : BLOCKS[Math.min(7, 1 + Math.floor((v / max) * 7))]))
    .join("");
}

// A plan usage-limit alert from the service, as one short line.
// MCP tool names are long ("mcp__claude-artifacts__create_from_type"): split them
// into [server, tool] so views can show "claude-artifacts · create_from_type".
function toolName(name) {
  const m = /^mcp__(.+?)__(.+)$/.exec(String(name || ""));
  return m ? [m[1], m[2]] : ["", String(name || "(unknown)")];
}

function shortTool(name) {
  const [server, tool] = toolName(name);
  return server ? `${server} · ${tool}` : tool;
}

function alertLine(a) {
  if (!a) return "";
  const win = String(a.window || "").trim();
  const name = win ? win.charAt(0).toUpperCase() + win.slice(1).toLowerCase() : "Usage";
  if (a.level === "limit") return `${name} limit reached`;
  const end = a.runs_out
    ? `, runs out about ${new Date(a.runs_out * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}`
    : "";
  return `${name} limit ${Math.round((a.used || 0) * 100)}% used${end}`;
}

// Muted text: VS Code keeps a <span> with a theme colour variable in hovers.
function muted(text) {
  return `<span style="color:var(--vscode-descriptionForeground);">${text}</span>`;
}

function header(state) {
  return [`| **Siftctx** | ${muted(state)} |`, "| :-- | --: |", ""];
}

function footer(needsSetup) {
  const links = [
    "[$(graph) Dashboard](command:siftctx.openDashboard)",
    "[$(refresh) Refresh](command:siftctx.refresh)",
    "[$(settings-gear) Settings](command:siftctx.openSettings)",
  ];
  if (needsSetup) links.push("[$(checklist) Setup](command:siftctx.showSetup)");
  return links.join(" · ");
}

const SETUP_LINK = "[$(checklist) Setup](command:siftctx.showSetup)";

/**
 * Status bar text and hover for a state:
 *   data            /siftctx/api/dashboard?range=today, or null when Siftctx didn't answer
 *   opts.installed  false when no siftctx command was found on this computer
 *   opts.needsSetup the setup checklist has something to do
 *   opts.now        seconds, for the hourly chart
 */
function describe(data, opts = {}) {
  const nowSec = opts.now === undefined ? Date.now() / 1000 : opts.now;
  if (!data) {
    if (opts.installed === false) {
      return {
        on: false,
        warn: false,
        text: "$(siftctx-logo) Siftctx",
        label: "Siftctx: not installed",
        command: "siftctx.showSetup",
        tooltip: [
          ...header("Not installed"),
          "Siftctx isn't installed on this computer.",
          "",
          `[$(terminal) Install](command:siftctx.installSiftctx) · ${SETUP_LINK}`,
        ].join("\n"),
      };
    }
    return {
      on: false,
      warn: false,
      text: "$(siftctx-logo) Siftctx",
      label: "Siftctx: not running",
      command: "siftctx.showSetup",
      tooltip: [
        ...header("Not running"),
        "Siftctx isn't answering on this computer.",
        "",
        `[$(play) Start](command:siftctx.startProxy) · ${SETUP_LINK}`,
      ].join("\n"),
    };
  }

  if (data.enabled === false) {
    return {
      on: true,
      warn: false,
      text: "$(siftctx-logo) Off",
      label: "Siftctx: turned off",
      tooltip: [
        ...header("Off"),
        "Requests go to the provider unchanged.",
        "",
        "[$(play) Turn on](command:siftctx.enable)",
      ].join("\n"),
    };
  }

  const s = data.summary || {};
  const m = data.money || {};
  const ses = data.session || {};
  const today = m.tokens_saved_today || 0;
  const alert = (data.alerts || [])[0];
  const lines = [...header("Running")];

  if (alert) {
    const who = clip(String(alert.account || "").replace(/["()\\\r\n]/g, ""), 60);
    lines.push(
      `$(warning) **${md(alertLine(alert))}** · [Switch account](command:siftctx.switchAccount "${who}")`,
      "",
    );
  }

  lines.push(`## ${compact(today)} tokens saved today`, "");
  const sub = [`≈ ${money(m.usd_today || 0)} today`];
  // Share of the tool results Siftctx compressed, not of everything sent.
  if (s.tool_tokens_before) sub.push(`${Math.round(Number(s.tool_percent_saved) || 0)}% smaller compressed tool output`);
  lines.push(today > 0 ? muted(sub.join(" · ")) : muted("Nothing compressed yet today"), "");

  if (today > 0) {
    lines.push("`" + sparkline(data.series, data.since, nowSec) + "`  ", muted("Today, by hour"), "");
  }

  lines.push(
    "| | |",
    "| :-- | --: |",
    `| This session | **${ses.since ? compact(ses.tokens_saved || 0) : "–"}** |`,
    `| All time | **${compact(m.tokens_saved || 0)}** |`,
    `| Results compressed today | **${(s.results_compressed || 0).toLocaleString("en-US")}** |`,
    `| Est. saved so far | **${money(m.usd || 0)}** |`,
    "",
  );

  const top = (data.by_tool || []).filter((t) => t.saved > 0 && t.before > 0).slice(0, 3);
  if (top.length) {
    lines.push(muted("Most saved today"), "", "| | |", "| :-- | --: |");
    for (const t of top) {
      lines.push(`| ${md(clip(shortTool(t.name), 32))} | −${Math.round((t.saved / t.before) * 100)}% |`);
    }
    lines.push("");
  }
  lines.push("---", "", footer(opts.needsSetup));

  const limit = alert && alert.level === "limit";
  return {
    on: true,
    warn: Boolean(limit),
    text: `${alert ? "$(warning)" : "$(siftctx-logo)"} ${compact(today)}`,
    label:
      `Siftctx: ${spoken(today)} tokens saved today` + (alert ? `. ${alertLine(alert)}` : ""),
    command: "siftctx.showView",
    tooltip: lines.join("\n"),
  };
}

/** True when version `a` is newer than `b`. Anything that isn't x.y.z is never newer. */
function newer(a, b) {
  const parts = (v) => (/^\d+\.\d+\.\d+$/.test(String(v)) ? String(v).split(".").map(Number) : null);
  const x = parts(a);
  const y = parts(b);
  if (!x || !y) return false;
  const i = x.findIndex((n, k) => n !== y[k]);
  return i >= 0 && x[i] > y[i];
}

/** The version waiting for a window reload, or null. `registry` is the text of the
 * editor's extensions.json: an update changes it at once, but an open window keeps
 * running the version it loaded. */
function waitingVersion(registry, id, running) {
  let list;
  try {
    list = JSON.parse(registry);
  } catch {
    return null; // missing, or being written right now: the next check reads it again
  }
  if (!Array.isArray(list)) return null;
  const mine = list.filter((e) => e && e.identifier && String(e.identifier.id).toLowerCase() === id);
  return mine.map((e) => e.version).find((v) => newer(v, running)) || null;
}

module.exports = {
  newer,
  waitingVersion,
  alertLine,
  clip,
  compact,
  spoken,
  money,
  md,
  muted,
  sparkline,
  shortTool,
  toolName,
  describe,
  readSettings,
  localUrl,
  validPort,
};
