#!/usr/bin/env python3
"""Fused Relay - connects Fused OS printers and the Fused phone app from anywhere.

The relay never sees printer data: phones and printers exchange end-to-end encrypted boxes.
It only knows printer IDs, public keys, which phones a printer allows (max 3) and push tokens.

Run:   python3 fused_relay.py            (listens on 0.0.0.0:8765, data in ./relay.db)
Env:   FUSED_RELAY_PORT, FUSED_RELAY_DB, FCM_SERVICE_ACCOUNT (path to a Firebase service-account
       JSON, optional: enables push notifications), FUSED_RELAY_MAX_PRINTERS_PER_IP (default 20)
Put it behind Cloudflare / Caddy / nginx for TLS (wss://). See relay/README.md.
"""
import asyncio, base64, json, logging, os, secrets, sqlite3, time

import mimetypes

import websockets
from websockets.datastructures import Headers
from websockets.http11 import Response

try:
    import nacl.signing
except Exception:
    raise SystemExit("pip install pynacl websockets")

log = logging.getLogger("fused-relay")
MAX_DEVICES = 3
MAX_MSG = 1_000_000
RATE = 100            # messages per second per socket (burst bucket)


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Relay:
    def __init__(self, db):
        self.db = sqlite3.connect(db)
        self.db.execute("create table if not exists printers(id text primary key, key text, acl text, seen int)")
        self.db.execute("create table if not exists tokens(dev text primary key, token text, seen int)")
        self.db.commit()
        self.printers = {}        # printer id -> websocket
        self.phones = {}          # device key -> set of websockets
        self.pairing = {}         # device key -> (printer id, time) while a pair request is in flight
        self.fcm = None
        sa = os.environ.get("FCM_SERVICE_ACCOUNT")
        if sa:
            try:
                self.fcm = FCM(sa)
            except Exception as e:
                log.warning("push disabled: %s", e)

    # -------------------------------------------------- registry
    def printer_row(self, pid):
        return self.db.execute("select key, acl from printers where id=?", (pid,)).fetchone()

    def acl(self, pid):
        r = self.printer_row(pid)
        return json.loads(r[1]) if r and r[1] else []

    # -------------------------------------------------- connection
    async def handler(self, ws):
        nonce = base64.urlsafe_b64encode(secrets.token_bytes(24)).decode().rstrip("=")
        await ws.send(json.dumps({"t": "challenge", "nonce": nonce}))
        try:
            h = json.loads(await asyncio.wait_for(ws.recv(), 15))
            key = h.get("key", "")
            nacl.signing.VerifyKey(b64d(key)).verify(nonce.encode(), b64d(h.get("sig", "")))
        except Exception:
            await ws.send(json.dumps({"t": "error", "code": "auth"})); return
        if h.get("role") == "printer":
            await self.run_printer(ws, str(h.get("id", ""))[:32], key)
        else:
            await self.run_phone(ws, key)

    def limiter(self):
        state = {"tokens": RATE, "t": time.monotonic()}

        def ok():
            now = time.monotonic()
            state["tokens"] = min(RATE, state["tokens"] + (now - state["t"]) * RATE); state["t"] = now
            if state["tokens"] < 1:
                return False
            state["tokens"] -= 1
            return True
        return ok

    async def run_printer(self, ws, pid, key):
        row = self.printer_row(pid)
        if row and row[0] != key:                       # ID is bound to the first key that used it
            await ws.send(json.dumps({"t": "error", "code": "id_taken"})); return
        if not row:
            self.db.execute("insert into printers values(?,?,?,?)", (pid, key, "[]", int(time.time())))
        else:
            self.db.execute("update printers set seen=? where id=?", (int(time.time()), pid))
        self.db.commit()
        old = self.printers.get(pid)
        if old:
            await old.close()
        self.printers[pid] = ws
        await ws.send(json.dumps({"t": "ready"}))
        ok = self.limiter()
        try:
            async for raw in ws:
                if len(raw) > MAX_MSG or not ok():
                    continue
                m = json.loads(raw)
                t = m.get("t")
                if t == "acl":
                    devs = [str(d) for d in (m.get("devs") or [])][:MAX_DEVICES]
                    self.db.execute("update printers set acl=? where id=?", (json.dumps(devs), pid)); self.db.commit()
                    # removed phones lose access at once: every message is checked against this list
                elif t == "send":
                    to = str(m.get("to", ""))
                    pend = self.pairing.get(to)
                    if to in self.acl(pid) or (pend and pend[0] == pid and time.time() - pend[1] < 120):
                        for p in list(self.phones.get(to, ())):
                            await self.safe(p, {"t": "from", "printer": pid, "body": m.get("body")})
                        if (m.get("body") or {}).get("kind") == "pair_result":
                            self.pairing.pop(to, None)
                elif t == "push":
                    allowed = set(self.acl(pid))
                    for it in (m.get("items") or [])[:MAX_DEVICES]:
                        d = it.get("dev")
                        if d in allowed:
                            if self.phones.get(d):
                                continue                               # app is open: it already got the live event
                            await self.push(d, pid, it.get("data", ""), bool(m.get("high")), str(m.get("title") or "")[:120], str(m.get("body") or "")[:200],
                                            "".join(ch for ch in str(m.get("tag") or "") if ch.isalnum() or ch in "-_.")[:40], bool(m.get("quiet")))
        finally:
            if self.printers.get(pid) is ws:
                del self.printers[pid]
                for d in self.acl(pid):
                    for p in list(self.phones.get(d, ())):
                        await self.safe(p, {"t": "presence", "printer": pid, "online": False})

    async def run_phone(self, ws, dev):
        self.phones.setdefault(dev, set()).add(ws)
        await ws.send(json.dumps({"t": "ready"}))
        ok = self.limiter()
        try:
            async for raw in ws:
                if len(raw) > MAX_MSG or not ok():
                    continue
                m = json.loads(raw)
                t = m.get("t")
                if t == "send":
                    pid = str(m.get("to", ""))
                    body = m.get("body") or {}
                    if body.get("kind") == "pair":
                        self.pairing[dev] = (pid, time.time())
                    elif dev not in self.acl(pid):
                        await self.safe(ws, {"t": "error", "printer": pid, "code": "not_paired"}); continue
                    pw = self.printers.get(pid)
                    if not pw:
                        await self.safe(ws, {"t": "error", "printer": pid, "code": "offline"}); continue
                    await self.safe(pw, {"t": "from", "dev": dev, "body": body})
                elif t == "push_token":
                    self.db.execute("insert or replace into tokens values(?,?,?)", (dev, str(m.get("token", ""))[:4096], int(time.time())))
                    self.db.commit()
                elif t == "presence":
                    for pid in (m.get("printers") or [])[:50]:
                        await self.safe(ws, {"t": "presence", "printer": pid, "online": pid in self.printers and dev in self.acl(pid)})
        finally:
            s = self.phones.get(dev)
            if s:
                s.discard(ws)
                if not s:
                    del self.phones[dev]

    async def safe(self, ws, m):
        try:
            await ws.send(json.dumps(m))
        except Exception:
            pass

    async def push(self, dev, pid, data, high, title="", body="", tag="", quiet=False):
        if not self.fcm:
            return
        r = self.db.execute("select token from tokens where dev=?", (dev,)).fetchone()
        if r and r[0]:
            await asyncio.get_running_loop().run_in_executor(None, self.fcm.send, r[0], {"printer": pid, "box": data}, high, title, body,
                                                       pid + (":" + tag if tag else ""), quiet)


class FCM:
    """Firebase Cloud Messaging HTTP v1, data-only messages (the app decrypts and shows them)."""

    def __init__(self, path):
        from google.oauth2 import service_account
        import google.auth.transport.requests
        self.cred = service_account.Credentials.from_service_account_file(path, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
        self.req = google.auth.transport.requests.Request()
        self.project = json.load(open(path))["project_id"]

    def send(self, token, data, high, title="", body="", tag="", quiet=False):
        import urllib.request
        if not self.cred.valid:
            self.cred.refresh(self.req)
        msg = {"message": {"token": token, "data": data, "android": {"priority": "high" if high else "normal"},
                           "apns": {"headers": {"apns-priority": "10" if high else "5"}, "payload": {"aps": {"content-available": 1}}}}}
        if title:      # readable preview so Android shows it while the app is closed
            msg["message"]["notification"] = {"title": title, "body": body or " "}
            n = {"channel_id": "alerts" if high else ("progress" if quiet else "prints"), "tag": tag, "visibility": "PUBLIC"}
            if not quiet:
                n["sound"] = "default"
            msg["message"]["android"]["notification"] = n
            msg["message"]["apns"]["payload"] = {"aps": {"sound": "default"}}
        rq = urllib.request.Request("https://fcm.googleapis.com/v1/projects/%s/messages:send" % self.project, json.dumps(msg).encode(),
                                    {"Authorization": "Bearer " + self.cred.token, "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(rq, timeout=10).read()
        except Exception as e:
            log.info("push failed: %s", e)


RELAY = {}
APP_DIR = os.environ.get("FUSED_APP_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))


def serve_app(connection, request):
    """Plain HTTP requests get the Fused web app (same origin as the relay's wss://)."""
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None
    path = request.path.split("?", 1)[0].lstrip("/") or "index.html"
    if path == "health":                                  # is the relay up (same answer as the Cloudflare relay)
        r = RELAY.get("r")
        body = json.dumps({"ok": True, "printers_online": len(r.printers) if r else 0,
                           "phones_online": len(r.phones) if r else 0, "time": int(time.time() * 1000)}).encode()
        return Response(200, "OK", Headers([("Content-Type", "application/json"), ("Content-Length", str(len(body))),
                                            ("Cache-Control", "no-store"), ("Access-Control-Allow-Origin", "*")]), body)
    if path == "firebase-config.js" and os.environ.get("FIREBASE_WEB_CONFIG"):   # FusedCloud accounts (optional)
        try:
            body = ("window.FUSED_FB = %s;\n" % json.dumps(json.loads(os.environ["FIREBASE_WEB_CONFIG"]))).encode()
            return Response(200, "OK", Headers([("Content-Type", "text/javascript"), ("Content-Length", str(len(body))), ("Cache-Control", "no-cache")]), body)
        except Exception:
            pass
    root = os.path.realpath(APP_DIR)
    f = os.path.realpath(os.path.join(root, path))
    if not f.startswith(root + os.sep) or not os.path.isfile(f):
        return connection.respond(404, "Not found\n")
    body = open(f, "rb").read()
    ctype = mimetypes.guess_type(f)[0] or "application/octet-stream"
    if f.endswith(".webmanifest"):
        ctype = "application/manifest+json"
    h = Headers([("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-cache"),
                 ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                 ("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob: http: https:; media-src 'self' data: blob: http: https:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline' https://apis.google.com; frame-src https://*.firebaseapp.com https://accounts.google.com https://github.com; connect-src 'self' wss: ws: https://raw.githubusercontent.com https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://firestore.googleapis.com https://www.googleapis.com https://*.googleusercontent.com https://avatars.githubusercontent.com")])
    return Response(200, "OK", h, body)


async def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(message)s")
    r = Relay(os.environ.get("FUSED_RELAY_DB", "relay.db")); RELAY["r"] = r
    port = int(os.environ.get("FUSED_RELAY_PORT", "8765"))
    async with websockets.serve(r.handler, "0.0.0.0", port, max_size=MAX_MSG, ping_interval=25, ping_timeout=20,
                                process_request=serve_app if os.path.isdir(APP_DIR) else None):
        log.info("Fused relay on :%d (push %s)", port, "on" if r.fcm else "off")
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
