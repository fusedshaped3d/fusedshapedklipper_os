"""Config backups: what is saved, symlinks left alone, restore with a safety copy, pruning, requests."""
import os, sys, tempfile, time, zipfile, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_backup
from fused_backup import Backup
fails = 0
def ok(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += 0 if c else 1
class MR:
    def __init__(s): s.vars = {"request": "", "every_h": 24, "keep": 3, "last": 0}; s.calls = []; s.state = "standby"
    def query(s, *o):
        r = {}
        if "print_stats" in o: r["print_stats"] = {"state": s.state}
        if "gcode_macro _FUSED_BACKUP" in o: r["gcode_macro _FUSED_BACKUP"] = dict(s.vars)
        return r
    def gcode(s, g):
        import shlex
        if g.startswith("SET_GCODE_VARIABLE"):
            kv = dict(x.split("=", 1) for x in shlex.split(g)[1:])
            import ast
            try: v = ast.literal_eval(kv["VALUE"])
            except Exception: v = kv["VALUE"]
            s.vars[kv["VARIABLE"]] = v
    def _req(s, path, data=None, timeout=10): s.calls.append(path); return {}
fused_backup.time.sleep = lambda x: None
import fused_guard
T = tempfile.mkdtemp(); conf = os.path.join(T, "config"); repo = os.path.join(T, "fused-os-klipper"); os.makedirs(conf); os.makedirs(repo)
open(os.path.join(repo, "fused_led.cfg"), "w").write("REPO FILE")
os.symlink(repo, os.path.join(conf, "fused"))                       # like a Pi install: config/fused -> Fused OS
open(os.path.join(conf, "printer.cfg"), "w").write("[printer]\nkinematics: corexy\n")
open(os.path.join(conf, "moonraker.conf"), "w").write("[server]\n")
os.makedirs(os.path.join(conf, "toolchanger")); open(os.path.join(conf, "toolchanger", "t0.cfg"), "w").write("T0")
open(os.path.join(conf, "big.mp4"), "w").write("x")
mr = MR(); b = Backup({}, mr, os.path.join(conf, "fused"))
ok(b.conf == conf, "config folder found through the fused symlink")
fs = b.files()
ok("printer.cfg" in fs and os.path.join("toolchanger", "t0.cfg") in fs, "backs up the config files: %s" % fs)
ok(not any(f.startswith("fused") for f in fs) and "big.mp4" not in fs, "leaves out the Fused OS symlink and videos")
name, n = b.backup("manual")
z = zipfile.ZipFile(os.path.join(conf, "fused_backups", name)); ok("printer.cfg" in z.namelist() and "FUSED_BACKUP.json" in z.namelist(), "zip written: %s" % name)
# change config, then restore
open(os.path.join(conf, "printer.cfg"), "w").write("BROKEN")
open(os.path.join(repo, "fused_led.cfg"), "w").write("REPO FILE")
changed, safety = b.restore(name)
ok(open(os.path.join(conf, "printer.cfg")).read().startswith("[printer]") and changed == ["printer.cfg"], "restore puts printer.cfg back (changed: %s)" % changed)
ok(safety.startswith("before-") and os.path.exists(os.path.join(conf, "fused_backups", safety)), "safety copy made first: %s" % safety)
ok(open(os.path.join(repo, "fused_led.cfg")).read() == "REPO FILE", "Fused OS folder untouched")
# malicious zip: path traversal and writing through the symlink
evil = os.path.join(conf, "fused_backups", "manual-evil.zip")
with zipfile.ZipFile(evil, "w") as e:
    e.writestr("../outside.txt", "x"); e.writestr("fused/fused_led.cfg", "HACK"); e.writestr("printer.cfg", "[printer]\nkinematics: corexy\n")
b.restore("manual-evil.zip")
ok(not os.path.exists(os.path.join(T, "outside.txt")) and open(os.path.join(repo, "fused_led.cfg")).read() == "REPO FILE", "unsafe paths in a zip are ignored")
mr.state = "printing"
try: b.restore(name); ok(False, "refuses during a print")
except ValueError: ok(True, "refuses during a print")
mr.state = "standby"
# requests through the macro
mr.vars["request"] = "now"; b.tick(); ok(mr.vars["state"] == "done" and mr.vars["request"] == "" and mr.vars["list"], "Backup now from the dashboard/app: %s" % mr.vars["msg"])
open(os.path.join(conf, "printer.cfg"), "w").write("CHANGED AGAIN"); mr.vars["request"] = "restore:" + name; b.tick(); ok("Restored" in mr.vars["msg"] and "/printer/restart" in mr.calls, "restore request restarts Klipper")
mr.vars["request"] = "restore:nope.zip"; b.tick(); ok(mr.vars["state"] == "error", "unknown backup reported: %s" % mr.vars["msg"])
mr.vars["request"] = "every:12"; b.tick(); ok(mr.vars["every_h"] == 12, "interval set")
# automatic + pruning (keep 3 auto)
for i in range(5):
    b.backup("auto"); time.sleep(0) ; os.utime(os.path.join(conf, "fused_backups", sorted(f for f in os.listdir(os.path.join(conf, "fused_backups")) if f.startswith("auto"))[-1]), (1000 + i, 1000 + i))
autos = [x for x in b.listing() if x["kind"] == "auto"]
ok(len(autos) == 3, "keeps the last 3 automatic backups (%d)" % len(autos))
mr.vars["last"] = 0; b.last_auto = 0; before = len(b.listing()); b.tick()
ok(any(x["kind"] == "auto" for x in b.listing()) and mr.vars["last"] > 0, "automatic backup runs when due")
print("backup: %d failed" % fails); sys.exit(1 if fails else 0)
