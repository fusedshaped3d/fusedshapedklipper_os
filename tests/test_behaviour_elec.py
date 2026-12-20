"""Electronics behaviour: a Pi warmer than its usual but inside 15-60 °C is not a warning; above 60 °C it is."""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
from fused_behaviour import Behaviour
fails = 0
def ok(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += 0 if c else 1
def run(name, temps, amb=25):
    ev = []
    b = Behaviour(tempfile.mkdtemp(), lambda part, sev, title, detail, key=None, cooldown=0: ev.append((part, title, detail)) or True)
    o = "temperature_sensor " + name
    t = 0
    for T in temps:
        t += 10
        b.update({o: {"temperature": T}, "temperature_sensor chamber": {"temperature": amb}}, [o, "temperature_sensor chamber"], t, False, amb)
    return ev
calm = [39 + (i % 3) * 0.3 for i in range(400)]
ev = run("raspberry_pi", calm + [52 + (i % 2) * 0.2 for i in range(300)])
ok(not ev, "Pi 39 -> 52 °C (warmer than usual, inside 15-60): no warning %s" % ev[:1])
ev = run("raspberry_pi", calm + [72 + (i % 2) * 0.2 for i in range(300)])
ok(ev and "above its normal range (up to 60" in ev[0][2], "Pi at 72 °C: warning with the normal range (%s)" % (ev[0][2][:70] if ev else "none"))
ev = run("EBB36", calm + [66 + (i % 2) * 0.2 for i in range(300)])
ok(not ev, "EBB at 66 °C (toolhead board, normal up to 70): no warning")
print("behaviour electronics: %d failed" % fails); sys.exit(1 if fails else 0)
