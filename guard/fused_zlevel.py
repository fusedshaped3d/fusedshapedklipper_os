"""Fused OS: which gantry/bed leveling a printer can do, worked out from its Z motors.

Printers differ a lot here:
  1 Z motor   Creality K1 / K1C / K1 Max, Ender-3, Bambu-style beds on one motor + belt: the bed can't be
              tilted by motors. Leveling = bed mesh (and SCREWS_TILT_CALCULATE when the bed has screws).
  2 Z motors  Creality K2 Plus, Prusa-style X gantries, dual-Z Enders: Z_TILT_ADJUST with 2 points.
  3 Z motors  Voron Trident, RatRig V-Core, K1 Max-style kinematic beds with 3 motors: Z_TILT_ADJUST, 3 points.
  4 Z motors  Voron 2.4 (flying gantry): QUAD_GANTRY_LEVEL. A fixed gantry with a 4-screw bed: Z_TILT_ADJUST.
  delta       no gantry leveling (DELTA_CALIBRATE instead).
It also catches config mistakes: [quad_gantry_level] on a printer without 4 Z motors, z_positions that
don't match the number of motors, leveling configured but no probe.

The dashboard has the same rules in JavaScript (zLevel() in dashboard/index.html); tests/test_zlevel.py
keeps both in step.
"""
import re

PROBES = ("probe", "bltouch", "smart_effector", "probe_eddy_current", "cartographer", "beacon", "scanner")


def _num(v, d=0.0):
    try:
        return float(v)
    except Exception:
        return d


def _points(v):
    """z_positions / points from configfile settings: list of [x, y] or a text block."""
    if isinstance(v, (list, tuple)):
        return [p for p in v if isinstance(p, (list, tuple)) and len(p) >= 2]
    if isinstance(v, str):
        return [l for l in re.split(r"[\n;]", v) if l.strip()]
    return []


def z_motors(settings, objects=()):
    names = {k for k in settings if re.match(r"^stepper_z\d*$", k)}
    names |= {o for o in objects if re.match(r"^stepper_z\d*$", o)}
    return sorted(names, key=lambda n: int(n[9:] or -1))


def snippet(kind, n, settings):
    sx, sy = settings.get("stepper_x", {}), settings.get("stepper_y", {})
    mx, my = _num(sx.get("position_max"), 300), _num(sy.get("position_max"), 300)
    r = lambda v: int(round(v))
    if kind == "qgl":
        return ("[quad_gantry_level]\n# corners of the gantry where it meets the Z belts/screws - measure yours\n"
                "gantry_corners:\n  -60, -10\n  %d, %d\npoints:\n  50, 25\n  50, %d\n  %d, %d\n  %d, 25\n"
                "speed: 100\nhorizontal_move_z: 10\nretries: 5\nretry_tolerance: 0.0075\nmax_adjust: 10"
                % (r(mx + 60), r(my + 60), r(my - 75), r(mx - 50), r(my - 75), r(mx - 50)))
    if n == 2:
        zp = [(-50, my / 2), (mx + 50, my / 2)]
        pts = [(30, my / 2), (mx - 30, my / 2)]
    elif n == 3:
        zp = [(-50, 18), (mx / 2, my + 50), (mx + 50, 18)]
        pts = [(30, 5), (mx / 2, my - 30), (mx - 30, 5)]
    else:
        zp = [(-50, -50), (-50, my + 50), (mx + 50, my + 50), (mx + 50, -50)][:n]
        pts = [(30, 30), (30, my - 30), (mx - 30, my - 30), (mx - 30, 30)][:n]
    f = lambda ps: "\n".join("  %d, %d" % (r(x), r(y)) for x, y in ps)
    return ("[z_tilt]\n# where each Z lead screw / belt is (one line per Z motor, same order as stepper_z, z1...)\n"
            "z_positions:\n%s\npoints:\n%s\nspeed: 150\nhorizontal_move_z: 10\nretries: 5\nretry_tolerance: 0.0075"
            % (f(zp), f(pts)))


def analyze(settings, objects=()):
    settings = settings or {}
    objs = set(objects or ())
    sect = set(settings) | objs
    kin = str(settings.get("printer", {}).get("kinematics", "")).lower()
    motors = z_motors(settings, objs)
    n = len(motors)
    probe = any(s.split(" ")[0] in PROBES for s in sect)
    qgl, zt = "quad_gantry_level" in sect, ("z_tilt" in sect or "z_tilt_ng" in sect)
    screws = "screws_tilt_adjust" in sect
    out = {"motors": n, "names": motors, "kin": kin, "probe": probe, "kind": "none", "cmd": "", "ok": False,
           "title": "Gantry leveling", "detail": "", "need": "", "warn": [], "snippet": ""}
    w = out["warn"]
    if "delta" in kin:
        out.update(kind="delta", detail="Delta printer: no gantry to level",
                   need="Deltas use DELTA_CALIBRATE instead ([delta_calibrate])")
        return out
    if n == 0:
        out.update(detail="No Z motor found in the configuration", need="a [stepper_z] section")
        return out
    if qgl and n != 4:
        w.append("[quad_gantry_level] needs 4 Z motors but this printer has %d. Remove it%s." %
                 (n, " and use [z_tilt]" if n in (2, 3) else ""))
    if zt and n == 1:
        w.append("[z_tilt] needs at least 2 Z motors but this printer has 1. Remove it (the bed mesh does the leveling).")
    if zt and n >= 2:
        zp = _points((settings.get("z_tilt") or settings.get("z_tilt_ng") or {}).get("z_positions"))
        if zp and len(zp) != n:
            w.append("[z_tilt] z_positions has %d lines but there are %d Z motors (one line per motor)." % (len(zp), n))
    # pick what to run
    if n == 4 and qgl:
        out.update(kind="qgl", cmd="QUAD_GANTRY_LEVEL", title="Quad gantry level",
                   detail="4 Z motors (flying gantry): levels the gantry at its 4 corners")
    elif n >= 2 and zt:
        out.update(kind="ztilt", cmd="Z_TILT_ADJUST", title="Z tilt adjust",
                   detail="%d Z motors: each one is moved until the %s is level" % (n, "gantry" if n == 2 else "bed"))
    elif n >= 2:
        k = "qgl" if n == 4 else "ztilt"
        out.update(kind="setup_needed",
                   detail="%d Z motors but no leveling configured" % n,
                   need="[quad_gantry_level] (flying gantry, Voron 2.4) or [z_tilt] (fixed gantry, moving bed)" if n == 4
                   else "[z_tilt] with one z_positions line per Z motor",
                   snippet=snippet(k, n, settings))
    elif screws:
        out.update(kind="screws", cmd="SCREWS_TILT_CALCULATE", title="Bed screws",
                   detail="1 Z motor: the probe measures each bed screw and tells you how far to turn it")
    else:
        out.update(kind="mesh_only", detail="1 Z motor: the bed can't be tilted by a motor; the bed mesh does the leveling",
                   need="nothing - this printer doesn't need gantry leveling")
    if out["cmd"] and not probe:
        out.update(cmd="", need="a bed probe (leveling measures the bed with it)")
    out["ok"] = bool(out["cmd"])
    return out
