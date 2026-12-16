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

/** Status bar text, tooltip lines and state from /siftctx/api/status (or null when off). */
function describe(data) {
  if (!data) {
    return {
      on: false,
      text: "$(circle-slash) siftctx off",
      lines: [
        "Siftctx isn't running on this computer.",
        "Start it with `siftctx service install` or `siftctx proxy`.",
      ],
    };
  }
  const t = data.today || {};
  const m = data.money || {};
  let saved = compact(t.tokens_saved || 0) + " tokens";
  if ((t.usd_saved || 0) >= 0.005) saved += " (" + money(t.usd_saved) + ")";
  const lines = [
    "**Saved today:** " + saved,
    "**Saved so far:** " + money(m.usd || 0) + " (est. at API prices)",
  ];
  if (m.month_estimate != null) lines.push("**At this rate:** ≈" + money(m.month_estimate) + " a month");
  lines.push("Siftctx " + (data.version || "") + " · click to open the dashboard");
  return { on: true, text: "$(pulse) siftctx · saved " + saved + " today", lines };
}

module.exports = { compact, money, describe, readSettings, localUrl };
