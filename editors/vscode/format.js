"use strict";
// Pure helpers, kept apart from extension.js so they can be tested without VS Code.

function compact(n) {
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1) + "K";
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

// Tool names come from agent traffic: escape them before they go into Markdown.
function md(text) {
  return String(text)
    .replace(/[\r\n]+/g, " ")
    .replace(/[\\`*_{}\[\]()#+\-.!|<>&~$]/g, (c) => "\\" + c);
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

const LINKS =
  "[$(link-external) Open dashboard](command:siftctx.openDashboard)" +
  " · [$(refresh) Refresh](command:siftctx.refresh)" +
  " · [$(settings-gear) Settings](command:siftctx.openSettings)";

// A plan usage-limit alert from the service, as one line.
function alertLine(a) {
  if (!a) return "";
  const win = String(a.window || "").toLowerCase();
  return a.level === "limit"
    ? `${a.account}: ${win} limit reached`
    : `${a.account}: ${Math.round((a.used || 0) * 100)}% of the ${win} limit used`;
}
function alertShort(a) {
  return a.level === "limit" ? "limit reached" : `${Math.round((a.used || 0) * 100)}% of limit`;
}

/** Status bar text and a Copilot-style hover panel from /siftctx/api/dashboard?range=today. */
function describe(data, nowSec = Date.now() / 1000) {
  if (!data) {
    return {
      on: false,
      text: "$(circle-slash) siftctx off",
      tooltip: [
        "**Siftctx** · $(circle-slash) Not running",
        "",
        "Siftctx isn't answering on this computer. Start it with `siftctx service install` or `siftctx proxy`.",
        "",
        "[$(refresh) Try again](command:siftctx.refresh)",
      ].join("\n"),
    };
  }
  const s = data.summary || {};
  const m = data.money || {};
  const today = m.tokens_saved_today || 0;
  const alert = alertLine((data.alerts || [])[0]);
  const ses = data.session || {};
  const lines = [
    "**Siftctx** · $(pass-filled) Running",
    "",
    ...(alert ? [`$(warning) **${md(alert)}** · [Switch account](command:siftctx.openAccounts)`, ""] : []),
    "---",
    "",
    "Tokens saved today",
    "",
    `## ${compact(today)} tokens`,
    "",
    s.tool_tokens_before
      ? `${Number(s.tool_percent_saved) || 0}% less tool output · ${(s.requests || 0).toLocaleString("en-US")} requests`
      : "Nothing compressed yet today",
    "",
    "`" + sparkline(data.series, data.since, nowSec) + "`  ",
    "`00:00` … `12:00` … `24:00`",
    "",
    "---",
    "",
    "| This session (all agents) | All time | Results today |",
    "| :-- | :-- | :-- |",
    `| **${ses.since ? compact(ses.tokens_saved || 0) : "–"}** | **${compact(m.tokens_saved || 0)}** | **${(s.results_compressed || 0).toLocaleString("en-US")}** |`,
    "",
  ];
  const top = (data.by_tool || []).filter((t) => t.saved > 0).slice(0, 3);
  if (top.length) {
    lines.push("**Most saved today**", "", "| | |", "| :-- | --: |");
    for (const t of top) {
      const pct = t.before ? Math.round((t.saved / t.before) * 100) : 0;
      lines.push(`| ${md(t.name)} | ${compact(t.saved)} · ${pct}% smaller |`);
    }
    lines.push("");
  }
  lines.push(
    "---",
    "",
    `≈ ${money(m.usd_today || 0)} today · ${money(m.usd || 0)} so far (est. at API prices)`,
    "",
    LINKS,
  );
  return {
    on: true,
    warn: Boolean(alert),
    text: alert
      ? `$(warning) siftctx · ${compact(today)} saved · ${alertShort((data.alerts || [])[0])}`
      : `$(pulse) siftctx · ${compact(today)} tokens saved today`,
    tooltip: lines.join("\n"),
  };
}

module.exports = {
  alertLine,
  compact,
  money,
  md,
  sparkline,
  describe,
  readSettings,
  localUrl,
};
