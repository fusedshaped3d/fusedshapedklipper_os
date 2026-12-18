"""Gantry leveling by Z motor count: Python (guard/fused_zlevel.py) and the dashboard's zLevel() must agree.

Cases are real printer layouts: Creality K1C (1 Z motor), K2 Plus (2), Voron Trident (3), Voron 2.4 (4),
a delta, and the config mistakes people make (QGL on a 3-motor printer, z_tilt on 1 motor, wrong z_positions).
"""
import json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "guard"))
from fused_zlevel import analyze

fails = 0


def check(name, cond, info=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  -> %s" % info))
    fails += 0 if cond else 1


def cfg(n, extra=None, kin="corexy", probe=True):
    s = {"printer": {"kinematics": kin}, "stepper_x": {"position_max": 300}, "stepper_y": {"position_max": 300}}
    for i in range(n):
        s["stepper_z" + (str(i) if i else "")] = {}
    if probe:
        s["probe"] = {}
    s.update(extra or {})
    return s


ZT = lambda k: {"z_tilt": {"z_positions": [[0, 0]] * k}}
CASES = [  # name, settings, expected kind, expected cmd, warnings?
    ("K1C: 1 Z motor, no leveling section", cfg(1, {"bed_mesh": {}}), "mesh_only", "", 0),
    ("K1C with a copied [z_tilt]", cfg(1, ZT(3)), "mesh_only", "", 1),
    ("1 Z motor + bed screws", cfg(1, {"screws_tilt_adjust": {}}), "screws", "SCREWS_TILT_CALCULATE", 0),
    ("K2 Plus: 2 Z motors + z_tilt", cfg(2, ZT(2)), "ztilt", "Z_TILT_ADJUST", 0),
    ("2 Z motors, nothing configured", cfg(2), "setup_needed", "", 0),
    ("Trident: 3 Z motors + z_tilt", cfg(3, ZT(3)), "ztilt", "Z_TILT_ADJUST", 0),
    ("Trident with 2 z_positions lines", cfg(3, ZT(2)), "ztilt", "Z_TILT_ADJUST", 1),
    ("QGL on a 3-motor printer", cfg(3, {"quad_gantry_level": {}}), "setup_needed", "", 1),
    ("Voron 2.4: 4 Z motors + QGL", cfg(4, {"quad_gantry_level": {}}), "qgl", "QUAD_GANTRY_LEVEL", 0),
    ("4 Z motors, fixed gantry + z_tilt", cfg(4, ZT(4)), "ztilt", "Z_TILT_ADJUST", 0),
    ("4 Z motors, nothing configured", cfg(4), "setup_needed", "", 0),
    ("Voron 2.4 without a probe", cfg(4, {"quad_gantry_level": {}}, probe=False), "qgl", "", 0),
    ("delta", cfg(1, {"stepper_a": {}}, kin="delta"), "delta", "", 0),
]

for name, s, kind, cmd, nw in CASES:
    r = analyze(s)
    check("py  " + name, (r["kind"], r["cmd"], len(r["warn"])) == (kind, cmd, nw), (r["kind"], r["cmd"], r["warn"]))

r = analyze(cfg(3))
check("py  a missing [z_tilt] comes with a 3-line z_positions example",
      r["snippet"].startswith("[z_tilt]") and len(re.findall(r"^\s+-?\d+, -?\d+$", r["snippet"].split("points:")[0], re.M)) == 3)
check("py  4 motors get a [quad_gantry_level] example", analyze(cfg(4))["snippet"].startswith("[quad_gantry_level]"))

# the dashboard's copy: pull zLevel() out of index.html and run it with node
html = open(os.path.join(HERE, "..", "dashboard", "index.html")).read()
m = re.search(r"const zLevel=\(\)=>\{.*?\n o\.ok=!!o\.cmd;return o\};", html, re.S)
check("js  zLevel() found in the dashboard", bool(m))
if m:
    js = ("let S;" + m.group(0) + "\nconst cases=" + json.dumps([[c[1]] for c in CASES]) +
          ";console.log(JSON.stringify(cases.map(([cs])=>{S={status:{configfile:{settings:cs}},objects:Object.keys(cs)};"
          "const z=zLevel();return [z.kind,z.cmd,z.warn.length]})))")
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    for (name, s, kind, cmd, nw), got in zip(CASES, out):
        check("js  " + name, tuple(got) == (kind, cmd, nw), got)

print("zlevel: %d failed" % fails)
sys.exit(1 if fails else 0)
