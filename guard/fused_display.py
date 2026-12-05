"""Fused Display - pair touch-screen panels (ESP32 displays) with a printer by code.

The dashboard's "Connect phone > Display" page shows a short access code. The panel types
it once; after that it reaches this printer by its permanent printer ID, not by IP address:
the panel finds the printer again over mDNS (_fused._tcp, TXT id=<printer id>, d=<port>)
whenever the address changes.

Security:
  * The code is single use, valid 10 minutes, and locks after 5 wrong tries.
  * The code never crosses the network. The panel proves it knows it (HMAC), the printer
    proves it knows it back, and the display key is sent encrypted with an X25519 key
    agreement bound to the code, so someone listening on the Wi-Fi learns nothing useful.
  * Every request afterwards is signed with that key (HMAC over time, method, path and
    body). Stale or replayed requests are refused. The key itself is never sent again.
  * Removing a display on the printer stops it on its next request.
  * Displays reach Moonraker through this service, minus /access, /machine/sudo and the
    config folder (only the pairing files there are readable).

Protocol: docs/fused_display_protocol.md   Panel side: panel firmware src/core/fused_pair.*
"""
import base64, hashlib, hmac, json, logging, secrets, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("fused-display")
PORT = 7131
MAX_DISPLAYS = 4
CODE_TTL = 600
MAX_TRIES = 5
SKEW = 300                     # seconds a signed request may be off
ONLINE = 30                    # seen within this many seconds = online
ALPHA = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
DENY = ("/access", "/machine/sudo", "/server/database", "/api/")
CONFIG_OK = ("/server/files/config/fused/link_pair_url.txt", "/server/files/config/fused/link_qr.svg")
DISPLAY_ID_OK = set(ALPHA + "0123456789-")


def b64e(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s):
    return base64.urlsafe_b64decode(str(s) + "=" * (-len(str(s)) % 4))


def norm_code(c):
    return "".join(ch for ch in str(c).upper() if ch.isalnum())


def new_code():
    return "".join(secrets.choice(ALPHA) for _ in range(8))


def hm(key, text):
    if isinstance(key, str):
        key = key.encode()
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def x25519_pub(sk):
    import nacl.bindings
    return nacl.bindings.crypto_scalarmult_base(sk)


def x25519(sk, pk):
    import nacl.bindings
    return nacl.bindings.crypto_scalarmult(sk, pk)


def request_sig(token, display, ts, nonce, method, path, body=b""):
    """What the panel signs for every request (see the protocol doc)."""
    msg = "%s|%s|%s|%s|%s|%s" % (display, ts, nonce, method.upper(), path, b64e(hashlib.sha256(body or b"").digest()))
    return b64e(hm(token, msg))


def clean_mac(v):
    v = str(v or "").upper()
    return v if len(v) == 17 and all(c in "0123456789ABCDEF:" for c in v) else ""


def as_int(v):
    try:
        return max(-120, min(0, int(v)))
    except Exception:
        return None


def uptime(v):
    try:
        return max(0, min(10 ** 8, int(v)))
    except Exception:
        return 0


def allowed_path(path):
    p = urllib.parse.urlsplit(path).path
    if ".." in p.split("/"):
        return False
    if p.startswith(DENY):
        return False
    if p.startswith("/server/files/config"):
        return p in CONFIG_OK
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
    roots = [v.split("/")[0] for k in ("root", "path") for v in q.get(k, [])]
    if p.startswith("/server/files/") and any(r in ("config", "logs", "docs") for r in roots):
        return False
    if p.startswith(("/server/files/upload", "/server/files/move", "/server/files/copy", "/server/files/zip")):
        return False
    return p.startswith(("/printer/", "/server/", "/machine/"))


class Displays:
    """Display pairing state. Shares identity.json (Store) with Fused Link."""

    def __init__(self, store, publish, mr_url="http://127.0.0.1:7125", say=None):
        self.store, self.publish_cb, self.mr_url, self.say = store, publish, mr_url.rstrip("/"), say
        self.store.d.setdefault("displays", [])
        self.code = None            # {"c": code, "e": expiry, "tries": n}
        self.lock = threading.Lock()
        self.recent = {}            # signature -> time, against replays
        self.server = None

    # ---------------------------------------------------------------- state for the dashboard
    def get(self, did):
        return next((d for d in self.store.d["displays"] if d["id"] == did), None)

    def view(self):
        now = time.time()
        out = []
        for d in self.store.d["displays"]:
            out.append({k: d.get(k) for k in ("id", "name", "fw", "ip", "added", "seen", "model", "mac", "ssid", "rssi", "uptime")})
            out[-1]["online"] = bool(d.get("seen") and now - d["seen"] < ONLINE)
        code = {}
        if self.code and self.code["e"] > now:
            c = self.code["c"]
            code = {"code": c[:4] + "-" + c[4:], "expires": int(self.code["e"]), "tries_left": MAX_TRIES - self.code["tries"]}
        return {"displays": out, "display_code": code, "max_displays": MAX_DISPLAYS}

    def changed(self):
        try:
            self.publish_cb()
        except Exception as e:
            log.debug("publish: %s", e)

    # ---------------------------------------------------------------- dashboard requests
    def show_code(self):
        with self.lock:
            if len(self.store.d["displays"]) >= MAX_DISPLAYS:
                self.code = None
            else:
                self.code = {"c": new_code(), "e": time.time() + CODE_TTL, "tries": 0}
        self.changed()

    def cancel_code(self):
        with self.lock:
            self.code = None
        self.changed()

    def remove(self, did):
        with self.lock:
            before = len(self.store.d["displays"])
            self.store.d["displays"] = [d for d in self.store.d["displays"] if d["id"] != did]
            if len(self.store.d["displays"]) != before:
                self.store.save()
                log.info("display %s removed", did)
        self.changed()

    def rename(self, did, name):
        with self.lock:
            d = self.get(did)
            if d:
                d["name"] = str(name)[:40]
                self.store.save()
        self.changed()

    def tick(self):
        """Called from the dashboard loop: expire codes, refresh online flags."""
        if self.code and self.code["e"] < time.time():
            self.code = None
            self.changed()

    # ---------------------------------------------------------------- pairing
    def pair(self, body, ip):
        did = str(body.get("display", ""))
        if not (6 <= len(did) <= 24) or not set(did) <= DISPLAY_ID_OK:
            return 400, {"ok": False, "code": "bad_request", "msg": "Bad display ID"}
        try:
            dpub = b64d(body.get("pub", ""))
            proof = b64d(body.get("proof", ""))
            assert len(dpub) == 32 and len(proof) == 32
        except Exception:
            return 400, {"ok": False, "code": "bad_request", "msg": "Bad pairing request"}
        with self.lock:
            c = self.code
            if not c or c["e"] < time.time():
                return 403, {"ok": False, "code": "expired", "msg": "No code is showing on the printer, or it expired. Show a new one."}
            again = self.get(did)
            if not again and len(self.store.d["displays"]) >= MAX_DISPLAYS:
                return 403, {"ok": False, "code": "limit", "msg": "This printer already has %d displays. Remove one first." % MAX_DISPLAYS}
            want = hm(c["c"], "pair|%s|%s" % (did, b64e(dpub)))
            if not hmac.compare_digest(want, proof):
                c["tries"] += 1
                left = MAX_TRIES - c["tries"]
                if left <= 0:
                    self.code = None
                    threading.Thread(target=self.changed, daemon=True).start()
                    return 403, {"ok": False, "code": "locked", "msg": "Too many wrong codes. Show a new code on the printer."}
                threading.Thread(target=self.changed, daemon=True).start()
                return 403, {"ok": False, "code": "bad_code", "msg": "Wrong code.", "tries_left": left}
            # right code: agree a key, hand over the display key encrypted with it
            esk = secrets.token_bytes(32)
            epub = x25519_pub(esk)
            shared = x25519(esk, dpub)
            if shared == bytes(32):
                return 400, {"ok": False, "code": "bad_request", "msg": "Bad key"}
            k = hm(shared, "fused-display-v1|" + c["c"])
            token = secrets.token_bytes(32)
            enc = bytes(a ^ b for a, b in zip(token, k))
            confirm = hm(c["c"], "ok|%s|%s|%s" % (self.store.d["id"], b64e(epub), b64e(dpub)))
            now = int(time.time())
            entry = {"id": did, "name": str(body.get("name") or "Touch panel")[:40], "fw": str(body.get("fw") or "")[:24],
                     "model": str(body.get("model") or "")[:32], "ip": ip,
                     "mac": clean_mac(body.get("mac")), "ssid": str(body.get("ssid") or "")[:32], "rssi": as_int(body.get("rssi")), "added": now, "seen": now, "tok": b64e(token)}
            self.store.d["displays"] = [d for d in self.store.d["displays"] if d["id"] != did] + [entry]
            self.store.save()
            self.code = None
        log.info("display %s (%s) paired from %s", did, entry["name"], ip)
        if self.say:
            try:
                self.say("Fused Display: %s connected" % entry["name"])
            except Exception:
                pass
        threading.Thread(target=self.changed, daemon=True).start()
        return 200, {"ok": True, "id": self.store.d["id"], "name": self.store.d.get("name") or "", "pub": b64e(epub),
                     "token": b64e(enc), "confirm": b64e(confirm), "time": now, "v": 1}

    def hello(self, did, req):
        with self.lock:
            d = self.get(did)
            if not d:
                return
            new = {"ssid": str(req.get("ssid") or "")[:32], "rssi": as_int(req.get("rssi")), "fw": str(req.get("fw") or d.get("fw") or "")[:24],
                   "uptime": uptime(req.get("uptime"))}
            if clean_mac(req.get("mac")):
                new["mac"] = clean_mac(req.get("mac"))
            big = any(d.get(k) != new[k] for k in ("ssid", "fw", "mac") if k in new)
            d.update(new)
        if big:
            self.store.save()
        threading.Thread(target=self.changed, daemon=True).start()

    # ---------------------------------------------------------------- signed requests
    def check(self, did, ts, nonce, sig, method, path, body, ip):
        d = self.get(did)
        if not d:
            return 401, "not_paired"
        try:
            t = int(ts)
        except Exception:
            return 401, "bad_sig"
        now = time.time()
        if abs(now - t) > SKEW:
            return 401, "clock"
        if not (8 <= len(str(nonce)) <= 32):
            return 401, "bad_sig"
        want = request_sig(b64d(d["tok"]), did, ts, nonce, method, path, body)
        if not hmac.compare_digest(want, str(sig)):
            return 401, "bad_sig"
        with self.lock:
            if sig in self.recent:
                return 401, "replay"
            self.recent[sig] = now
            if len(self.recent) > 4000:
                self.recent = {s: x for s, x in self.recent.items() if now - x < SKEW * 2}
            moved = d.get("ip") != ip
            d["seen"], d["ip"] = int(now), ip
        if moved:   # new IP: show it in the list right away
            self.store.save()
            threading.Thread(target=self.changed, daemon=True).start()
        return 0, ""

    def forward(self, method, path, body, ctype):
        req = urllib.request.Request(self.mr_url + path, data=body if method == "POST" else None, method=method)
        if body and ctype:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.headers.get("Content-Type", "application/json"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", "application/json"), e.read()
        except Exception as e:
            return 502, "application/json", json.dumps({"error": {"code": 502, "message": "Moonraker: %s" % e}}).encode()

    # ---------------------------------------------------------------- HTTP server
    def handler(self):
        svc = self

        class H(BaseHTTPRequestHandler):
            server_version = "FusedDisplay/1"
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def send(self, code, obj=None, ctype="application/json", raw=None):
                data = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n > 8_000_000:
                    raise ValueError("too big")
                return self.rfile.read(n) if n else b""

            def do(self, method):
                ip = self.client_address[0]
                try:
                    body = self.body()
                except Exception:
                    self.send(413, {"ok": False, "code": "too_big"})
                    return
                if self.path == "/display/info" and method == "GET":
                    self.send(200, {"v": 1, "id": svc.store.d["id"], "name": svc.store.d.get("name") or "",
                                    "time": int(time.time()), "pairing": bool(svc.code and svc.code["e"] > time.time())})
                    return
                if self.path == "/display/pair" and method == "POST":
                    try:
                        req = json.loads(body or b"{}")
                    except Exception:
                        req = {}
                    code, out = svc.pair(req, ip)
                    self.send(code, out)
                    return
                if self.path.startswith("/mr/"):
                    path = self.path[3:]
                    h = self.headers
                    code, why = svc.check(h.get("X-Fused-Display", ""), h.get("X-Fused-Time", ""), h.get("X-Fused-Nonce", ""), h.get("X-Fused-Sig", ""),
                                          method, path, body, ip)
                    if code:
                        self.send(code, {"ok": False, "code": why, "time": int(time.time())})
                        return
                    if method == "GET" and path.startswith("/display/self"):
                        d = svc.get(h.get("X-Fused-Display", ""))
                        self.send(200, {"id": d["id"], "name": d["name"], "printer": svc.store.d["id"]})
                        return
                    if method == "POST" and path == "/display/hello":     # heartbeat: Wi-Fi, signal, firmware
                        try:
                            req = json.loads(body or b"{}")
                        except Exception:
                            req = {}
                        svc.hello(h.get("X-Fused-Display", ""), req)
                        self.send(200, {"ok": True, "time": int(time.time()), "name": svc.store.d.get("name") or ""})
                        return
                    if method == "POST" and path == "/display/unpair":
                        svc.remove(h.get("X-Fused-Display", ""))
                        self.send(200, {"ok": True})
                        return
                    if not allowed_path(path):
                        self.send(403, {"ok": False, "code": "not_allowed"})
                        return
                    st, ct, data = svc.forward(method, path, body, self.headers.get("Content-Type"))
                    self.send(st, raw=data, ctype=ct)
                    return
                self.send(404, {"ok": False, "code": "not_found"})

            def do_GET(self):
                self.do("GET")

            def do_POST(self):
                self.do("POST")

            def do_DELETE(self):
                self.do("DELETE")

        return H

    def start(self, port=PORT, host="0.0.0.0"):
        try:
            self.server = ThreadingHTTPServer((host, port), self.handler())
            self.server.daemon_threads = True
            threading.Thread(target=self.server.serve_forever, daemon=True, name="fused-display").start()
            log.info("display pairing on port %d", self.server.server_address[1])
            return self.server.server_address[1]
        except Exception as e:
            log.warning("display pairing not started: %s", e)
            return 0

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
