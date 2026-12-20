// Talking to the FlipDesk server. Inside the Windows and Android apps every
// request goes through the native shell (no CORS, mixed-content or
// self-signed-certificate trouble, and certificates can be trusted on first
// use). In a plain browser (development) it falls back to fetch().

export class ApiError extends Error {
  constructor(kind, message, status = 0, extra = {}) {
    super(message);
    this.kind = kind; // offline | auth | http | cert | gone
    this.status = status;
    Object.assign(this, extra);
  }
}

// ------------------------------------------------------------------ native host
const pending = new Map();
let seq = 0;
window.__fdResolve = (id, json) => {
  const p = pending.get(id);
  if (p) { pending.delete(id); p(typeof json === "string" ? JSON.parse(json) : json); }
};

function detect() {
  if (window.FlipDeskAndroid) {
    const A = window.FlipDeskAndroid;
    return {
      platform: "android",
      http: (r) => new Promise((res) => { const id = `r${++seq}`; pending.set(id, res); A.http(id, JSON.stringify(r)); }),
      info: async () => JSON.parse(A.info()),
      trust: async (host, fp) => A.trust(host, fp),
      openExternal: async (url) => A.openExternal(url),
    };
  }
  if (typeof window.fdHttp === "function") {
    return {
      platform: "windows",
      http: async (r) => JSON.parse(await window.fdHttp(JSON.stringify(r))),
      info: async () => JSON.parse(await window.fdInfo()),
      trust: async (host, fp) => window.fdTrust(host, fp),
      openExternal: async (url) => window.fdOpenExternal(url),
    };
  }
  return {
    platform: "browser",
    http: browserHttp,
    info: async () => ({ platform: "browser", app_version: "dev", device_name: navigator.platform || "Browser" }),
    trust: async () => false,
    openExternal: async (url) => { window.open(url, "_blank", "noopener"); },
  };
}

async function browserHttp(r) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), r.timeout_ms || 30000);
  try {
    let body;
    if (r.body_b64) body = b64ToBytes(r.body_b64);
    else if (r.body !== undefined) body = r.body;
    const resp = await fetch(r.url, { method: r.method, headers: r.headers || {}, body, signal: ctl.signal });
    const out = { status: resp.status, headers: { "content-type": resp.headers.get("content-type") || "" } };
    if (r.response === "base64") out.body_b64 = bytesToB64(new Uint8Array(await resp.arrayBuffer()));
    else out.body = await resp.text();
    return out;
  } catch (e) {
    return { status: 0, error: e.name === "AbortError" ? "timed out" : String(e.message || e) };
  } finally {
    clearTimeout(t);
  }
}

export const host = detect();

// ------------------------------------------------------------------ base64 helpers
export function bytesToB64(bytes) {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

export function b64ToBytes(b64) {
  const s = atob(b64);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

// ------------------------------------------------------------------ client
export function normalizeServer(input) {
  let s = String(input || "").trim();
  if (!s) return "";
  if (!/^https?:\/\//i.test(s)) s = (/^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(s) ? "http://" : "https://") + s;
  return s.replace(/\/+$/, "");
}

export class Api {
  constructor(server, token) {
    this.server = normalizeServer(server);
    this.token = token || "";
  }

  async raw(method, path, { json, bodyB64, contentType, response = "text", timeout = 30000, auth = true } = {}) {
    const headers = { Accept: "application/json" };
    if (auth && this.token) headers.Authorization = `Bearer ${this.token}`;
    const req = { method, url: this.server + path, headers, timeout_ms: timeout, response };
    if (json !== undefined) { headers["Content-Type"] = "application/json"; req.body = JSON.stringify(json); }
    if (bodyB64) { headers["Content-Type"] = contentType; req.body_b64 = bodyB64; }
    const r = await host.http(req);
    if (r.cert && r.cert.untrusted) {
      throw new ApiError("cert", "The server's certificate isn't trusted.", 0, { fingerprint: r.cert.fingerprint, host: r.cert.host });
    }
    if (!r.status) throw new ApiError("offline", r.error || "Can't reach the server");
    return r;
  }

  async call(method, path, opts = {}) {
    const r = await this.raw(method, path, opts);
    let data = null;
    if (r.body && (r.headers?.["content-type"] || "").includes("json")) {
      try { data = JSON.parse(r.body); } catch { data = null; }
    }
    if (r.status >= 200 && r.status < 300) return data ?? {};
    const msg = (data && (data.error || data.detail)) || `Server error ${r.status}`;
    if (r.status === 401) throw new ApiError("auth", msg, 401);
    if (r.status === 410) throw new ApiError("gone", msg, 410);
    if (r.status >= 500 || r.status === 502 || r.status === 503 || r.status === 504) throw new ApiError("offline", msg, r.status);
    throw new ApiError("http", msg, r.status);
  }

  get(path, opts) { return this.call("GET", path, opts); }
  post(path, json, opts = {}) { return this.call("POST", path, { ...opts, json }); }

  async upload(path, fileName, type, b64) {
    const boundary = "----flipdesk" + Math.random().toString(16).slice(2);
    const enc = new TextEncoder();
    const head = enc.encode(`--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="${fileName.replace(/"/g, "")}"\r\nContent-Type: ${type || "application/octet-stream"}\r\n\r\n`);
    const tail = enc.encode(`\r\n--${boundary}--\r\n`);
    const data = b64ToBytes(b64);
    const all = new Uint8Array(head.length + data.length + tail.length);
    all.set(head, 0); all.set(data, head.length); all.set(tail, head.length + data.length);
    return this.call("PUT", path, { bodyB64: bytesToB64(all), contentType: `multipart/form-data; boundary=${boundary}`, timeout: 120000 });
  }

  async fileDataUrl(path) {
    const r = await this.raw("GET", path, { response: "base64", timeout: 60000 });
    if (r.status !== 200) throw new ApiError(r.status === 401 ? "auth" : "http", `File error ${r.status}`, r.status);
    return `data:${(r.headers?.["content-type"] || "image/jpeg").split(";")[0]};base64,${r.body_b64}`;
  }
}
