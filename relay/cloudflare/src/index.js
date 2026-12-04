// Fused Relay for Cloudflare Workers (free plan, no card, free *.workers.dev address).
// Same protocol as relay/fused_relay.py (docs/fused_link_protocol.md):
//  - printers and phones connect with WebSocket and prove their Ed25519 key by signing a nonce
//  - a printer ID is bound to the first key that used it
//  - each printer allows at most 3 phones (its ACL); everything else is end-to-end encrypted
//  - optional Firebase push (secret FCM_SERVICE_ACCOUNT) for phones whose app is closed
// The Fused app (../../app) is served from the same address as static assets.

const MAX_DEVICES = 3;
const MAX_MSG = 1_000_000;
const RATE = 100; // messages per second per socket

export default {
  async fetch(req, env) {
    if (req.headers.get("Upgrade")?.toLowerCase() === "websocket") {
      const id = env.HUB.idFromName("hub-" + (env.SHARD || "0"));
      return env.HUB.get(id).fetch(req);
    }
    const url = new URL(req.url);
    if (url.pathname === "/firebase-config.js") {           // FusedCloud accounts: Firebase web settings from the FIREBASE_WEB_CONFIG secret
      let cfg = "null";
      try { if (env.FIREBASE_WEB_CONFIG) cfg = JSON.stringify(JSON.parse(env.FIREBASE_WEB_CONFIG)); } catch (e) {}
      return new Response("window.FUSED_FB = " + cfg + ";\n", { headers: { "Content-Type": "text/javascript", "Cache-Control": "no-cache" } });
    }
    const res = await env.ASSETS.fetch(req);
    const h = new Headers(res.headers);
    h.set("X-Content-Type-Options", "nosniff");
    h.set("Referrer-Policy", "no-referrer");
    h.set("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob: http: https:; media-src 'self' data: blob: http: https:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline' https://apis.google.com; frame-src https://*.firebaseapp.com https://accounts.google.com https://github.com; connect-src 'self' wss: ws: https://raw.githubusercontent.com https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://firestore.googleapis.com https://www.googleapis.com https://*.googleusercontent.com https://avatars.githubusercontent.com");
    return new Response(res.body, { status: res.status, headers: h });
  },
};

const b64d = (s) => {
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
};
const b64e = (u) => btoa(String.fromCharCode(...u)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

async function verify(pub, msg, sig) {
  try {
    const k = await crypto.subtle.importKey("raw", b64d(pub), { name: "Ed25519" }, false, ["verify"]);
    return await crypto.subtle.verify({ name: "Ed25519" }, k, b64d(sig), new TextEncoder().encode(msg));
  } catch (e) {
    return false;
  }
}

export class Hub {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.sql = state.storage.sql;
    this.sql.exec("create table if not exists printers(id text primary key, key text, acl text, seen integer)");
    this.sql.exec("create table if not exists tokens(dev text primary key, token text, seen integer)");
    this.pairing = new Map(); // dev -> [printer id, time]
    this.rate = new Map();    // ws -> {tokens, t}
  }

  // ---------------------------------------------------------- registry
  row(pid) {
    const r = this.sql.exec("select key, acl from printers where id=?", pid).toArray();
    return r[0] || null;
  }
  acl(pid) {
    const r = this.row(pid);
    try { return r && r.acl ? JSON.parse(r.acl) : []; } catch (e) { return []; }
  }
  send(ws, m) { try { ws.send(JSON.stringify(m)); } catch (e) {} }
  ok(ws) {
    const now = Date.now() / 1000;
    let s = this.rate.get(ws);
    if (!s) { s = { tokens: RATE, t: now }; this.rate.set(ws, s); }
    s.tokens = Math.min(RATE, s.tokens + (now - s.t) * RATE); s.t = now;
    if (s.tokens < 1) return false;
    s.tokens -= 1; return true;
  }

  // ---------------------------------------------------------- connect
  async fetch(req) {
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    const nonce = b64e(crypto.getRandomValues(new Uint8Array(24)));
    this.state.acceptWebSocket(server);
    server.serializeAttachment({ stage: "auth", nonce });
    server.send(JSON.stringify({ t: "challenge", nonce }));
    return new Response(null, { status: 101, webSocket: client });
  }

  async webSocketMessage(ws, raw) {
    if (typeof raw !== "string" || raw.length > MAX_MSG || !this.ok(ws)) return;
    let m; try { m = JSON.parse(raw); } catch (e) { return; }
    const a = ws.deserializeAttachment() || {};
    if (a.stage === "auth") return this.hello(ws, a, m);
    if (a.role === "printer") return this.fromPrinter(ws, a.id, m);
    if (a.role === "phone") return this.fromPhone(ws, a.key, m);
  }

  async hello(ws, a, h) {
    const key = String(h.key || "");
    if (!(await verify(key, a.nonce, String(h.sig || "")))) { this.send(ws, { t: "error", code: "auth" }); return ws.close(4001, "auth"); }
    if (h.role === "printer") {
      const pid = String(h.id || "").slice(0, 32);
      const r = this.row(pid);
      if (r && r.key !== key) { this.send(ws, { t: "error", code: "id_taken" }); return ws.close(4003, "id_taken"); }
      if (!r) this.sql.exec("insert into printers values(?,?,?,?)", pid, key, "[]", Math.floor(Date.now() / 1000));
      else this.sql.exec("update printers set seen=? where id=?", Math.floor(Date.now() / 1000), pid);
      const old = this.printer(pid);
      if (old && old !== ws) try { old.close(4000, "replaced"); } catch (e) {}
      ws.serializeAttachment({ stage: "ok", role: "printer", id: pid });
      this.send(ws, { t: "ready" });
      for (const d of this.acl(pid)) for (const p of this.phones(d)) this.send(p, { t: "presence", printer: pid, online: true });
    } else {
      ws.serializeAttachment({ stage: "ok", role: "phone", key });
      this.send(ws, { t: "ready" });
    }
  }

  // sockets keep their role in the attachment (survives hibernation); one hub scans them
  printer(pid) {
    for (const w of this.state.getWebSockets()) { const a = w.deserializeAttachment(); if (a && a.role === "printer" && a.id === pid) return w; }
    return null;
  }
  phones(dev) {
    const out = [];
    for (const w of this.state.getWebSockets()) { const a = w.deserializeAttachment(); if (a && a.role === "phone" && a.key === dev) out.push(w); }
    return out;
  }

  async fromPrinter(ws, pid, m) {
    if (m.t === "acl") {
      const devs = (m.devs || []).map(String).slice(0, MAX_DEVICES);
      this.sql.exec("update printers set acl=? where id=?", JSON.stringify(devs), pid);
    } else if (m.t === "send") {
      const to = String(m.to || ""), pend = this.pairing.get(to);
      if (this.acl(pid).includes(to) || (pend && pend[0] === pid && Date.now() - pend[1] < 120000)) {
        for (const p of this.phones(to)) this.send(p, { t: "from", printer: pid, body: m.body });
        if ((m.body || {}).kind === "pair_result") this.pairing.delete(to);
      }
    } else if (m.t === "push") {
      const allowed = this.acl(pid);
      for (const it of (m.items || []).slice(0, MAX_DEVICES)) {
        if (!allowed.includes(it.dev) || this.phones(it.dev).length) continue;
        await this.push(it.dev, pid, String(it.data || ""), !!m.high, m.title ? String(m.title).slice(0, 120) : "", String(m.body || "").slice(0, 200));
      }
    }
  }

  async fromPhone(ws, dev, m) {
    if (m.t === "send") {
      const pid = String(m.to || ""), body = m.body || {};
      if (body.kind === "pair") this.pairing.set(dev, [pid, Date.now()]);
      else if (!this.acl(pid).includes(dev)) return this.send(ws, { t: "error", printer: pid, code: "not_paired" });
      const pw = this.printer(pid);
      if (!pw) return this.send(ws, { t: "error", printer: pid, code: "offline" });
      this.send(pw, { t: "from", dev, body });
    } else if (m.t === "push_token") {
      this.sql.exec("insert or replace into tokens values(?,?,?)", dev, String(m.token || "").slice(0, 4096), Math.floor(Date.now() / 1000));
    } else if (m.t === "presence") {
      for (const pid of (m.printers || []).slice(0, 50)) this.send(ws, { t: "presence", printer: pid, online: !!this.printer(pid) && this.acl(pid).includes(dev) });
    }
  }

  async webSocketClose(ws) { this.closed(ws); }
  async webSocketError(ws) { this.closed(ws); }
  closed(ws) {
    this.rate.delete(ws);
    const a = ws.deserializeAttachment() || {};
    if (a.role === "printer" && !this.printer(a.id))
      for (const d of this.acl(a.id)) for (const p of this.phones(d)) this.send(p, { t: "presence", printer: a.id, online: false });
  }

  // ---------------------------------------------------------- Firebase push (optional)
  async push(dev, pid, data, high, title = "", body = "") {
    if (!this.env.FCM_SERVICE_ACCOUNT) return;
    const r = this.sql.exec("select token from tokens where dev=?", dev).toArray()[0];
    if (!r || !r.token) return;
    try {
      const sa = JSON.parse(this.env.FCM_SERVICE_ACCOUNT);
      const token = await this.fcmToken(sa);
      const res = await fetch(`https://fcm.googleapis.com/v1/projects/${sa.project_id}/messages:send`, {
        method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
        body: JSON.stringify({ message: { token: r.token, data: { printer: pid, box: data },
          ...(title ? { notification: { title, body: body || " " } } : {}),
          android: { priority: high ? "high" : "normal", ...(title ? { notification: { channel_id: high ? "alerts" : "prints", tag: pid, sound: "default" } } : {}) },
          apns: { headers: { "apns-priority": high ? "10" : "5" }, payload: { aps: title ? { sound: "default" } : { "content-available": 1 } } } } }),
      });
      if (res.status === 404 || res.status === 400) this.sql.exec("delete from tokens where dev=?", dev);   // app uninstalled
    } catch (e) {}
  }
  async fcmToken(sa) {
    if (this.fcm && this.fcm.exp > Date.now() + 60000) return this.fcm.token;
    const now = Math.floor(Date.now() / 1000), enc = (o) => b64e(new TextEncoder().encode(JSON.stringify(o)));
    const unsigned = enc({ alg: "RS256", typ: "JWT" }) + "." + enc({ iss: sa.client_email, scope: "https://www.googleapis.com/auth/firebase.messaging", aud: "https://oauth2.googleapis.com/token", iat: now, exp: now + 3600 });
    const pem = sa.private_key.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
    const key = await crypto.subtle.importKey("pkcs8", Uint8Array.from(atob(pem), (c) => c.charCodeAt(0)), { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
    const sig = new Uint8Array(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(unsigned)));
    const res = await fetch("https://oauth2.googleapis.com/token", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion=" + unsigned + "." + b64e(sig) });
    const j = await res.json();
    this.fcm = { token: j.access_token, exp: Date.now() + (j.expires_in || 3600) * 1000 };
    return this.fcm.token;
  }
}
