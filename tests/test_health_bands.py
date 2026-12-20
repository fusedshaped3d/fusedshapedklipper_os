"""Fixed safe ranges: Pi 15-60 °C, mainboard up to 65 °C, toolhead boards (EBB) up to 70 °C, MCU load under 30 %."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_health as h
fails = 0
def ok(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += 0 if c else 1
def ser(vals): return [[i * 600, v, i * 0.5] for i, v in enumerate(vals)]
calm = [41, 42, 41, 42, 41, 42, 41, 42, 41, 42, 41, 42]
for key, tail, want in [
    ("host.cpu_temp", [55, 57, 58], "watch"),          # far above its usual 41 °C but inside 15-60: never an alert
    ("host.cpu_temp", [45, 44, 46], "ok"),
    ("host.cpu_temp", [66, 67, 66], "watch"),
    ("host.cpu_temp", [74, 75, 76], "warn"),
    ("host.cpu_temp", [82, 83, 84], "fail"),
    ("temp.tool.EBB36", [62, 64, 66], "watch"),        # EBB near the hotend: 66 °C is fine
    ("temp.tool.EBB36", [84, 85, 86], "warn"),
    ("temp.mcu.mcu_temp", [70, 71, 72], "watch"),
    ("temp.mcu.mcu_temp", [88, 88, 89], "fail"),
]:
    r = h.analyse(key, ser(calm + tail))
    ok(r["state"] == want, "%s %s -> %s (want %s), normal %s" % (key, tail[-1], r["state"], want, r.get("normal")))
    if want in ("ok", "watch"):
        ok(r["state"] not in ("warn", "fail"), "  no alert inside the safe range")
r = h.analyse("mcu.EBB.load", ser([0.04] * 12 + [0.5, 0.6, 0.7]))
ok(r["state"] in ("ok", "watch"), "MCU load 0.7%% vs baseline 0.04%% is not an alert (%s)" % r["state"])
r = h.analyse("mcu.EBB.load", ser([0.04] * 12 + [90, 91, 90.6]))
ok(r["state"] == "fail" and r["normal"] == "under 30 %", "MCU load 90%% is a real problem (%s, normal %s)" % (r["state"], r["normal"]))
for n, t, k in [("EBB36", "", "tool"), ("raspberry_pi", "", "host"), ("rpi", "", "host"), ("x", "temperature_host", "host"),
                ("mcu_temp", "temperature_mcu", "mcu"), ("octopus", "", "mcu"), ("chamber", "", ""), ("sb2209", "", "tool"), ("nitehawk_temp", "", "tool")]:
    ok(h.board_kind(n, t) == k, "sensor %s/%s -> %s" % (n, t or "-", h.board_kind(n, t) or "not a board"))
print("health bands: %d failed" % fails); sys.exit(1 if fails else 0)
