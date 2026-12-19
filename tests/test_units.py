"""Creality-style installs: after an update, new Fused parts are added one by one and kept only if Klipper starts."""
import json, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "guard"))
from fused_units import Units, plan

fails = 0
def check(n, c, i=""):
    global fails
    print(("ok   " if c else "FAIL ") + n + ("" if c else "  -> %s" % (i,)))
    fails += 0 if c else 1

check("plan: only parts not there and not rejected before",
      plan("[include a.cfg]\n", "[include a.cfg]\n[include b.cfg]\n[include c*.cfg]\n[include d.cfg]", ["d.cfg"]) == ["b.cfg", "c*.cfg"])

class FakeMR:                         # Klipper that rejects any config including "bad.cfg"
    def __init__(s, cfg): s.cfg, s.state, s.said, s.restarts = cfg, "ready", [], 0
    def _req(s, path, data=None, timeout=10):
        if path == "/printer/restart":
            s.restarts += 1
            s.state = "error" if "bad.cfg" in open(s.cfg).read() else "ready"
            return {}
        if path == "/server/info": return {"klippy_state": s.state}
        if path == "/printer/info": return {"state_message": "Section 'bad' is not a valid config section" if s.state == "error" else ""}
    def query(s, *o): return {"webhooks": {"state": s.state}, "print_stats": {"state": "standby"}}
    def say(s, m): s.said.append(m)

d, k = tempfile.mkdtemp(), tempfile.mkdtemp()
open(os.path.join(k, "fused.cfg"), "w").write("[include a.cfg]\n[include new.cfg]\n[include bad.cfg]\n[include x.cfg]\n")
open(os.path.join(d, "fused.cfg"), "w").write("# this printer\n[include a.cfg]\n")
json.dump({"skipped": [{"file": "x.cfg", "error": "old"}]}, open(os.path.join(d, "install.json"), "w"))
mr = FakeMR(os.path.join(d, "fused.cfg"))
u = Units(mr, d, k, wait=1, idle_poll=0)
check("device install detected", u.device_install())
check("todo skips the part rejected at install", u.todo() == ["new.cfg", "bad.cfg"], u.todo())
r = u.sync()
txt = open(os.path.join(d, "fused.cfg")).read()
check("new part added", "[include new.cfg]" in txt and r["added"] == ["new.cfg"], r)
check("rejected part taken out again", "bad.cfg" not in txt and mr.state == "ready", (txt, mr.state))
rep = json.load(open(os.path.join(d, "install.json")))
check("rejected part recorded with Klipper's message", any(s["file"] == "bad.cfg" and "not a valid" in s["error"] for s in rep["skipped"]))
check("nothing left to do afterwards", u.todo() == [])
os.remove(os.path.join(d, "fused.cfg")); os.symlink(os.path.join(k, "fused.cfg"), os.path.join(d, "fused.cfg"))
check("Pi install (link to the repo file): left alone", not Units(mr, d, k).device_install() and Units(mr, d, k).todo() == [])
print("units: %d failed" % fails)
sys.exit(1 if fails else 0)
