"""Fused Guard on a helper device (Pi/PC) talking to a printer over the network (Creality K1C/K2, Snapmaker...).
A small fake Moonraker on 127.0.0.2 plays the printer: the Range service must download the G-code,
build the range file locally, upload it to the printer and start it there; Revive must restart Klipper
through Moonraker instead of systemctl."""
import json, os, sys, tempfile, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "guard")); sys.path.insert(0, HERE)
import ast
_src = open(os.path.join(HERE, "test_range.py")).read(); _ns = {}
_tree = ast.parse(_src); _tree.body = [n for n in _tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) or (isinstance(n, ast.FunctionDef) and n.name == "orca")]
exec(compile(_tree, "test_range.py", "exec"), _ns); orca = _ns["orca"]
from fused_guard import Moonraker
from fused_range import Range
from fused_revive import Revive

FILES = {"benchy.gcode": orca(30).encode()}
GOT = {"upload": None, "start": None, "gcode": [], "restart": []}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def ok(self, res, raw=None):
        b = raw if raw is not None else json.dumps({"result": res}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
        if u.path == "/server/files/metadata":
            return self.ok({"size": len(FILES[q["filename"][0]])})
        if u.path.startswith("/server/files/gcodes/"):
            return self.ok(None, FILES[urllib.parse.unquote(u.path[len("/server/files/gcodes/"):])])
        if u.path == "/server/info":
            return self.ok({"klippy_state": "ready"})
        self.ok({})
    def do_POST(self):
        u = urllib.parse.urlparse(self.path); n = int(self.headers.get("Content-Length") or 0); body = self.rfile.read(n)
        if u.path == "/server/files/upload":
            GOT["upload"] = body; return self.ok({"item": {"path": "fused_range/x.gcode"}})
        if u.path == "/printer/print/start":
            GOT["start"] = json.loads(body)["filename"]; return self.ok("ok")
        if u.path == "/printer/gcode/script":
            GOT["gcode"].append(json.loads(body)["script"]); return self.ok("ok")
        if u.path in ("/machine/services/restart", "/printer/firmware_restart"):
            GOT["restart"].append(u.path + ("?" + u.query if u.query else "")); return self.ok("ok")
        self.ok({})

srv = ThreadingHTTPServer(("127.0.0.2", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
mr = Moonraker("http://127.0.0.2:%d" % srv.server_address[1])
fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name); fails += 0 if cond else 1

check("helper device is seen as remote", mr.remote is True)
check("local printer is not remote", Moonraker("http://127.0.0.1:7125").remote is False)
d = tempfile.mkdtemp()
r = Range({"gcode_dir": "/nonexistent"}, mr, d)
r.handle("scan|benchy.gcode")
check("G-code downloaded from the printer", os.path.isfile(os.path.join(d, "remote_gcodes", "benchy.gcode")))
check("scan result published", any("VARIABLE=scan" in g for g in GOT["gcode"]))
r.handle("build|2||resume|1|benchy.gcode")
up = GOT["upload"] or b""
check("range file uploaded to the printer", b'name="path"\r\n\r\nfused_range' in up and b"FUSED_RANGE_START" in up)
check("range file started on the printer", (GOT["start"] or "").startswith("fused_range/benchy__L2-"))
check("no local copy left behind", not os.listdir(os.path.join(d, "remote_out")))
rv = Revive({}, mr, d)
rv._systemctl("klipper")
check("Revive restarts Klipper through Moonraker", any("service=klipper" in x for x in GOT["restart"]))
print("remote:", fails, "failed"); sys.exit(1 if fails else 0)
