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
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

class Api {
  constructor(getPort, fetchImpl = globalThis.fetch) {
    this.getPort = getPort;
    this.fetch = fetchImpl;
    this.token = null;
    this.tokenPort = null;
  }

  url(path) {
    return localUrl(this.getPort(), path);
  }

  async request(path, { method = "GET", body, auth = false, timeout = 5000 } = {}) {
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

  health() {
    return this.request("/siftctx/health", { timeout: 2000 });
  }
  doctor(network) {
    return this.request(`/siftctx/api/doctor${network ? "" : "?network=0"}`, { auth: true, timeout: 90000 });
  }
  integrations() {
    return this.request("/siftctx/api/integrations");
  }
  setIntegration(key, on) {
    return this.request("/siftctx/api/integrations", { method: "POST", body: { key, on }, auth: true, timeout: 120000 });
  }
  editors() {
    return this.request("/siftctx/api/editors");
  }
  setEditor(editor, on) {
    return this.request("/siftctx/api/editors", { method: "POST", body: { editor, on }, auth: true, timeout: 200000 });
  }
  settings() {
    return this.request("/siftctx/api/settings");
  }
  saveSettings(changes) {
    return this.request("/siftctx/api/settings", { method: "POST", body: changes, auth: true });
  }
  memories(q) {
    return this.request("/siftctx/api/memories?q=" + encodeURIComponent(q || ""));
  }
  sessions(q) {
    return this.request("/siftctx/api/sessions?q=" + encodeURIComponent(q || ""));
  }
  searchOriginals(q) {
    return this.request("/siftctx/api/originals?q=" + encodeURIComponent(q), { auth: true });
  }
  original(ref, q) {
    return this.request(
      `/siftctx/api/originals/${encodeURIComponent(ref)}?q=` + encodeURIComponent(q || ""),
      { auth: true },
    );
  }
  version(check) {
    return this.request(`/siftctx/api/version${check ? "?check=1" : ""}`, { timeout: check ? 15000 : 3000 });
  }
  update() {
    return this.request("/siftctx/api/update", { method: "POST", body: {}, auth: true });
  }
}

/** A stored-original ref as shown in "[siftctx ref=...]" headers. */
function validRef(ref) {
  const r = String(ref || "")
    .trim()
    .replace(/^ref=/, "")
    .replace(/^"|"$/g, "");
  return /^[A-Za-z0-9_-]{1,64}$/.test(r) ? r : null;
}

module.exports = { Api, ApiError, extractToken, validRef };
