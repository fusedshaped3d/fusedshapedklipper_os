"""Lock-screen notifications: quiet progress every 5 %, one per print updating in place, alerts separate, full text."""
import asyncio, configparser, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_link
fails = 0
def ok(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += 0 if c else 1
class MR:
    url = "http://127.0.0.1:7125"
    def query(self, *o): return {}
    def webcams(self): return []
cp = configparser.ConfigParser(); cp.read_dict({"guard": {"link_relay": "off", "link_lan": "false"}})
L = fused_link.Link(cp["guard"], MR(), tempfile.mkdtemp())
def st(ps, prog=0.0, dur=0, layer=None):
    s = {"print_stats": {"state": ps, "filename": "benchy_PLA.gcode", "print_duration": dur, "info": {"current_layer": layer, "total_layer": 200} if layer else {}},
         "virtual_sdcard": {"progress": prog}, "webhooks": {"state": "ready"}}
    return s
evs = []
evs += L.events_from(st("standby"))
evs += L.events_from(st("printing", 0.01, 30, 1))
for i in range(1, 101):
    evs += L.events_from(st("printing", i / 100, i * 60, i * 2))
evs += L.events_from(st("complete", 1.0, 6000, 200))
prog = [e for e in evs if e["event"] == "print_progress"]
ok(len(prog) == 19, "19 progress updates (every 5 %%): %d" % len(prog))
ok("45% done" in prog[8]["detail"] and "layer 90/200" in prog[8]["detail"] and "left" in prog[8]["detail"], "progress text: %s" % prog[8]["detail"])
ok(evs[0]["event"] == "print_started" and evs[-1]["event"] == "print_complete", "started and finished events")
# what goes to the relay
sent = []
async def rs(m): sent.append(m)
L.relay_send = rs; L.relay_ws = object(); L.store.d["devices"] = [{"key": "DEV1", "name": "phone"}]
L.seal = lambda dev, obj: "sealed"
async def go():
    for e in (prog[0], {"event": "print_complete", "file": "benchy_PLA.gcode"}, {"event": "guard_alert", "detail": "Spaghetti 82%"}, {"event": "klipper_error", "detail": "MCU 'EBB' I2C ..."}):
        await L.notify(dict(e, printer="v1"))
asyncio.run(go())
p, c, a, k = sent
ok(p["quiet"] and p["tag"] == "print" and "benchy" in p["body"], "progress is silent, tagged 'print' (replaced in place): %s | %s" % (p["title"], p["body"]))
ok(c["tag"] == "print" and not c["quiet"] and c["title"] == "v1: Print finished", "finished replaces the progress notification, with sound")
ok(a["high"] and k["high"] and a["tag"] != k["tag"] and a["tag"] != "print", "alerts are high priority and each its own notification (%s, %s)" % (a["tag"], k["tag"]))
print("push progress: %d failed" % fails); sys.exit(1 if fails else 0)
