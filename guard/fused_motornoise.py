#!/usr/bin/env python3
"""Fused OS motor noise tuning (like Bambu's motor noise cancellation).

Measures how much the X/Y motors vibrate at different speeds with the accelerometer,
tries a small grid of safe TMC chopper settings, keeps the quietest one that raises no
driver fault and loses no steps, and saves it for this machine in
config/fused/motor_noise.cfg (included by fused.cfg). The previous file is kept as
motor_noise.cfg.prev for Undo.

Never changes run current, microsteps, sense resistor, stealthChop threshold or homing.

  - TMC Autotune installed (autotune_tmc objects): candidates go through AUTOTUNE_TMC
    (tbl, toff, extra_hysteresis), because autotune rewrites raw fields at every start.
  - Otherwise: SET_TMC_FIELD on toff / hstrt / hend / tbl (+ tpfd on TMC5160/2240) in
    spreadCycle, or pwm_freq in stealthChop.
  - Standalone drivers (no UART/SPI) and machines without an accelerometer are skipped.
"""
import glob, logging, math, os, re, shutil, time

log = logging.getLogger("fused-motornoise")
TMC = ("tmc2209", "tmc2208", "tmc2130", "tmc5160", "tmc2240", "tmc2660")
FAULTS = ("ot", "otpw", "s2ga", "s2gb", "s2vsa", "s2vsb", "ola", "olb")
FIELDS = {"tmc2209": ("toff", "hstrt", "hend", "tbl"), "tmc2208": ("toff", "hstrt", "hend", "tbl"),
          "tmc2130": ("toff", "hstrt", "hend", "tbl"), "tmc2660": ("toff", "hstrt", "hend", "tbl"),
          "tmc5160": ("toff", "hstrt", "hend", "tbl", "tpfd"), "tmc2240": ("toff", "hstrt", "hend", "tbl", "tpfd")}
# spreadCycle grid: safe values only (toff never 0 = driver off; hstrt+hend kept moderate)
RAW_GRID = [dict(toff=3, hstrt=4, hend=1, tbl=1), dict(toff=4, hstrt=5, hend=2, tbl=2), dict(toff=5, hstrt=3, hend=3, tbl=2),
            dict(toff=4, hstrt=2, hend=4, tbl=1), dict(toff=3, hstrt=6, hend=0, tbl=3), dict(toff=3, hstrt=1, hend=6, tbl=2),
            dict(toff=4, hstrt=4, hend=0, tbl=1)]
AUTO_GRID = [dict(extra_hysteresis=1), dict(extra_hysteresis=2), dict(extra_hysteresis=3), dict(tbl=1),
             dict(tbl=1, extra_hysteresis=1), dict(tbl=1, extra_hysteresis=2), dict(toff=4), dict(toff=4, extra_hysteresis=1)]
STEALTH_GRID = [dict(pwm_freq=0), dict(pwm_freq=1), dict(pwm_freq=2), dict(pwm_freq=3)]


def rms_csv(path):
    """Vibration level of one accelerometer recording (mm/s² RMS, mean removed)."""
    xs, ys, zs = [], [], []
    for line in open(path):
        if not line or line[0] == "#":
            continue
        p = line.split(",")
        if len(p) >= 4:
            try:
                xs.append(float(p[1])); ys.append(float(p[2])); zs.append(float(p[3]))
            except ValueError:
                pass
    n = len(xs)
    if n < 20:
        raise RuntimeError("accelerometer recording too short")
    mx, my, mz = sum(xs) / n, sum(ys) / n, sum(zs) / n
    return math.sqrt(sum((x - mx) ** 2 + (y - my) ** 2 + (z - mz) ** 2 for x, y, z in zip(xs, ys, zs)) / n)


class MotorNoise:
    def __init__(self, mr, data_dir, objs, cfgset, console, cancelled, progress=lambda m: None, mcu_after=None):
        self.mr, self.dir, self.objs, self.cs = mr, data_dir, objs, cfgset
        self.console, self.cancelled, self.progress, self.mcu_after = console, cancelled, progress, mcu_after
        self.G = mr.gcode
        self.tmp = "/tmp"

    # ------------------------------------------------------------ discovery
    def drivers(self):
        out = []
        for o in self.objs:
            chip, _, st = o.partition(" ")
            if chip in TMC and re.match(r"stepper_[xy]\d*$", st):
                out.append((chip, st))
        return out

    def accel_chip(self):
        rt = self.cs.get("resonance_tester") or {}
        chip = rt.get("accel_chip") or rt.get("accel_chip_x")
        if chip:
            return chip.strip()
        for o in self.objs:
            if o.split(" ")[0] in ("adxl345", "lis2dw", "lis3dh", "mpu9250", "icm20948"):
                return o
        return None

    def groups(self, drv):
        kin = str((self.cs.get("printer") or {}).get("kinematics", "corexy")).lower()
        if kin.startswith(("corexy", "corexz", "hybrid_corexy", "limited_corexy")):
            return {"xy": {"drivers": drv, "axes": "xy"}}
        g = {}
        for a in "xy":
            d = [x for x in drv if x[1].startswith("stepper_" + a)]
            if d:
                g[a] = {"drivers": d, "axes": a}
        return g

    # ------------------------------------------------------------ driver fields
    def read_fields(self, chip, stepper):
        mark = "FUSED_MN_DUMP_%d" % int(time.time() * 1000)
        self.G("RESPOND MSG=%s\nDUMP_TMC STEPPER=%s" % (mark, stepper)); time.sleep(.3)
        lines = self.console(250)
        i = max((k for k, l in enumerate(lines) if mark in l), default=None)
        out = {}
        for l in (lines[i:] if i is not None else []):
            for f in ("toff", "hstrt", "hend", "tbl", "tpfd", "pwm_freq"):
                m = re.search(r"\b%s=(\d+)" % f, l)
                if m and f not in out:
                    out[f] = int(m.group(1))
        return out

    def faults(self, drv):
        q = self.mr.query(*["%s %s" % d for d in drv])
        bad = []
        for k, v in q.items():
            ds = (v or {}).get("drv_status") or {}
            bad += ["%s %s" % (k.split(" ")[-1], f) for f in FAULTS if ds.get(f)]
        return bad

    def apply(self, mode, drv, cand, orig):
        for chip, st in drv:
            if mode == "autotune":
                base = self.auto_base(st)
                base.update(cand)
                self.G("AUTOTUNE_TMC STEPPER=%s %s" % (st, " ".join("%s=%s" % (k.upper(), v) for k, v in sorted(base.items()))))
            else:
                ok = FIELDS.get(chip, ()) + ("pwm_freq",)
                for f, v in cand.items():
                    if f in ok and (f in orig.get(st, {}) or f != "tpfd"):
                        self.G("SET_TMC_FIELD STEPPER=%s FIELD=%s VALUE=%d" % (st, f, v))

    def auto_base(self, st):
        s = self.cs.get("autotune_tmc " + st) or {}
        b = {}
        for k, d in (("extra_hysteresis", 0), ("tbl", 2), ("toff", 0)):
            try:
                b[k] = int(float(s.get(k, d)))
            except (TypeError, ValueError):
                b[k] = d
        return b

    def restore(self, mode, drv, orig):
        try:
            if mode == "autotune":
                for _, st in drv:
                    self.G("AUTOTUNE_TMC STEPPER=%s %s" % (st, " ".join("%s=%s" % (k.upper(), v) for k, v in sorted(self.auto_base(st).items()))))
            for chip, st in drv:                     # raw registers exactly as they were before the test
                for f, v in (orig.get(st) or {}).items():
                    if f != "toff" or v > 0:
                        self.G("SET_TMC_FIELD STEPPER=%s FIELD=%s VALUE=%d" % (st, f, v))
        except Exception as e:
            log.warning("restore failed: %s (a FIRMWARE_RESTART restores the config values)", e)

    # ------------------------------------------------------------ measuring
    def sweep(self, chip, axes, speeds, tag):
        th = self.mr.query("toolhead")["toolhead"]
        ax = th.get("axis_maximum") or [300, 300]
        mn = th.get("axis_minimum") or [0, 0]
        cx, cy = (ax[0] + mn[0]) / 2, (ax[1] + mn[1]) / 2
        cname = chip.split(" ")[-1]
        curve = []
        for sp in speeds:
            vals = []
            for a in axes:
                half = min(60.0, (ax["xy".index(a)] - mn["xy".index(a)]) * .2)
                name = "fmn_%s_%s_%d" % (tag, a, sp)
                for f in glob.glob(os.path.join(self.tmp, "*%s.csv" % name)):
                    os.remove(f)
                p1 = ("X%.1f Y%.1f" % (cx - half, cy)) if a == "x" else ("X%.1f Y%.1f" % (cx, cy - half))
                p2 = ("X%.1f Y%.1f" % (cx + half, cy)) if a == "x" else ("X%.1f Y%.1f" % (cx, cy + half))
                self.G("G90\nG0 %s F9000\nM400" % p1)
                self.G("ACCELEROMETER_MEASURE CHIP=%s NAME=%s" % (cname, name))
                self.G("\n".join("G1 %s F%d\nG1 %s F%d" % (p2, sp * 60, p1, sp * 60) for _ in range(2)) + "\nM400")
                self.G("ACCELEROMETER_MEASURE CHIP=%s NAME=%s" % (cname, name))
                f = None
                for _ in range(40):
                    m = glob.glob(os.path.join(self.tmp, "*%s.csv" % name))
                    if m:
                        f = m[0]; time.sleep(.3); break
                    time.sleep(.25)
                if not f:
                    raise RuntimeError("accelerometer did not write a recording (check the accelerometer cable)")
                vals.append(rms_csv(f))
                try:
                    os.remove(f)
                except OSError:
                    pass
            curve.append([sp, round(sum(vals) / len(vals), 1)])
        return curve

    @staticmethod
    def score(curve):
        v = [c[1] for c in curve]
        m = sum(v) / len(v)
        return m + .3 * (max(v) - m)

    def lost_steps(self, axes, top):
        """Home, fast zig-zags at the top tested speed, home again: step counters must match."""
        if not self.mcu_after:
            return 0.0
        th = self.mr.query("toolhead")["toolhead"]; ax = th.get("axis_maximum") or [300, 300]
        self.G("G28 X Y\nM400\nRESPOND MSG=FUSED_MN_REF\nGET_POSITION"); time.sleep(.4)
        ref = self.mcu_after("FUSED_MN_REF")
        zz = "\n".join("G1 X%.0f Y%.0f F%d" % (ax[0] * (.25 if i % 2 else .75), ax[1] * (.3 + (i % 5) * .1), top * 60) for i in range(20))
        self.G("G90\n%s\nM400" % zz)
        self.G("G28 X Y\nM400\nRESPOND MSG=FUSED_MN_CHK\nGET_POSITION"); time.sleep(.4)
        now = self.mcu_after("FUSED_MN_CHK")
        if not ref or not now:
            return 0.0
        worst = 0.0
        for k in ref:
            if k in now and k[8:9] in "xy":
                s = self.cs.get(k, {})
                mm = float(s.get("rotation_distance", 40)) / (float(s.get("full_steps_per_rotation", 200)) * float(s.get("microsteps", 16)))
                worst = max(worst, abs(now[k] - ref[k]) * mm)
        return worst

    # ------------------------------------------------------------ main
    def run(self):
        drv = self.drivers()
        chip = self.accel_chip()
        if not chip:
            return {"status": "skip", "detail": "needs an accelerometer",
                    "missing": [{"part": "Accelerometer", "where": "ADXL345 / LIS2DW on the toolhead board SPI, or USB", "config": "[adxl345] + [resonance_tester]", "why": "motor noise tuning"}]}
        if not drv:
            return {"status": "skip", "detail": "the X/Y drivers can't be tuned (no TMC UART/SPI drivers found)"}
        if (self.mr.query("print_stats")["print_stats"].get("state") or "") in ("printing", "paused"):
            return {"status": "skip", "detail": "not during a print"}
        autotune = any(o.startswith("autotune_tmc") for o in self.objs)
        th = self.mr.query("toolhead")["toolhead"]
        vmax = float(th.get("max_velocity") or 300); acc0 = float(th.get("max_accel") or 3000)
        top = int(max(80, min(300, vmax * .6)))
        speeds = sorted({s for s in (30, 60, 100, 150, 200, 250, 300) if s <= top} | {top})
        if "xy" not in (th.get("homed_axes") or ""):
            self.G("G28")
        self.G("G90\nG0 Z%.0f F1200\nSET_VELOCITY_LIMIT ACCEL=%d" % (min(20, (th.get("axis_maximum") or [0, 0, 50])[2] * .3 or 20), min(acc0, 6000)))
        res, cfg_lines, notes = {}, [], []
        try:
            for gname, g in self.groups(drv).items():
                d = g["drivers"]
                orig = {st: self.read_fields(c, st) for c, st in d}
                stealth = all(float((self.cs.get("%s %s" % x) or {}).get("stealthchop_threshold", 0) or 0) >= top for x in d)
                mode = "stealth" if stealth else "autotune" if autotune else "raw"
                grid = STEALTH_GRID if stealth else AUTO_GRID if autotune else RAW_GRID
                self.active = (mode, d, orig)
                self.progress("%s motors: measuring the current settings" % gname.upper())
                base = self.sweep(chip, g["axes"], speeds, gname + "b")
                best, best_c, tried, rejected = self.score(base), None, 0, []
                for i, cand in enumerate(grid):
                    if self.cancelled():
                        raise KeyboardInterrupt
                    self.progress("%s motors: trying setting %d of %d" % (gname.upper(), i + 1, len(grid)))
                    try:
                        self.apply(mode, d, cand, orig)
                        curve = self.sweep(chip, g["axes"], speeds, "%s%d" % (gname, i))
                    except KeyboardInterrupt:
                        raise
                    except Exception as e:
                        if mode == "autotune" and i == 0:          # older autotune without these options: raw fields instead
                            notes.append("TMC Autotune did not accept the test settings (%s); tested raw chopper fields" % str(e)[:80])
                            mode, grid = "raw", RAW_GRID
                            self.restore("autotune", d, orig); self.active = (mode, d, orig)
                            continue
                        rejected.append("%s: %s" % (cand, str(e)[:60])); self.restore(mode, d, orig); continue
                    tried += 1
                    bad = self.faults(d)
                    if bad:
                        rejected.append("%s: driver flag %s" % (cand, ", ".join(bad))); self.restore(mode, d, orig); continue
                    sc = self.score(curve)
                    if sc < best:
                        best, best_c = sc, (cand, curve)
                    self.restore(mode, d, orig)
                b0 = self.score(base)
                gain = (b0 - best) / b0 * 100 if b0 else 0
                r = {"mode": mode, "before": round(b0, 1), "after": round(best, 1), "pct": 0, "curve_before": base, "tried": tried,
                     "rejected": rejected[:6], "drivers": ["%s %s" % x for x in d], "original": orig}
                if best_c and gain >= 3:
                    cand, curve = best_c
                    self.apply(mode, d, cand, orig)
                    lost = self.lost_steps(g["axes"], top)
                    if lost > .05:
                        self.restore(mode, d, orig)
                        r.update(note="the quietest setting lost %.2f mm of steps at %d mm/s, so the old settings are kept" % (lost, top))
                    else:
                        r.update(pct=round(gain), chosen=cand, curve_after=curve)
                        for c, st in d:
                            if mode == "autotune":
                                b = self.auto_base(st); b.update(cand)
                                cfg_lines.append("[autotune_tmc %s]\n%s\n" % (st, "\n".join("%s: %s" % kv for kv in sorted(b.items()))))
                            else:
                                cfg_lines.append("[%s %s]\n%s\n" % (c, st, "\n".join("driver_%s: %d" % (f.upper(), v) for f, v in sorted(cand.items())
                                                                                  if f in FIELDS.get(c, ()) + ("pwm_freq",))))
                else:
                    r.update(note="already as quiet as the tested settings allow")
                med = sorted(p[1] for p in (r.get("curve_after") or base))[len(base) // 2]
                r["avoid"] = [p[0] for p in (r.get("curve_after") or base) if p[1] > med * 1.6]
                res[gname] = r
        except KeyboardInterrupt:
            if getattr(self, "active", None):
                self.restore(*self.active)
            return {"status": "skip", "detail": "stopped by you: the original driver settings were restored"}
        except Exception:
            if getattr(self, "active", None):
                self.restore(*self.active)
            raise
        finally:
            try:
                self.G("SET_VELOCITY_LIMIT ACCEL=%d" % acc0)
            except Exception:
                pass
        saved = False
        if cfg_lines:
            p = os.path.join(self.dir, "motor_noise.cfg")
            if os.path.exists(p):
                shutil.copy(p, p + ".prev")
            with open(p, "w") as f:
                f.write("# Fused OS motor noise tuning, %s. Undo on the Calibration page.\n# Included by fused.cfg. Delete this file to go back to the defaults.\n\n" % time.strftime("%Y-%m-%d %H:%M")
                        + "\n".join(cfg_lines))
            saved = True
        parts = ["%s motors %s" % (k.upper(), ("%d%% quieter" % v["pct"]) if v["pct"] else "unchanged") for k, v in res.items()]
        return {"status": "pass", "detail": ", ".join(parts) + ("; saved" if saved else ""),
                "values": {"groups": res, "speeds": speeds, "saved": saved, "notes": notes, "t": time.time()}, "save": saved}


def undo(data_dir):
    p = os.path.join(data_dir, "motor_noise.cfg")
    if os.path.exists(p + ".prev"):
        shutil.move(p + ".prev", p); return "previous motor settings restored"
    if os.path.exists(p):
        os.remove(p); return "motor settings back to the printer.cfg defaults"
    return "nothing to undo"
