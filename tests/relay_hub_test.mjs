import { DatabaseSync } from "node:sqlite";
import { webcrypto as C, generateKeyPairSync, sign as nsign } from "node:crypto";

globalThis.WebSocketPair = class {}; globalThis.Response = class { constructor(b, o) { this.body = b; this.o = o; } };
const mod = await import(new URL("../relay/cloudflare/src/index.js", import.meta.url));
const db = new DatabaseSync(":memory:");
const sql = { exec(q, ...a) { const st = db.prepare(q); if (/^\s*select/i.test(q)) { const rows = st.all(...a); return { toArray: () => rows }; } st.run(...a); return { toArray: () => [] }; } };
const sockets = [];
const state = { storage: { sql }, acceptWebSocket(w) { sockets.push(w) }, getWebSockets() { return sockets.filter(w => !w.closed) } };
const hub = new mod.Hub(state, {});
const b64e = u => Buffer.from(u).toString("base64url");
function keypair() { const { publicKey, privateKey } = generateKeyPairSync("ed25519"); const raw = publicKey.export({ format: "der", type: "spki" }).subarray(-32); return { pk: b64e(raw), sign: m => b64e(nsign(null, Buffer.from(m), privateKey)) }; }
function ws() { const w = { att: null, out: [], closed: false, serializeAttachment(a) { this.att = a }, deserializeAttachment() { return this.att }, send(s) { this.out.push(JSON.parse(s)) }, close() { this.closed = true; hub.closed(this) } }; sockets.push(w); return w; }
async function connect(role, kp, id) { const w = ws(); w.att = { stage: "auth", nonce: "n" + Math.random() }; await hub.webSocketMessage(w, JSON.stringify({ t: "hello", role, id, key: kp.pk, sig: kp.sign(w.att.nonce) })); return w; }
let fails = 0; const ok = (c, m) => { console.log((c ? "PASS " : "FAIL ") + m); if (!c) fails++; };
const P = keypair(), PH = keypair(), X = keypair();
const pw = await connect("printer", P, "PRN1"); ok(pw.out.at(-1).t === "ready", "printer signs in");
await hub.webSocketMessage(pw, JSON.stringify({ t: "acl", devs: [PH.pk] }));
const ph = await connect("phone", PH, null); ok(ph.out.at(-1).t === "ready", "phone signs in");
await hub.webSocketMessage(ph, JSON.stringify({ t: "send", to: "PRN1", body: { kind: "box", box: "x" } }));
ok(pw.out.at(-1).t === "from" && pw.out.at(-1).dev === PH.pk, "phone -> printer routed");
for (let i = 0; i < 50; i++) await hub.webSocketMessage(pw, JSON.stringify({ t: "send", to: PH.pk, body: { kind: "box", box: "f" + i } }));
ok(ph.out.filter(m => m.t === "from").length === 50, "50 camera frames printer -> phone");
const xx = await connect("phone", X, null);
await hub.webSocketMessage(xx, JSON.stringify({ t: "send", to: "PRN1", body: { kind: "box", box: "y" } }));
ok(xx.out.at(-1).code === "not_paired", "unpaired phone refused");
// hibernation: a new Hub object with the same sockets rebuilds its tables
const hub2 = new mod.Hub(state, {});
hub2.index(); ok(hub2.printer("PRN1") === pw && hub2.phones(PH.pk)[0] === ph, "routing rebuilt after hibernation");
// printer reconnect replaces old socket
const pw2 = await connect("printer", P, "PRN1"); ok(pw.closed && hub.printer("PRN1") === pw2, "new printer socket replaces the old one");
await hub.webSocketMessage(ph, JSON.stringify({ t: "send", to: "PRN1", body: { kind: "box", box: "z" } }));
ok(pw2.out.at(-1).t === "from", "messages go to the new printer socket");
ph.close(); ok(hub.phones(PH.pk).length === 0, "closed phone removed");
const h = await hub.fetch({ url: "https://r/health" }); const j = JSON.parse(h.body);
ok(j.ok && j.printers_online === 1, "health: " + h.body);
// speed: 20k frames
const ph2 = await connect("phone", PH, null); const t0 = performance.now();
for (let i = 0; i < 20000; i++) await hub.webSocketMessage(pw2, JSON.stringify({ t: "send", to: PH.pk, body: { kind: "box", box: "f" } }));
console.log("   20k frames in", Math.round(performance.now() - t0), "ms (rate limit drops some, that is expected)");
console.log("relay hub:", fails, "failed"); process.exit(fails ? 1 : 0);
