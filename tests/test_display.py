"""Fused Display pairing: code, key agreement, signed requests, removal, path rules.

    python3 tests/test_display.py          (needs pynacl)

Starts the real display service on a free port in front of a tiny stand-in Moonraker and
plays the panel with a reference client (the same steps the ESP32 panel firmware does).
"""
import hashlib, json, os, secrets, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_display as fd  # noqa: E402

fails = 0


def check(ok, what):
    global fails
    print(("  ok    " if ok else "  FAIL  ") + what)
    if not ok:
        fails += 1


# ---------------------------------------------------------------- stand-ins
class Store:
    def __init__(self, path):
        self.path, self.d, self.saves = path, {"id": "FX-TEST-AAAA-BBBB", "name": "Trident 430"}, 0

    def save(self):
        self.saves += 1
        json.dump(self.d, open(self.path, "w"))


class MR(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def reply(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        MR.seen.append((self.command, self.path, body))
        data = json.dumps({"result": {"path": self.path, "method": self.command, "body": body.decode()}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = reply


# ---------------------------------------------------------------- reference panel client
class Panel:
    def __init__(self, base, did="TP-3F9A-12C0"):
        self.base, self.did, self.token, self.offset = base, did, None, 0

    def http(self, method, path, body=b"", headers=None):
        req = urllib.request.Request(self.base + path, data=body if method != "GET" else None, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def pair(self, code):
        code = fd.norm_code(code)
        sk = secrets.token_bytes(32)
        pub = fd.x25519_pub(sk)
        proof = fd.hm(code, "pair|%s|%s" % (self.did, fd.b64e(pub)))
        st, r = self.http("POST", "/display/pair", json.dumps({"v": 1, "display": self.did, "name": "Workshop panel", "fw": "0.12.0",
                                                               "model": "Waveshare 7", "mac": "24:6f:3f:9a:12:c0", "ssid": "PHEONIX-Workshop", "rssi": -58, "pub": fd.b64e(pub), "proof": fd.b64e(proof)}).encode())
        if st != 200:
            return st, r
        ppub = fd.b64d(r["pub"])
        want = fd.hm(code, "ok|%s|%s|%s" % (r["id"], r["pub"], fd.b64e(pub)))
        if fd.b64d(r["confirm"]) != want:
            return -1, {"code": "fake_printer"}
        k = fd.hm(fd.x25519(sk, ppub), "fused-display-v1|" + code)
        self.token = bytes(a ^ b for a, b in zip(fd.b64d(r["token"]), k))
        self.offset = r["time"] - int(time.time())
        return st, r

    def call(self, method, path, body=b"", ts=None, sig=None, nonce=None):
        ts = str(ts if ts is not None else int(time.time()) + self.offset)
        nonce = nonce or secrets.token_hex(8)
        sig = sig or fd.request_sig(self.token, self.did, ts, nonce, method, path, body)
        return self.http(method, "/mr" + path, body, {"X-Fused-Display": self.did, "X-Fused-Time": ts, "X-Fused-Nonce": nonce, "X-Fused-Sig": sig,
                                                      "Content-Type": "application/json"})


def main():
    tmp = tempfile.mkdtemp()
    mr = ThreadingHTTPServer(("127.0.0.1", 0), MR)
    threading.Thread(target=mr.serve_forever, daemon=True).start()
    store = Store(os.path.join(tmp, "identity.json"))
    pubs = []
    svc = fd.Displays(store, lambda: pubs.append(1), mr_url="http://127.0.0.1:%d" % mr.server_address[1])
    port = svc.start(0, "127.0.0.1")
    base = "http://127.0.0.1:%d" % port
    p = Panel(base)

    print("info and code")
    st, r = p.http("GET", "/display/info")
    check(st == 200 and r["id"] == "FX-TEST-AAAA-BBBB" and r["pairing"] is False, "info answers with the printer ID")
    st, r = p.pair("ABCD-EFGH")
    check(st == 403 and r["code"] == "expired", "no code showing: pairing refused")
    svc.show_code()
    v = svc.view()["display_code"]
    check(len(v["code"]) == 9 and v["code"][4] == "-" and v["expires"] > time.time() + 500, "code shown as XXXX-XXXX for 10 minutes")
    check(not set(fd.norm_code(v["code"])) & set("01OIL"), "code avoids look-alike characters")

    print("wrong codes")
    st, r = p.pair("AAAA-AAAA")
    check(st == 403 and r["code"] == "bad_code" and r["tries_left"] == 4, "wrong code: refused, 4 tries left")
    for _ in range(3):
        p.pair("AAAA-AAAA")
    st, r = p.pair("AAAA-AAAA")
    check(st == 403 and r["code"] == "locked" and not svc.view()["display_code"], "5 wrong codes lock the code")

    print("pairing")
    svc.show_code()
    code = svc.view()["display_code"]["code"]
    st, r = p.pair(code.lower().replace("-", " "))
    check(st == 200 and r["id"] == "FX-TEST-AAAA-BBBB" and r["name"] == "Trident 430", "right code (any case, any spacing) pairs")
    check(p.token and len(p.token) == 32, "panel decrypted its 32-byte key")
    d = svc.get("TP-3F9A-12C0")
    check(d and fd.b64d(d["tok"]) == p.token and d["ip"] == "127.0.0.1" and d["fw"] == "0.12.0" and d["mac"] == "24:6F:3F:9A:12:C0" and d["ssid"] == "PHEONIX-Workshop", "printer stored the display, its key, IP and firmware")
    check(not svc.view()["display_code"], "code is single use")
    st, r = Panel(base, "TP-0000-0001").pair(code)
    check(st == 403 and r["code"] == "expired", "used code does not work for a second display")
    check("tok" not in json.dumps(svc.view()), "dashboard view never contains keys")

    print("signed requests")
    st, r = p.call("GET", "/printer/objects/query?print_stats")
    check(st == 200 and r["result"]["path"] == "/printer/objects/query?print_stats", "signed GET reaches Moonraker")
    body = b'{"script":"G28"}'
    st, r = p.call("POST", "/printer/gcode/script", body)
    check(st == 200 and r["result"]["body"] == body.decode(), "signed POST with body reaches Moonraker")
    ts = str(int(time.time()))
    sig = fd.request_sig(p.token, p.did, ts, "n0nce123", "GET", "/printer/info")
    st, _ = p.call("GET", "/printer/info", ts=ts, sig=sig, nonce="n0nce123")
    st2, r2 = p.call("GET", "/printer/info", ts=ts, sig=sig, nonce="n0nce123")
    st3, _ = p.call("GET", "/printer/info", ts=ts)
    check(st3 == 200, "same request again in the same second with a new nonce is fine")
    check(st == 200 and st2 == 401 and r2["code"] == "replay", "replayed request refused")
    st, r = p.call("POST", "/printer/gcode/script", body, ts=ts, nonce="abcdefgh1", sig=fd.request_sig(p.token, p.did, ts, "abcdefgh1", "POST", "/printer/gcode/script", b'{"script":"M112"}'))
    check(st == 401 and r["code"] == "bad_sig", "changed body breaks the signature")
    st, r = p.call("GET", "/printer/info", ts=int(time.time()) - 900)
    check(st == 401 and r["code"] == "clock" and abs(r["time"] - time.time()) < 5, "old timestamp refused, server time returned")
    st, r = Panel(base, "TP-9999-9999").call("GET", "/printer/info", sig="x")
    check(st == 401 and r["code"] == "not_paired", "unknown display refused")
    n = len(MR.seen)
    for path in ("/access/api_key", "/machine/sudo/password", "/server/files/config/printer.cfg",
                 "/server/files/config/fused/identity.json", "/server/files/directory?path=config", "/server/files/list?root=config",
                 "/server/files/gcodes/../config/printer.cfg", "/server/database/item?namespace=x"):
        st, r = p.call("GET", path)
        check(st == 403 and r["code"] == "not_allowed", "blocked: " + path)
    check(len(MR.seen) == n, "blocked paths never reach Moonraker")
    st, r = p.call("GET", "/server/files/config/fused/link_pair_url.txt")
    check(st == 200, "pairing link file is readable (phone QR on the panel)")

    st, r = p.call("POST", "/display/hello", b'{"ssid":"PHEONIX-Office","rssi":-71,"fw":"0.12.1","uptime":3600,"mac":"24:6F:3F:9A:12:C0"}')
    v = svc.view()["displays"][0]
    check(st == 200 and v["ssid"] == "PHEONIX-Office" and v["rssi"] == -71 and v["fw"] == "0.12.1" and v["mac"] == "24:6F:3F:9A:12:C0" and v["uptime"] == 3600,
          "heartbeat updates Wi-Fi name, signal, firmware, MAC and uptime")
    print("IP change and removal")
    store.saves = 0
    d["ip"] = "192.168.1.50"
    p.call("GET", "/printer/info")
    check(d["ip"] == "127.0.0.1" and store.saves == 1, "new display IP recorded")
    v = svc.view()["displays"][0]
    check(v["online"] and v["id"] == "TP-3F9A-12C0" and v["name"] == "Workshop panel", "dashboard shows the display online")
    svc.rename("TP-3F9A-12C0", "Garage panel")
    check(svc.view()["displays"][0]["name"] == "Garage panel", "rename")
    svc.remove("TP-3F9A-12C0")
    st, r = p.call("GET", "/printer/info")
    check(st == 401 and r["code"] == "not_paired", "removed display is cut off on its next request")

    print("limit and re-pair")
    for i in range(fd.MAX_DISPLAYS):
        svc.show_code()
        st, _ = Panel(base, "TP-0000-%04d" % i).pair(svc.view()["display_code"]["code"])
    svc.show_code()
    check(not svc.view()["display_code"], "no code offered when %d displays are paired" % fd.MAX_DISPLAYS)
    svc.code = {"c": "ABCDEFGH", "e": time.time() + 60, "tries": 0}
    st, r = Panel(base, "TP-NEW0-0000").pair("ABCD-EFGH")
    check(st == 403 and r["code"] == "limit", "fifth display refused")
    st, r = Panel(base, "TP-0000-0001").pair("ABCD-EFGH")
    check(st == 200 and len(svc.store.d["displays"]) == fd.MAX_DISPLAYS, "an already paired display can pair again (new key)")

    st, r = p.http("POST", "/display/pair", b'{"display":"x"}')
    check(st == 400, "malformed pairing request refused")
    svc.stop()
    mr.shutdown()
    print("display: %d failed" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
