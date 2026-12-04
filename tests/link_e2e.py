"""End-to-end test of Fused Link: printer service + relay + simulated phones.

Needs tests/mock_moonraker.py running on :7125. Starts the relay on :8765 and the Link
service in this process, then checks pairing, the 3-phone limit, encryption, roles,
the allow-list, LAN access by key (not IP), removal and persistence.
"""
import asyncio, configparser, json, os, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "guard")); sys.path.insert(0, HERE)
import fused_link
from fused_guard import Moonraker
from link_phone import Phone, parse_qr

OK = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  -> %s" % info), flush=True)
    OK.append(bool(cond))


async def main():
    RELAY = os.environ.get("FUSED_RELAY_URL", "ws://127.0.0.1:8765")     # set it to test the Cloudflare relay (wrangler dev)
    relay = None if "FUSED_RELAY_URL" in os.environ else subprocess.Popen([sys.executable, os.path.join(HERE, "..", "relay", "fused_relay.py")],
                             env=dict(os.environ, FUSED_RELAY_DB=os.path.join(tempfile.mkdtemp(), "r.db")))
    await asyncio.sleep(1.5)
    d = tempfile.mkdtemp()
    cp = configparser.ConfigParser(); cp.read_dict({"guard": {"link_relay": RELAY, "link_lan": "true"}})
    mr = Moonraker("http://127.0.0.1:7125")
    link = fused_link.Link(cp["guard"], mr, d); link.start()
    try:
        for _ in range(40):
            if link.state == "online":
                break
            await asyncio.sleep(.25)
        check("printer connects to the relay", link.state == "online", link.state)

        def qr():
            p = os.path.join(d, "link_pair.txt")
            if os.path.exists(p):
                os.remove(p)
            mr.gcode("FUSED_LINK_PAIR")
            for _ in range(40):
                if os.path.exists(p):
                    return open(p).read()
                time.sleep(.25)
        uri = qr()
        check("dashboard request creates a QR code", uri and uri.startswith("fused://pair?") and os.path.exists(os.path.join(d, "link_qr.svg")), uri)
        f = parse_qr(uri)
        check("QR has a unique printer ID, no Wi-Fi details", f["id"].startswith("FX-") and "ssid" not in uri.lower())
        bad = uri.replace("n=", "n=Evil", 1)
        try:
            parse_qr(bad); check("tampered QR is rejected", False)
        except Exception:
            check("tampered QR is rejected", True)

        A = Phone("Phone A"); await A.connect(RELAY, "relay")
        pid, r = await A.pair(uri)
        check("phone A pairs through the relay", r.get("ok") and r["welcome"]["id"] == pid, r)
        r = await A.rpc(pid, "printer.objects.query")
        check("encrypted status query works", r.get("op") == "result" and "print_stats" in json.dumps(r.get("result")), r)
        r = await A.rpc(pid, "printer.gcode.script", {"script": "FIRMWARE_RESTART"})
        check("unsafe G-code is refused", r.get("code") == "not_allowed", r)
        r = await A.rpc(pid, "machine.reboot")
        check("methods outside the allow-list are refused", r.get("code") == "not_allowed", r)
        import base64 as _b64
        jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 200
        await A.op(pid, {"op": "whoami", "name": "Vignesh", "user": "vignesh_3d", "email": "v@example.com", "photo": "data:image/jpeg;base64," + _b64.b64encode(jpg).decode()})
        await asyncio.sleep(1)
        me = next((x for x in link.store.d["devices"] if x["name"] == "Vignesh"), None)
        check("phone profile (name, username, email, photo) reaches the printer",
              me and me.get("user") == "vignesh_3d" and me.get("email") == "v@example.com" and me.get("photo", "").startswith("phones/")
              and open(os.path.join(d, me["photo"].split("?")[0]), "rb").read() == jpg, me)
        await A.op(pid, {"op": "whoami", "name": "Vignesh", "user": "", "email": "", "photo": "data:image/png;base64,AAAA"})
        await asyncio.sleep(1)
        me = next((x for x in link.store.d["devices"] if x["name"] == "Vignesh"), {})
        check("non-JPEG or empty photo is not stored", me.get("photo") == "" and not os.listdir(os.path.join(d, "phones")), me)
        r = await A.rpc(pid, "printer.about")
        check("printer.about returns the full printer ID", r.get("op") == "result" and r["result"].get("printer_id") == pid, r)
        tdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "timelapse"); os.makedirs(tdir, exist_ok=True)
        blob = os.urandom(700_000)
        with open(os.path.join(tdir, "e2e_test.mp4"), "wb") as fh: fh.write(blob)
        try:
            import base64 as _b
            got, off = b"", 0
            while True:
                r = await A.rpc(pid, "server.files.read", {"root": "timelapse", "path": "e2e_test.mp4", "offset": off, "length": 300_000})
                if r.get("op") != "result": break
                chunk = _b.b64decode(r["result"]["data"]); got += chunk; off += len(chunk)
                if not chunk or off >= r["result"]["size"]: break
            check("timelapse video downloads in chunks, byte for byte", got == blob, len(got))
            r = await A.rpc(pid, "server.files.read", {"root": "config", "path": "printer.cfg"})
            check("only timelapse files can be read remotely", r.get("op") == "error", r)
            r = await A.rpc(pid, "server.files.read", {"root": "timelapse", "path": "../tests/link_e2e.py"})
            check("paths outside the timelapse folder are refused", r.get("op") == "error", r)
        finally:
            os.remove(os.path.join(tdir, "e2e_test.mp4"))

        B = Phone("Phone B"); await B.connect(RELAY, "relay")
        _, r = await B.pair(uri)
        check("used QR code can't be reused", not r.get("ok") and r.get("code") == "expired", r)
        uri = qr(); _, r = await B.pair(uri)
        check("phone B pairs with a new code", r.get("ok"), r)
        C = Phone("Phone C"); await C.connect(RELAY, "relay")
        uri = qr(); _, r = await C.pair(uri)
        check("phone C pairs (3 of 3)", r.get("ok"), r)
        D = Phone("Phone D"); await D.connect(RELAY, "relay")
        uri = qr()
        check("no QR offered when 3 phones are paired", uri is None, uri)
        link.pending = {"c": f["c"], "e": time.time() + 60, "used": False}   # force a code to test the printer-side limit too
        D.printers[pid] = {"k": f["k"], "r": "", "l": "", "n": ""}
        import hmac, hashlib
        from link_phone import b64e, b64d
        await D.send(pid, {"kind": "pair", "proof": b64e(hmac.new(b64d(f["c"]), D.pub.encode(), hashlib.sha256).digest()), "name": "D"})
        r = await D.recv(pid)
        check("4th phone is refused (limit 3)", r.get("code") == "limit", r)
        link.pending = None
        r = await D.rpc(pid, "printer.objects.query")
        check("unpaired phone can't send commands", r.get("code") == "not_paired", r)

        mr.gcode("SET_GCODE_VARIABLE MACRO=_FUSED_LINK VARIABLE=request VALUE=\"'role:%s=viewer'\"" % B.pub)
        await asyncio.sleep(3)
        r = await B.rpc(pid, "printer.print.pause")
        check("viewer phone can't control", r.get("code") == "viewer", r)
        r = await B.rpc(pid, "printer.objects.query")
        check("viewer phone can still watch", r.get("op") == "result", r)

        # same phone, other path: LAN, found by key not by IP
        A2 = Phone("Phone A", bytes(A.sk)); A2.printers = dict(A.printers)
        await A2.connect("ws://127.0.0.1:%d" % fused_link.LAN_PORT, "lan")
        r = await A2.rpc(pid, "printer.objects.query")
        check("paired phone also works directly on the LAN (no re-pairing)", r.get("op") == "result", r)
        await A2.op(pid, {"op": "watch", "on": True})
        r = await A2.recv(pid, 6)
        check("live status stream", r.get("op") == "status", r)
        await A2.close()

        mr.gcode("SET_GCODE_VARIABLE MACRO=_FUSED_LINK VARIABLE=request VALUE=\"'remove:%s'\"" % A.pub)
        await asyncio.sleep(3)
        got = None
        try:
            while True:
                m = await A.recv(pid, 2)
                if m.get("op") == "unpaired" or m.get("kind") == "error":
                    got = m; break
        except asyncio.TimeoutError:
            pass
        r = await A.rpc(pid, "printer.objects.query")
        check("removed phone is told and loses access immediately", got and r.get("code") == "not_paired", (got, r))

        st = fused_link.Store(os.path.join(d, "identity.json"))
        names = sorted(x["name"] for x in st.d["devices"])
        check("pairing is saved (survives restarts)", names == ["Phone B", "Phone C"] and st.d["id"] == pid, names)
        check("identity file is private (mode 600)", oct(os.stat(os.path.join(d, "identity.json")).st_mode & 0o777) == "0o600")
        v = mr.query("gcode_macro _FUSED_LINK")["gcode_macro _FUSED_LINK"]
        check("dashboard sees printer ID and 2 phones", v.get("printer_id") == pid and len(v.get("devices") or []) == 2, v)
        for p in (A, B, C, D):
            await p.close()
    finally:
        relay and relay.terminate()
    print("\n%d/%d passed" % (sum(OK), len(OK)))
    return all(OK)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
