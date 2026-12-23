"use strict";
// Talks to the local Siftctx service only (http://127.0.0.1:<port>). No VS Code
// imports, so it can be tested with a fake fetch.
//
// Changes need the dashboard's per-install token. The extension gets it the way a
// browser does, from the dashboard page (served only to this computer), keeps it in
// memory and never writes or logs it.
const { localUrl } = require("./format");

const TOKEN_RE = /const TOKEN = "([0-9a-fA-F]{16,128})"/;

function extractToken(html) {
  const m = TOKEN_RE.exec(String(html || ""));
  return m ? m[1] : null;
}

class ApiError extends Error {
  constructor(message, status, needs = null) {
    super(message);
    this.status = status;
    this.needs = needs; // the Siftctx version this needs, when it's too old
  }
}

// The first Siftctx version with each route. An older proxy forwards paths it
// doesn't know to a model provider (up to 0.5.x), so a route is only called once
// /siftctx/health says the proxy has it.
const NEW_API = "0.6.0"; // stored originals, doctor without network checks
const SINCE = {
  settings: "0.2.0",
  memories: "0.2.0",
  sessions: "0.3.0",
  integrations: "0.4.0",
  version: "0.4.0",
  editors: "0.5.0",
  accounts: "0.5.0",
  doctor: "0.5.0",
  update: "0.5.0",
  originals: NEW_API,
  quickDoctor: NEW_API,
};

function versionParts(v) {
  const m = /^(\d+)\.(\d+)(?:\.(\d+))?/.exec(String(v || ""));
  return m ? [Number(m[1]), Number(m[2]), Number(m[3] || 0)] : null;
}

/** a >= b for x.y.z versions; an unreadable `a` is never new enough. */
function atLeast(a, b) {
  const x = versionParts(a);
  const y = versionParts(b);
  if (!x || !y) return false;
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] > y[i];
  return true;
}

class Api {
  constructor(getPort, fetchImpl = globalThis.fetch) {
    this.getPort = getPort;
    this.fetch = fetchImpl;
    this.token = null;
    this.tokenPort = null;
    this.version = null; // the running proxy's, from /siftctx/health
    this.versionPort = null; // ...on this port: another port may run another version
  }

  setVersion(version) {
    this.version = version || null;
    this.versionPort = this.getPort();
  }

  supports(feature) {
    return this.versionPort === this.getPort() && atLeast(this.version, SINCE[feature]);
  }

  /** Throws (without contacting anything) when the proxy is too old for `feature`. */
  need(feature) {
    if (this.supports(feature)) return;
    const min = SINCE[feature];
    const have = this.version ? ` (this is ${this.version})` : "";
    throw new ApiError(`Needs Siftctx ${min} or newer${have}. Update with: siftctx update`, 0, min);
  }

  url(path) {
    return localUrl(this.getPort(), path);
  }

  async request(path, { method = "GET", body, auth = false, timeout = 5000, feature } = {}) {
    if (feature) {
      // A token-bearing call checks the version afresh (the proxy may have been
      // replaced since the last poll); any call does when the port changed.
      if (auth || this.versionPort !== this.getPort()) await this.health();
      this.need(feature);
    }
    const headers = {};
    if (body !== undefined) headers["content-type"] = "application/json";
    if (auth) headers["x-siftctx-token"] = await this.getToken();
    let res;
    try {
      res = await this.fetch(this.url(path), {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(timeout),
      });
    } catch {
      throw new ApiError("Siftctx isn't answering on this computer.", 0);
    }
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok) {
      if (res.status === 403 && auth) this.token = null; // the token changed: fetch it again next time
      const msg = data && typeof data.error === "string" ? data.error : `Siftctx answered ${res.status}.`;
      throw new ApiError(msg, res.status);
    }
    return data;
  }

  async getToken() {
    const port = this.getPort();
    if (this.token && this.tokenPort === port) return this.token;
    let html = "";
    try {
      const res = await this.fetch(this.url("/siftctx"), { signal: AbortSignal.timeout(5000) });
      html = res.ok ? await res.text() : "";
    } catch {
      throw new ApiError("Siftctx isn't answering on this computer.", 0);
    }
    const token = extractToken(html);
    if (!token) throw new ApiError("Couldn't get access to Siftctx's settings. Update Siftctx and try again.", 0);
    this.token = token;
    this.tokenPort = port;
    return token;
  }

  /** null when Siftctx doesn't answer. */
  async dashboard() {
    try {
      return await this.request("/siftctx/api/dashboard?range=today", { timeout: 3000 });
    } catch {
      return null;
    }
  }

  /** Also records the proxy's version, which decides what else may be called. */
  async health() {
    try {
      const h = await this.request("/siftctx/health", { timeout: 2000 });
      this.setVersion(h && h.version);
      return h;
    } catch (err) {
      this.setVersion(null);
      throw err;
    }
  }
  /** Without network checks (0.6.0+), or the full check that also contacts the providers. */
  doctor(network) {
    if (network) return this.request("/siftctx/api/doctor", { auth: true, timeout: 90000, feature: "doctor" });
    return this.request("/siftctx/api/doctor?network=0", { auth: true, timeout: 90000, feature: "quickDoctor" });
  }
  integrations() {
    return this.request("/siftctx/api/integrations", { feature: "integrations" });
  }
  setIntegration(key, on) {
    return this.request("/siftctx/api/integrations", {
      method: "POST", body: { key, on }, auth: true, timeout: 120000, feature: "integrations",
    });
  }
  accounts() {
    return this.request("/siftctx/api/accounts", { feature: "accounts" });
  }
  editors() {
    return this.request("/siftctx/api/editors", { feature: "editors" });
  }
  setEditor(editor, on) {
    return this.request("/siftctx/api/editors", {
      method: "POST", body: { editor, on }, auth: true, timeout: 200000, feature: "editors",
    });
  }
  settings() {
    return this.request("/siftctx/api/settings", { feature: "settings" });
  }
  saveSettings(changes) {
    return this.request("/siftctx/api/settings", { method: "POST", body: changes, auth: true, feature: "settings" });
  }
  memories(q) {
    return this.request("/siftctx/api/memories?q=" + encodeURIComponent(q || ""), { feature: "memories" });
  }
  sessions(q) {
    return this.request("/siftctx/api/sessions?q=" + encodeURIComponent(q || ""), { feature: "sessions" });
  }
  searchOriginals(q) {
    return this.request("/siftctx/api/originals?q=" + encodeURIComponent(q), { auth: true, feature: "originals" });
  }
  original(ref, q, offset = 0) {
    return this.request(
      `/siftctx/api/originals/${encodeURIComponent(ref)}?q=${encodeURIComponent(q || "")}&offset=${offset}`,
      { auth: true, feature: "originals", timeout: 30000 },
    );
  }
  /** A whole original, page by page, up to `cap` characters. */
  async fullOriginal(ref, cap = MAX_ORIGINAL) {
    let first = await this.original(ref, "", 0);
    if (!first.found) return first;
    let text = first.text;
    let end = first.end;
    while (end < first.total && text.length < cap) {
      const page = await this.original(ref, "", end);
      if (!page.text || page.end <= end) break;
      text += page.text;
      end = page.end;
    }
    if (text.length > cap) {
      text = text.slice(0, cap);
      end = cap;
    }
    if (end < first.total) {
      const mb = (cap / 1e6).toFixed(0);
      text += `\n\n(truncated at ${mb} MB: ${end.toLocaleString("en-US")} of ${first.total.toLocaleString("en-US")} characters shown. Search it with a query instead.)`;
    }
    return { ...first, text, end };
  }
  updateInfo(check) {
    return this.request(`/siftctx/api/version${check ? "?check=1" : ""}`, { timeout: check ? 15000 : 3000, feature: "version" });
  }
  update() {
    return this.request("/siftctx/api/update", { method: "POST", body: {}, auth: true, feature: "update" });
  }
}

const MAX_ORIGINAL = 2000000; // characters; about 2 MB of text

/** A stored-original ref as shown in "[siftctx ref=...]" headers. */
function validRef(ref) {
  const r = String(ref || "")
    .trim()
    .replace(/^ref=/, "")
    .replace(/^"|"$/g, "");
  return /^[A-Za-z0-9_-]{1,64}$/.test(r) ? r : null;
}

module.exports = { Api, ApiError, NEW_API, SINCE, atLeast, extractToken, validRef, MAX_ORIGINAL };
