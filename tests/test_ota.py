"""Remote OTA job (guard/fused_ota.py) against a fake Moonraker: order, progress, completion, failures, resume."""
import json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_ota
from fused_ota import Ota

fails = 0
def ok(c, msg):
    global fails
    print(("PASS " if c else "FAIL ") + msg)
    fails += 0 if c else 1


class Err(Exception):
    def __init__(self, m, code=None):
        super().__init__(m); self.code = code


class FakeMR:
    def __init__(self, vi, printing=False, old_api=False, mr_drop=False, fail=None):
        self.vi, self.printing, self.old, self.drop, self.fail = vi, printing, old_api, mr_drop, fail
        self.calls, self.down_until = [], 0
    def query(self, *o):
        return {"print_stats": {"state": "printing" if self.printing else "standby"}}
    def _req(self, path, data=None, timeout=10):
        self.calls.append(path)
        if time.time() < self.down_until:
            raise Err("connection refused")
        if path.startswith("/machine/update/refresh"):
            return {}
        if path.startswith("/machine/update/status"):
            return {"version_info": json.loads(json.dumps(self.vi))}
        if path.startswith("/server/info"):
            return {}
        if path.startswith("/machine/update/recover"):
            self.vi["fused-os"]["is_dirty"] = False
            return "ok"
        if path.startswith("/machine/update/upgrade"):
            if self.old:
                raise Err("not found", 404)
            name = path.split("=")[1]
        elif path.startswith("/machine/update/client"):
            name = path.split("=")[1]
        elif path.startswith("/machine/update/"):
            name = path.rsplit("/", 1)[1]
        else:
            raise Err("unknown " + path, 404)
        time.sleep(0.05)
        if self.fail == name:
            raise Err("git pull failed", 500)
        v = self.vi[name]; v["version"] = v["remote_version"]
        if name == "moonraker" and self.drop:
            self.down_until = time.time() + 0.3
            raise Err("connection reset")
        return "ok"


def wait(o, secs=10):
    end = time.time() + secs
    while time.time() < end and o.progress()["state"] == "running":
        time.sleep(0.02)
    return o.progress()


def mk(vi, **kw):
    d = tempfile.mkdtemp(); repo = os.path.join(d, "fused-os"); os.makedirs(os.path.join(repo, ".git"))
    open(os.path.join(repo, "VERSION"), "w").write("0.29.8")
    evs = []; mr = FakeMR(vi, **kw)
    return Ota(mr, d, repo, notify=evs.append), mr, evs, d, repo

fused_ota.Ota._wait_moonraker.__defaults__ = (5,)
orig_sleep = time.sleep

VI = lambda: {"klipper": {"version": "v0.12.0-1", "remote_version": "v0.12.0-9"},
              "moonraker": {"version": "v0.9.3-1", "remote_version": "v0.9.3-5"},
              "fused-os": {"version": "v0.15.0-101", "remote_version": "v0.15.0-103"},
              "crowsnest": {"version": "v4.1", "remote_version": "v4.1"},
              "system": {"package_count": 12}}

# 1. full run: order, progress moves, completion + event
o, mr, evs, d, repo = mk(VI(), mr_drop=True)
time.sleep = lambda s: orig_sleep(min(s, 0.05))
t0 = time.time(); p0 = o.start()
ok(p0["state"] == "running" and time.time() - t0 < 0.5, "start answers at once (%.2fs) while the check runs in the background" % (time.time() - t0))
end = time.time() + 5
while time.time() < end and not o.progress().get("steps"):
    orig_sleep(0.01)
names = [s["name"] for s in o.progress()["steps"]]
ok(names == ["klipper", "moonraker", "fused-os"], "order klipper, moonraker, fused-os (system and up-to-date skipped): %s" % names)
seen = set()
end = time.time() + 10
while time.time() < end and o.progress()["state"] == "running":
    seen.add(o.progress()["pct"]); orig_sleep(0.01)
p = o.progress()
ok(p["state"] == "done" and p["pct"] == 100, "finishes at 100%%: %s %s" % (p["state"], p["pct"]))
ok(len(seen) >= 2, "progress moved through %d values" % len(seen))
ok(evs and evs[-1]["event"] == "update_done", "update_done event sent: %s" % evs[-1:])
ok("Update completed" in p["msg"], "message says completed: " + p["msg"])
ok(any("/server/info" in c for c in mr.calls), "waited for Moonraker after its restart")
ok(json.load(open(os.path.join(d, "fused_ota.json")))["state"] == "done", "state saved to file")
ok(sum(1 for c in mr.calls if c == "/server/database/item") >= 3, "progress mirrored to Moonraker's database for the printer screens (%d posts)" % sum(1 for c in mr.calls if c == "/server/database/item"))

# 2. printing: refused
o, mr, evs, d, repo = mk(VI(), printing=True)
try:
    o.start(); ok(False, "refuses while printing")
except ValueError as e:
    ok("printing" in str(e), "refuses while printing")

# 3. dirty fused-os repo: recovered, then updated
vi = VI(); vi["fused-os"]["is_dirty"] = True
o, mr, evs, d, repo = mk(vi); o.start(); p = wait(o)
ok(p["state"] == "done" and any("recover?name=fused-os" in c for c in mr.calls), "dirty repo reset then updated")

# 4. old Moonraker API (404 on upgrade) falls back
o, mr, evs, d, repo = mk(VI(), old_api=True); o.start(); p = wait(o)
ok(p["state"] == "done" and any(c == "/machine/update/klipper" for c in mr.calls) and any("client?name=fused-os" in c for c in mr.calls), "old Moonraker endpoints used")

# 5. failure reported
o, mr, evs, d, repo = mk(VI(), fail="klipper"); o.start(); p = wait(o)
ok(p["state"] == "failed" and "git pull failed" in p["msg"] and evs[-1]["event"] == "update_failed", "failure reported: " + p["msg"])
ok(p["steps"][0]["state"] == "failed", "failed step marked")

# 6. nothing to update
vi = {"klipper": {"version": "a", "remote_version": "a"}}
o, mr, evs, d, repo = mk(vi); o.start(); p = wait(o)
ok(p["state"] == "done" and "up to date" in p["msg"], "already up to date")

# 7. second start while running returns the same job
o, mr, evs, d, repo = mk(VI()); a = o.start(); b = o.start()
ok(a["started"] == b["started"], "second start joins the running job"); wait(o)

# 8. resume after Fused OS restarted the service
o, mr, evs, d, repo = mk(VI())
o.job = {"state": "running", "t": time.time(), "started": time.time(), "pending_from": "0.29.8",
         "steps": [{"name": "klipper", "state": "done"}, {"name": "moonraker", "state": "done"}, {"name": "fused-os", "state": "running"}]}
o._save(); open(os.path.join(repo, "VERSION"), "w").write("0.30.0")
o2 = Ota(mr, d, repo, notify=evs.append); o2.resume()
ok(o2.progress()["state"] == "done" and evs[-1]["event"] == "update_done", "resume finishes the job after restart")
# 8b. resume with no version change -> failed
open(os.path.join(repo, "VERSION"), "w").write("0.29.8"); o.job["state"] = "running"; o.job["steps"][2]["state"] = "running"; o._save()
o3 = Ota(mr, d, repo, notify=evs.append); o3.resume()
ok(o3.progress()["state"] == "failed", "resume reports no version change as failed")

# 9. a slow GitHub check does not block start
class SlowMR(FakeMR):
    def _req(self, path, data=None, timeout=10):
        if "refresh" in path:
            orig_sleep(1.0)
        return FakeMR._req(self, path, data, timeout)
d = tempfile.mkdtemp(); repo = os.path.join(d, "fused-os"); os.makedirs(os.path.join(repo, ".git")); open(os.path.join(repo, "VERSION"), "w").write("0.29.8")
o = Ota(SlowMR(VI()), d, repo, notify=lambda e: None); t0 = time.time(); p = o.start()
ok(time.time() - t0 < 0.3 and p["msg"] == "Checking for updates" and p["pct"] > 0, "slow check: start returns in %.2fs showing 'Checking for updates'" % (time.time() - t0))
ok(wait(o)["state"] == "done", "slow check still completes")

# 10. automatic check: announces once per new version, never installs
o, mr, evs, d, repo = mk(VI())
a = o._announce(); b = o._announce()
ok(a and [e["event"] for e in evs].count("update_available") == 1, "update_available pushed once per version: %s" % [e.get("detail") for e in evs])
ok(not any("/machine/update/upgrade" in c or "/machine/update/client" in c for c in mr.calls), "the check never installs anything")
mr.vi["fused-os"]["remote_version"] = "v0.15.0-110"; o._announce()
ok([e["event"] for e in evs].count("update_available") == 2, "a newer version is announced again")

time.sleep = orig_sleep
print("ota: %d failed" % fails)
sys.exit(1 if fails else 0)
