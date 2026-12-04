#!/usr/bin/env python3
"""Fused Watch - 1 Hz motor and heater fault detection for Fused OS.

Klipper's own protections (verify_heater, MCU shutdowns, TMC error checks) stay on and stay
the primary safety layer. Fused Watch adds earlier warnings, a diagnosis of the likely cause,
and wear data for Fused Health.

HEATERS - an online thermal model per heater:
    dT/dt = a * power - b * (T - T_ambient)
  a (heating gain) and b (heat loss) are learned with recursive least squares (forgetting 0.995)
  while the heater works. The model's prediction error is tracked; faults are classified:
    detached / weak   full power for 15 s but the temperature rises far slower than the model
                      predicts (heater cartridge loose or failing, thermistor out of the block)
                      -> heater off and pause (variable heater_action)
    stuck MOSFET      temperature keeps rising with the heater off -> emergency stop (mosfet_action)
    loose thermistor  a jump of several degrees in one second that comes back (connector, wire)
    frozen sensor     reading does not change at all while the power does
    oscillation       steady target but swinging temperature -> re-run PID_CALIBRATE
    wear              slow trends of a (cartridge ageing) and b (missing sock, fan blowing on the
                      block) go to Fused Health for forecasting

MOTORS - every TMC driver, every second:
    open coil         ola / olb while moving (broken motor wire, loose connector)
    short             s2ga / s2gb / s2vsa / s2vsb
    over-temperature  otpw (warning), ot (critical), driver temperature trend (TMC2240/5160)
    load              StallGuard sg_result and CoolStep cs_actual while moving (drivers that
                      report it); a rising load over weeks means binding, dry rails or a worn idler
    skipped steps     FUSED_STEP_REF after homing at print start, FUSED_STEP_CHECK at print end:
                      re-homes X/Y and compares the raw step counters; any difference is lost steps
"""
import json, logging, math, os, re, threading, time

log = logging.getLogger("fused-watch")
MACRO = "_FUSED_WATCH"
FLAGS_CRIT = ("s2ga", "s2gb", "s2vsa", "s2vsb", "ot")
FLAGS_OPEN = ("ola", "olb")


class HeaterModel:
    def __init__(self, name):
        self.name = name
        self.th = [0.02, 0.01]                    # a (°C/s per unit power), b (1/s)
        self.P = [[100.0, 0.0], [0.0, 100.0]]
        self.lam = 0.995
        self.n = 0
        self.res = []                             # recent residuals
        self.hist = []                            # (t, T, power, target)
        self.flags = {}
        self.events = {}
        self.ref = None                           # frozen "healthy" model, learned once and kept

    def ref_predict(self, pw, dT_amb):
        a, b = self.ref
        return a * pw - b * dT_amb

    def update(self, dTdt, pw, dT_amb):
        x = [pw, -dT_amb]
        P, th = self.P, self.th
        Px = [P[0][0] * x[0] + P[0][1] * x[1], P[1][0] * x[0] + P[1][1] * x[1]]
        den = self.lam + x[0] * Px[0] + x[1] * Px[1]
        k = [Px[0] / den, Px[1] / den]
        pred = th[0] * x[0] + th[1] * x[1]
        e = dTdt - pred
        self.th = [th[0] + k[0] * e, th[1] + k[1] * e]
        self.P = [[(P[0][0] - k[0] * Px[0]) / self.lam, (P[0][1] - k[0] * Px[1]) / self.lam],
                  [(P[1][0] - k[1] * Px[0]) / self.lam, (P[1][1] - k[1] * Px[1]) / self.lam]]
        self.n += 1
        return pred, e

    def predict(self, pw, dT_amb):
        return self.th[0] * pw - self.th[1] * dT_amb

    @property
    def ready(self):
        return self.n > 120 and self.th[0] > 0


class Watch(threading.Thread):
    def __init__(self, cfg, mr, data_dir, health=None):
        super().__init__(daemon=True, name="fused-watch")
        self.cfg, self.mr, self.health = cfg, mr, health
        self.models, self.drv, self.events, self.last_push = {}, {}, [], 0
        self.amb = None; self.objs = []; self.loadbuf = {}; self.cfgset = {}
        self.path = os.path.join(data_dir, "watch.json")
        try:
            from fused_behaviour import Behaviour
            self.beh = Behaviour(data_dir, self.event)
        except Exception as e:
            log.warning("behaviour model off: %s", e); self.beh = None
        try:
            self.refs = json.load(open(self.path)).get("refs", {})
        except Exception:
            self.refs = {}

    def save_refs(self):
        try:
            json.dump({"refs": self.refs}, open(self.path, "w"))
        except Exception as e:
            log.warning("save: %s", e)

    # --- io
    def var(self, k, v):
        from fused_guard import setvar
        setvar(self.mr, MACRO, k, v)

    def event(self, part, sev, title, detail, key=None, cooldown=600):
        key = key or (part + title)
        now = time.time()
        if now - self.__dict__.setdefault("_ev", {}).get(key, 0) < cooldown:
            return False
        self._ev[key] = now
        e = {"time": now, "part": part, "sev": sev, "title": title, "detail": detail}
        self.events = (self.events + [e])[-30:]
        log.warning("%s %s: %s - %s", sev, part, title, detail)
        self.mr.say("Fused Watch: %s: %s - %s" % (part, title, detail), sev == "crit")
        if self.health:
            self.health.alert(part, "fail" if sev == "crit" else "warn", "%s: %s. %s" % (part, title, detail))
        self.var("events", self.events[-12:])
        return True

    def console(self, n=200):
        try:
            return self.health.console(n) if self.health else []
        except Exception:
            return []

    # --- heaters
    def check_spikes(self, st):
        """One sensor jumping = its own wire or connector. Several jumping in the same second = a shared
        cause (Klipper/MCU restart, ADC reference, ground or 5 V noise), not a loose thermistor."""
        sp = getattr(self, "_spikes", [])
        if not sp:
            return
        if len(sp) >= 2:
            if time.time() - getattr(self, "_restart_t", 0) < 60:
                return                                   # readings settle after a restart: not a fault
            self.event("electronics", "warn", "All temperature readings jumped together",
                       "%s jumped in the same second: usually electrical noise (ground, 5 V or the board's ADC reference), not a loose wire. Check the board's ground and power cables." % ", ".join(n for n, _ in sp))
            return
        name, j = sp[0]
        m = self.models.get(name)
        if m:
            m.events["jump"] = m.events.get("jump", 0) + 1
        self.event(name, "warn", "Temperature reading jumped", "%.0f °C spike for one second: check the thermistor connector and wire (strain at the toolhead)." % j)

    def heater(self, name, s, now, printing, act):
        T, tg, pw = s.get("temperature"), s.get("target") or 0, s.get("power") or 0
        if T is None:
            return None
        if name not in self.models:
            self.models[name] = HeaterModel(name)
            if name in self.refs:
                self.models[name].ref = self.refs[name]
        m = self.models[name]
        m.hist.append((now, T, pw, tg)); m.hist = m.hist[-120:]
        h = m.hist
        out = {"temp": round(T, 1), "target": tg, "power": round(pw, 2), "a": round(m.th[0], 4), "b": round(m.th[1], 5),
               "state": "ok", "note": "learning" if not m.ready else ""}
        if len(h) < 3:
            return out
        dt = h[-1][0] - h[-2][0]
        if dt <= 0 or dt > 5:
            return out
        dTdt = (h[-1][1] - h[-2][1]) / dt
        amb = self.amb or 25.0
        # loose thermistor: a jump that comes straight back
        spike = False
        if len(h) >= 3:
            j1, j2 = h[-2][1] - h[-3][1], h[-1][1] - h[-2][1]
            spike = abs(j1) > 5 and abs(j2) > 4 and j1 * j2 < 0
            if spike:
                self._spikes.append((name, abs(j1)))      # judged after all heaters: see check_spikes()
        # frozen sensor
        last30 = h[-30:]
        if len(last30) == 30 and max(x[1] for x in last30) - min(x[1] for x in last30) < 0.001 and \
                max(x[2] for x in last30) - min(x[2] for x in last30) > 0.2:
            self.event(name, "crit", "Temperature sensor frozen", "the reading has not changed for 30 s while the heater power changed: sensor or amplifier fault.")
        # stuck MOSFET: heating with the heater off
        if tg == 0 and pw == 0 and len(h) >= 20:
            w = h[-20:]
            rise = (w[-1][1] - w[0][1]) / max(w[-1][0] - w[0][0], 1)
            if rise > 0.4 and T > amb + 25 and all(x[2] == 0 and x[3] == 0 for x in w):
                if self.event(name, "crit", "Heating while switched off", "+%.1f °C/s with power 0: the heater MOSFET or SSR is probably stuck on. Emergency stop." % rise, cooldown=60):
                    if act.get("mosfet_action", "shutdown") == "shutdown":
                        self.mr.gcode("M112")
                out["state"] = "crit"
        # learn the model when the heater is doing something informative
        if (pw > 0.05 or abs(dTdt) > 0.05) and not spike and abs(dTdt) < 15 and not (pw == 0 and dTdt > 0.3):
            pred, e = m.update(dTdt, pw, T - amb)
            m.res.append(e); m.res = m.res[-120:]
        # freeze the healthy reference once the model has converged while holding temperature
        if m.ready and m.ref is None and m.n > 300 and tg > 0 and abs(T - tg) < 2:
            rs = m.res[-60:]
            if rs and math.sqrt(sum(r * r for r in rs) / len(rs)) < 0.6:
                m.ref = [m.th[0], m.th[1]]; self.refs[name] = m.ref; self.save_refs()
                log.info("%s reference model a=%.3f b=%.4f", name, m.th[0], m.th[1])
        if m.ref:
            out["ref_a"] = round(m.ref[0], 4); out["ref_b"] = round(m.ref[1], 5)
            # heating gain, measured only during full-power heat-ups against the healthy reference
            w = h[-10:]
            if len(w) == 10 and min(x[2] for x in w) > 0.9 and T < tg - 15 and all(x[3] == tg for x in w):
                act_r = (w[-1][1] - w[0][1]) / max(w[-1][0] - w[0][0], 1)
                exp_r = sum(m.ref_predict(x[2], x[1] - amb) for x in w) / 10
                if exp_r > 0.5:
                    m.gains = (getattr(m, "gains", []) + [act_r / exp_r])[-30:]
            # heat loss, from the power needed to hold the target
            hold = [x for x in h[-60:] if x[3] == tg and abs(x[1] - tg) < 1.5]
            if tg > 0 and len(hold) == 60:
                pm = sum(x[2] for x in hold) / 60
                gn = getattr(m, "gains", [])
                gnow = sorted(gn)[len(gn) // 2] if len(gn) >= 5 else 1.0          # weaker heater needs more power too
                m.losses = (getattr(m, "losses", []) + [m.ref[0] * gnow * pm / max(tg - amb, 10) / m.ref[1]])[-300:]
            g = getattr(m, "gains", []); L = getattr(m, "losses", [])
            if g:
                gp = sorted(g)[len(g) // 2]; out["gain_pct"] = round(gp * 100)
                if len(g) >= 5 and gp < 0.6:
                    self.event(name, "warn", "Heater weaker than normal", "heats at %d%% of the rate it had when Fused learned it: check the cartridge, its wiring and the heater block screw." % (gp * 100), cooldown=3600)
            if len(L) >= 60:
                lr = sorted(L[-120:])[len(L[-120:]) // 2]; out["loss_x"] = round(lr, 2)
                if lr > 1.6:
                    self.event(name, "warn", "Losing more heat than normal", "holding temperature takes %.1f× the normal power: silicone sock missing, part-cooling fan blowing on the block, or a draft." % lr, cooldown=3600)
        if m.ready or m.ref:
            exp = (m.ref_predict if m.ref else m.predict)(pw, T - amb)
            # detached / weak heater: full power, much slower rise than the model
            w = h[-15:]
            if len(w) == 15 and min(x[2] for x in w) > 0.85 and T < tg - 10:
                rise = (w[-1][1] - w[0][1]) / max(w[-1][0] - w[0][0], 1)
                pf = m.ref_predict if m.ref else m.predict
                exp15 = sum(pf(x[2], x[1] - amb) for x in w) / len(w)
                if exp15 > 0.3 and rise < 0.25 * exp15:
                    out["state"] = "crit"
                    if self.event(name, "crit", "Full power but not heating", "rising %.2f °C/s, the model expects %.2f: heater cartridge loose or failing, or the thermistor fell out of the block." % (rise, exp15), cooldown=120):
                        if act.get("heater_action", "off") in ("off", "pause"):
                            self.mr.gcode("SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % name.split(" ")[-1])
                            if printing:
                                self.mr.gcode("PAUSE")
            # oscillation at a steady target
            st60 = [x for x in h[-60:] if x[3] == tg]
            if tg > 0 and len(st60) == 60 and abs(sum(x[1] for x in st60) / 60 - tg) < 3:
                raw = [x[1] for x in st60]
                fl = [sorted(raw[max(0, i - 1):i + 2])[len(raw[max(0, i - 1):i + 2]) // 2] for i in range(60)]   # 3-point median: drops single spikes
                mu = sum(fl) / 60
                sd = math.sqrt(sum((v - mu) ** 2 for v in fl) / 60)
                zc = sum(1 for i in range(1, 60) if (fl[i] - mu) * (fl[i - 1] - mu) < 0)
                out["swing"] = round(sd, 2)
                m.swing_n = getattr(m, "swing_n", 0) + 1 if sd > 1.25 and 4 <= zc <= 30 else 0
                if m.swing_n >= 90:
                    self.event(name, "warn", "Temperature swinging", "±%.1f °C around the target: run PID_CALIBRATE HEATER=%s TARGET=%.0f and SAVE_CONFIG." % (sd * 1.4, name, tg), cooldown=3600)
                    out["state"] = "warn" if out["state"] == "ok" else out["state"]
            rs = m.res[-60:]
            out["resid"] = round(math.sqrt(sum(r * r for r in rs) / len(rs)), 3) if rs else None
            out["expect"] = round(exp, 2)
        return out

    # --- drivers
    def driver(self, name, s, moving):
        d = self.drv.setdefault(name, {"open": 0, "load": []})
        dv = s.get("drv_status") or {}
        st = "ok"; notes = []
        if any(dv.get(f) for f in FLAGS_CRIT):
            st = "crit"
            self.event(name, "crit", "Driver fault", "flags: %s. A short in the motor cable or an overheated driver. Power off and check the motor wiring." % ", ".join(f for f in FLAGS_CRIT if dv.get(f)))
        if dv.get("otpw"):
            st = "warn" if st == "ok" else st; notes.append("hot")
            self.event(name, "warn", "Driver over-temperature warning", "improve driver cooling or lower run_current.", cooldown=1800)
        if moving and any(dv.get(f) for f in FLAGS_OPEN):
            d["open"] += 1
            if d["open"] >= 3:
                st = "warn" if st == "ok" else st
                self.event(name, "warn", "Motor coil open", "%s while moving: a motor wire or connector is loose or broken." % "/".join(f for f in FLAGS_OPEN if dv.get(f)))
        else:
            d["open"] = max(0, d["open"] - 1)
        if moving:
            sg, cs = dv.get("sg_result"), dv.get("cs_actual")
            if sg is not None:
                d["load"].append(sg)
            if cs is not None:
                d.setdefault("cs", []).append(cs)
        return {"state": st, "temp": s.get("temperature"), "current": s.get("run_current"), "flags": [k for k, v in dv.items() if v and k in FLAGS_CRIT + FLAGS_OPEN + ("otpw",)],
                "sg": dv.get("sg_result"), "cs": dv.get("cs_actual"), "notes": notes}

    def flush_load(self):
        """End of a print: median StallGuard load per motor -> Fused Health (lower SG = more load)."""
        for name, d in self.drv.items():
            if len(d.get("load", [])) > 30 and self.health:
                v = sorted(d["load"]); med = v[len(v) // 2]
                self.health.add("motor.%s.load" % name.split(" ")[-1], 1000.0 / max(med, 1))
            d["load"] = []; d["cs"] = []

    # --- skipped steps
    def stepcheck(self):
        lines = self.console(400)
        def after(marker):
            idx = max((i for i, l in enumerate(lines) if marker in l), default=None)
            if idx is None:
                return None
            for l in lines[idx:idx + 8]:
                m = re.findall(r"(stepper_\w+):(-?\d+)", l.split("stepper:")[0]) if l.startswith("mcu:") or "\nmcu:" in l or "mcu: " in l else []
                if m:
                    return {k: int(v) for k, v in m}
            return None
        ref, now = after("FUSED_STEP_REF"), after("FUSED_STEP_CHECK")
        if not ref or not now:
            return self.event("steppers", "warn", "Step check incomplete", "add FUSED_STEP_REF after G28 in PRINT_START and FUSED_STEP_CHECK before M84 in PRINT_END.", cooldown=86400)
        out = {}
        for k in ref:
            if k not in now or k.startswith("stepper_z"):
                continue
            s = self.cfgset.get(k, {})
            mm = float(s.get("rotation_distance", 40)) / (float(s.get("full_steps_per_rotation", 200)) * float(s.get("microsteps", 16)))
            lost = (now[k] - ref[k]) * mm
            out[k] = round(lost, 3)
            if self.health:
                self.health.add("motor.%s.lost" % k, abs(lost))
        worst = max(out.items(), key=lambda kv: abs(kv[1])) if out else None
        self.var("step", {"time": time.time(), "lost_mm": out})
        if worst and abs(worst[1]) > float(self.cfg.get("step_lost_mm", 0.1)):
            self.event(worst[0], "warn", "Skipped steps during the print", "%s is %.2f mm off after re-homing: lower acceleration, raise run_current, or check the belt and pulley grub screws." % (worst[0], worst[1]))
        else:
            self.mr.say("Fused Watch: no skipped steps (%s)" % ", ".join("%s %+.3f mm" % kv for kv in out.items()))

    # --- loop
    def run(self):
        time.sleep(20)
        was = False
        while True:
            try:
                if not self.objs:
                    self.objs = self.mr.objects()
                    self.cfgset = (self.mr.query("configfile").get("configfile") or {}).get("settings", {})
                heaters = [o for o in self.objs if (o.startswith("extruder") and " " not in o) or o == "heater_bed" or o.startswith("heater_generic")]
                tmcs = [o for o in self.objs if o.startswith("tmc")]
                extra = [o for o in self.objs if o.split(" ")[0] in ("fan", "fan_generic", "heater_fan", "controller_fan", "temperature_fan", "temperature_sensor")]
                q = ["print_stats", "motion_report", "gcode_macro " + MACRO] + heaters + tmcs + extra
                st = self.mr.query(*q)
                act = st.get("gcode_macro " + MACRO) or {}
                if not act:
                    time.sleep(30); self.objs = []; continue
                now = time.time()
                printing = (st.get("print_stats") or {}).get("state") == "printing"
                ch = (st.get("temperature_sensor chamber") or {}).get("temperature")
                if ch:
                    self.amb = ch
                elif self.amb is None:
                    cold = [st[h]["temperature"] for h in heaters if (st.get(h) or {}).get("target", 1) == 0 and st[h].get("temperature")]
                    self.amb = min(cold) if cold else 25.0
                moving = abs((st.get("motion_report") or {}).get("live_velocity") or 0) > 5
                self._spikes = []
                hs = {h: self.heater(h, st.get(h) or {}, now, printing, act) for h in heaters}
                self.check_spikes(st)
                ds = {t.split(" ")[-1]: self.driver(t, st.get(t) or {}, moving) for t in tmcs}
                rq = act.get("request") or ""
                if rq == "stepcheck":
                    self.var("request", ""); self.stepcheck()
                elif rq.startswith("relearn:"):
                    self.var("request", ""); h = rq[8:]
                    for k in list(self.refs) if h == "all" else [h]:
                        self.refs.pop(k, None)
                        if k in self.models:
                            self.models[k] = HeaterModel(k)
                    self.save_refs(); self.mr.say("Fused Watch: relearning %s" % h)
                if was and not printing:
                    self.flush_load()
                    for h, m in self.models.items():
                        g, L = getattr(m, "gains", []), getattr(m, "losses", [])
                        if self.health and g:
                            self.health.add("heater.%s.gain" % h.split(" ")[-1], sorted(g)[len(g) // 2] * 100)
                        if self.health and len(L) > 30:
                            self.health.add("heater.%s.loss" % h.split(" ")[-1], sorted(L)[len(L) // 2])
                        m.gains, m.losses = [], []
                was = printing
                beh = None
                if self.beh:
                    try:
                        beh = self.beh.update(st, self.objs, now, printing, self.amb)
                    except Exception as e:
                        log.warning("behaviour: %s", e)
                if now - self.last_push > 5:
                    self.var("heaters", {k: v for k, v in hs.items() if v}); self.var("drivers", ds); self.last_push = now
                    if beh is not None and now - getattr(self, "_bpush", 0) > 30:
                        self.var("behaviour", beh); self._bpush = now
            except Exception as e:
                log.error("%s", e); self.objs = []; self._restart_t = time.time()
                for m in self.models.values():
                    m.hist = []                         # don't compare readings across a restart
                time.sleep(5)
            time.sleep(1)
