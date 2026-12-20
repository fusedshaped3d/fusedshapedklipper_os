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

// Where the relay hub lives. Every camera frame passes through it, so it should sit near the printers and phones:
// "apac" (Asia-Pacific, default: India, Singapore ...), "weur", "eeur", "enam", "wnam", "sam", "oc", "afr", "me".
// Set RELAY_REGION in wrangler.toml [vars] to change it. A new region starts a fresh hub; printers re-send who is
// paired as soon as they connect and phones re-send their push tokens, so nothing needs pairing again.
const hub = (env) => {
  const region = env.RELAY_REGION || "apac";
  return env.HUB.get(env.HUB.idFromName("hub-" + (env.SHARD || "0") + "-" + region), { locationHint: region });
};

export default {
  async fetch(req, env) {
    if (req.headers.get("Upgrade")?.toLowerCase() === "websocket") {
      return hub(env).fetch(req);
    }
    const url = new URL(req.url);
    if (url.pathname.startsWith("/auth/")) return env.HUB.get(env.HUB.idFromName("auth")).fetch(req);
    if (url.pathname === "/health") {                      // is the relay up, and how busy: for the app and for you
      return hub(env).fetch(req);
    }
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
    // routing tables in memory: every camera frame used to read the database and scan every socket.
    // Rebuilt from the sockets' attachments after the object wakes from hibernation.
    this.aclC = new Map();    // printer id -> [phone keys]
    this.pws = null;          // printer id -> ws
    this.dws = null;          // phone key -> Set(ws)
  }

  // ---------------------------------------------------------- registry
  row(pid) {
    const r = this.sql.exec("select key, acl from printers where id=?", pid).toArray();
    return r[0] || null;
  }
  acl(pid) {
    const c = this.aclC.get(pid);
    if (c) return c;
    const r = this.row(pid);
    let a = [];
    try { a = r && r.acl ? JSON.parse(r.acl) : []; } catch (e) {}
    this.aclC.set(pid, a);
    return a;
  }
  index() {
    if (this.pws) return;
    this.pws = new Map(); this.dws = new Map();
    for (const w of this.state.getWebSockets()) this.track(w);
  }
  track(w) {
    const a = w.deserializeAttachment() || {};
    if (a.role === "printer") this.pws.set(a.id, w);
    else if (a.role === "phone") { if (!this.dws.has(a.key)) this.dws.set(a.key, new Set()); this.dws.get(a.key).add(w); }
  }
  untrack(w) {
    if (!this.pws) return;
    const a = w.deserializeAttachment() || {};
    if (a.role === "printer" && this.pws.get(a.id) === w) this.pws.delete(a.id);
    else if (a.role === "phone" && this.dws.has(a.key)) { this.dws.get(a.key).delete(w); if (!this.dws.get(a.key).size) this.dws.delete(a.key); }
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
    const url = new URL(req.url);
    if (url.pathname.startsWith("/auth/")) return this.auth(req, url);
    if (url.pathname === "/health") {
      this.index();
      return new Response(JSON.stringify({ ok: true, printers_online: this.pws.size, phones_online: this.dws.size, time: Date.now() }),
        { headers: { "Content-Type": "application/json", "Cache-Control": "no-store", "Access-Control-Allow-Origin": "*" } });
    }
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
      if (old && old !== ws) { this.untrack(old); try { old.close(4000, "replaced"); } catch (e) {} }
      ws.serializeAttachment({ stage: "ok", role: "printer", id: pid });
      this.index(); this.track(ws);
      this.send(ws, { t: "ready" });
      for (const d of this.acl(pid)) for (const p of this.phones(d)) this.send(p, { t: "presence", printer: pid, online: true });
    } else {
      ws.serializeAttachment({ stage: "ok", role: "phone", key });
      this.index(); this.track(ws);
      this.send(ws, { t: "ready" });
    }
  }

  // sockets keep their role in the attachment (survives hibernation); one hub scans them
  printer(pid) { this.index(); return this.pws.get(pid) || null; }
  phones(dev) { this.index(); const s = this.dws.get(dev); return s ? [...s] : []; }

  async fromPrinter(ws, pid, m) {
    if (m.t === "acl") {
      const devs = (m.devs || []).map(String).slice(0, MAX_DEVICES);
      this.sql.exec("update printers set acl=? where id=?", JSON.stringify(devs), pid);
      this.aclC.set(pid, devs);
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
        await this.push(it.dev, pid, String(it.data || ""), !!m.high, m.title ? String(m.title).slice(0, 120) : "", String(m.body || "").slice(0, 200),
          String(m.tag || "").replace(/[^\w.-]/g, "").slice(0, 40), !!m.quiet);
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
    this.untrack(ws);
    const a = ws.deserializeAttachment() || {};
    if (a.role === "printer" && !this.printer(a.id))
      for (const d of this.acl(a.id)) for (const p of this.phones(d)) this.send(p, { t: "presence", printer: a.id, online: false });
  }

  // ---------------------------------------------------------- Firebase push (optional)
  async push(dev, pid, data, high, title = "", body = "", tag = "", quiet = false) {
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
          // lock screen: full text (visibility PUBLIC); progress quietly replaces itself (same tag, silent channel)
          android: { priority: high ? "high" : "normal", ...(title ? { notification: { channel_id: high ? "alerts" : quiet ? "progress" : "prints",
            tag: pid + (tag ? ":" + tag : ""), visibility: "PUBLIC", ...(quiet ? {} : { sound: "default" }) } } : {}) },
          apns: { headers: { "apns-priority": high ? "10" : "5" }, payload: { aps: title ? { sound: "default" } : { "content-available": 1 } } } } }),
      });
      if (res.status === 404 || res.status === 400) this.sql.exec("delete from tokens where dev=?", dev);   // app uninstalled
    } catch (e) {}
  }
  async fcmToken(sa) { return this.gToken(sa, "https://www.googleapis.com/auth/firebase.messaging"); }
  async saJwt(sa, claims) {
    const enc = (o) => b64e(new TextEncoder().encode(JSON.stringify(o)));
    const unsigned = enc({ alg: "RS256", typ: "JWT" }) + "." + enc(claims);
    const pem = sa.private_key.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
    const key = await crypto.subtle.importKey("pkcs8", Uint8Array.from(atob(pem), (c) => c.charCodeAt(0)), { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
    const sig = new Uint8Array(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(unsigned)));
    return unsigned + "." + b64e(sig);
  }
  async gToken(sa, scope) {
    this.gt = this.gt || {};
    const c = this.gt[scope];
    if (c && c.exp > Date.now() + 60000) return c.token;
    const now = Math.floor(Date.now() / 1000);
    const a = await this.saJwt(sa, { iss: sa.client_email, scope, aud: "https://oauth2.googleapis.com/token", iat: now, exp: now + 3600 });
    const res = await fetch("https://oauth2.googleapis.com/token", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion=" + a });
    const j = await res.json();
    if (!j.access_token) throw new Error("Google sign-in for the relay failed: " + (j.error_description || j.error || res.status));
    this.gt[scope] = { token: j.access_token, exp: Date.now() + (j.expires_in || 3600) * 1000 };
    return j.access_token;
  }

  // ---------------------------------------------------------- FusedCloud accounts: 6-digit email codes
  // POST /auth/send   {purpose:"register", email}            or {purpose:"login", idToken}  (after the password was checked)
  // POST /auth/verify {email, code, password?, username?}  -> {token}  (Firebase custom token; the app signs in with it)
  async auth(req, url) {
    const H = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Content-Type": "application/json", "Cache-Control": "no-store" };
    const out = (o, s = 200) => new Response(JSON.stringify(o), { status: s, headers: H });
    if (req.method === "OPTIONS") return new Response(null, { headers: H });
    if (req.method !== "POST") return out({ error: "POST only" }, 405);
    const env = this.env;
    if (!env.FCM_SERVICE_ACCOUNT) return out({ error: "Accounts are not set up on the relay yet (FCM_SERVICE_ACCOUNT, docs/accounts.md)" }, 503);
    let b, sa;
    try { b = await req.json(); sa = JSON.parse(env.FCM_SERVICE_ACCOUNT); } catch (e) { return out({ error: "bad request" }, 400); }
    this.sql.exec("create table if not exists otp(email text primary key, h text, exp integer, tries integer, last integer, n integer, win integer, purpose text, uid text)");
    const now = Date.now(), pid = sa.project_id, IT = "https://identitytoolkit.googleapis.com/v1";
    const admin = async (path, body) => {
      const t = await this.gToken(sa, "https://www.googleapis.com/auth/identitytoolkit");
      const r = await fetch(`${IT}/projects/${pid}/${path}`, { method: "POST", headers: { Authorization: "Bearer " + t, "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const j = await r.json(); if (!r.ok) throw new Error((j.error && j.error.message) || "Firebase error " + r.status); return j;
    };
    const hash = async (email, code) => b64e(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(email + ":" + code + ":" + sa.private_key_id))));
    const emailOk = (e) => typeof e === "string" && e.length <= 120 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e);
    const op = url.pathname.slice(6);
    try {
      if (op === "exists") {                               // lets the app tell a new user to register first
        const email = String(b.email || "").trim().toLowerCase();
        if (!emailOk(email)) return out({ error: "That email address looks wrong" }, 400);
        const k = "x:" + (req.headers.get("CF-Connecting-IP") || "ip"), rr = this.sql.exec("select * from otp where email=?", k).toArray()[0];
        const win = rr && now - rr.win < 600000 ? rr.win : now, n = rr && rr.win === win ? rr.n + 1 : 1;
        this.sql.exec("insert or replace into otp(email,h,exp,tries,last,n,win,purpose,uid) values(?,?,?,?,?,?,?,?,?)", k, "", 0, 0, now, n, win, "exists", "");
        if (n > 30) return out({ error: "Too many checks. Wait a few minutes." }, 429);
        const ex = await admin("accounts:lookup", { email: [email] });
        const u = ex.users && ex.users[0];
        return out({ exists: !!u, providers: u ? (u.providerUserInfo || []).map((p) => p.providerId) : [] });
      }
      if (op === "send") {
        let email, uid = "";
        if (b.purpose === "login") {                       // the password was already checked by Firebase on the phone
          let u = null;
          try { const j = await admin("accounts:lookup", { idToken: String(b.idToken || "") }); u = j.users && j.users[0]; } catch (e) { u = null; }
          if (!u) return out({ error: "Sign in again" }, 401);
          email = String(u.email || "").toLowerCase(); uid = u.localId;
        } else if (b.purpose === "register") {
          email = String(b.email || "").trim().toLowerCase();
          if (!emailOk(email)) return out({ error: "That email address looks wrong" }, 400);
          const ex = await admin("accounts:lookup", { email: [email] });
          if (ex.users && ex.users.length) return out({ error: "An account with this email already exists. Sign in instead." }, 409);
        } else return out({ error: "bad purpose" }, 400);
        if (!env.RESEND_API_KEY) return out({ error: "Email codes are not set up on the relay yet (RESEND_API_KEY, docs/accounts.md)" }, 503);
        const row = this.sql.exec("select * from otp where email=?", email).toArray()[0];
        if (row && now - row.last < 45000) return out({ error: "Wait a moment before asking for another code" }, 429);
        const win = row && now - row.win < 3600000 ? row.win : now, n = row && row.win === win ? row.n + 1 : 1;
        if (n > 6) return out({ error: "Too many codes. Try again in an hour." }, 429);
        const code = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1000000).padStart(6, "0");
        this.sql.exec("insert or replace into otp(email,h,exp,tries,last,n,win,purpose,uid) values(?,?,?,?,?,?,?,?,?)",
          email, await hash(email, code), now + 10 * 60000, 0, now, n, win, b.purpose, uid);
        const html = `<div style="font-family:system-ui,sans-serif;max-width:420px;margin:auto;padding:24px"><h2 style="margin:0 0 8px">FusedCloud</h2><p>Your ${b.purpose === "register" ? "sign-up" : "sign-in"} code is</p><p style="font-size:34px;font-weight:800;letter-spacing:8px;margin:12px 0">${code}</p><p style="color:#666">It works for 10 minutes. If you didn't ask for it, ignore this email.</p></div>`;
        const r = await fetch("https://api.resend.com/emails", { method: "POST", headers: { Authorization: "Bearer " + env.RESEND_API_KEY, "Content-Type": "application/json" },
          body: JSON.stringify({ from: env.OTP_FROM || "FusedCloud <onboarding@resend.dev>", to: [email], subject: `${code} is your FusedCloud code`, html, text: `Your FusedCloud code is ${code}. It works for 10 minutes.` }) });
        if (!r.ok) { this.sql.exec("delete from otp where email=?", email); return out({ error: "Could not send the email (" + r.status + ")" }, 502); }
        return out({ ok: true, email });
      }
      if (op === "verify") {
        const email = String(b.email || "").trim().toLowerCase(), code = String(b.code || "").replace(/\D/g, "");
        const row = this.sql.exec("select * from otp where email=?", email).toArray()[0];
        if (!row || row.exp < now) return out({ error: "The code expired. Ask for a new one." }, 400);
        if (row.tries >= 5) { this.sql.exec("delete from otp where email=?", email); return out({ error: "Too many wrong codes. Ask for a new one." }, 429); }
        if (code.length !== 6 || (await hash(email, code)) !== row.h) { this.sql.exec("update otp set tries=tries+1 where email=?", email); return out({ error: "Wrong code" }, 400); }
        let uid = row.uid;
        if (row.purpose === "register") {
          const pw = String(b.password || ""), un = String(b.username || "").slice(0, 20);
          const full = [String(b.first || "").trim(), String(b.last || "").trim()].filter(Boolean).join(" ").slice(0, 60);
          if (pw.length < 8) return out({ error: "Password: at least 8 characters" }, 400);
          const c = await admin("accounts", { email, password: pw, emailVerified: true, displayName: full || un || email.split("@")[0] });
          uid = c.localId;
        } else {
          await admin("accounts:update", { localId: uid, emailVerified: true });
        }
        this.sql.exec("delete from otp where email=?", email);
        const iat = Math.floor(now / 1000);
        const token = await this.saJwt(sa, { iss: sa.client_email, sub: sa.client_email, aud: "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit", iat, exp: iat + 3600, uid });
        return out({ token });
      }
      return out({ error: "not found" }, 404);
    } catch (e) {
      return out({ error: String(e.message || e).replace(/^.*EMAIL_EXISTS.*$/, "An account with this email already exists. Sign in instead.") }, 500);
    }
  }
}
