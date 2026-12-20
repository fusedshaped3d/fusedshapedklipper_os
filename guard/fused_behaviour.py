"""Fused Watch - behaviour model: notices when the machine works differently from its own normal.

Klipper and Fused Watch already catch hard faults (heater not heating, MOSFET stuck, driver
short). This catches the slow and subtle ones days before they become faults, by learning how
THIS printer normally behaves in each situation and flagging lasting deviations:

  fan.<name>         tachometer rpm at a given fan speed        lower: worn bearing, dust, blocked duct
                     rpm wobble at a steady speed                 unstable: bearing wear, loose wire
  hotend.<tool>      heater power holding a steady temperature   higher: sock missing, draft, heater ageing
                     (context: target, part-fan speed, flow)      lower while extruding: less plastic melting (partial clog)
  bed                heater power at a steady temperature          higher: door open, insulation, heater ageing
                     (context: target, chamber temperature)
  electronics.<mcu>  MCU / host temperature over the room         higher: electronics fan blocked or dusty

Method (per signal and context bin):
  baseline  median and MAD of the last 600 samples seen in that context (robust: one bad
            minute does not move it). A context needs 120 samples before it is judged.
  score     z = (x - median) / (1.4826 MAD + floor)
  decision  one-sided CUSUM  S = max(0, S + z - 0.5); a warning when S > 25 (about 15-30 s of a
            clear deviation, minutes of a small one). Brief spikes never add up to a warning.
The learned baselines are saved to behaviour.json, so learning survives restarts.
"""
import json, logging, os, time
from collections import deque

log = logging.getLogger("fused-behaviour")


def _med(v):
    s = sorted(v); n = len(s)
    return 0.0 if not n else s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


class Signal:
    def __init__(self, floor, maxn=600):
        self.floor, self.maxn = floor, maxn
        self.ctx = {}           # context -> deque of values
        self.S = {"hi": 0.0, "lo": 0.0}
        self.z = 0.0

    def feed(self, ctx, x, learn=True):
        d = self.ctx.setdefault(ctx, deque(maxlen=self.maxn))
        res = None
        if len(d) >= 120:
            m = _med(d); mad = _med([abs(v - m) for v in d])
            z = (x - m) / (1.4826 * mad + self.floor)
            self.z = z
            self.S["hi"] = max(0.0, self.S["hi"] + z - 0.5)
            self.S["lo"] = max(0.0, self.S["lo"] - z - 0.5)
            res = (z, m)
            # do not learn from samples that are already clearly abnormal
            learn = learn and abs(z) < 4
        if learn:
            d.append(x)
        return res

    def dump(self):
        return {json.dumps(list(k) if isinstance(k, tuple) else k): list(v)[-300:] for k, v in self.ctx.items()}

    def load(self, o):
        for k, v in (o or {}).items():
            try:
                key = json.loads(k)
                key = tuple(key) if isinstance(key, list) else key
            except Exception:
                key = k
            self.ctx[key] = deque(v, maxlen=self.maxn)


class Behaviour:
    H = 25.0

    def __init__(self, data_dir, event):
        self.path = os.path.join(data_dir, "behaviour.json")
        self.event = event
        self.sig, self.state, self.steady, self.saved = {}, {}, {}, time.time()
        self.rpmwin = {}
        try:
            for k, v in json.load(open(self.path)).items():
                self.signal(k).load(v)
        except Exception:
            pass

    def signal(self, k, floor=0.02):
        if k not in self.sig:
            self.sig[k] = Signal(floor)
        return self.sig[k]

    def save(self, force=False):
        if not force and time.time() - self.saved < 600:
            return
        self.saved = time.time()
        try:
            json.dump({k: s.dump() for k, s in self.sig.items()}, open(self.path, "w"))
        except Exception as e:
            log.warning("save: %s", e)

    def judge(self, key, part, res, hi, lo, fmt=lambda m: "%.0f" % m):
        s = self.sig[key]
        st = "ok"
        if s.S["hi"] > self.H and hi:
            st = "warn"
            if self.event(part, "warn", hi[0], hi[1].replace("{n}", fmt(res[1] if res else 0)), key="beh." + key + ".hi", cooldown=3 * 3600):
                s.S["hi"] = 0.0
        elif s.S["lo"] > self.H and lo:
            st = "warn"
            if self.event(part, "warn", lo[0], lo[1].replace("{n}", fmt(res[1] if res else 0)), key="beh." + key + ".lo", cooldown=3 * 3600):
                s.S["lo"] = 0.0
        n = max((len(d) for d in s.ctx.values()), default=0)
        self.state[key] = {"state": st if n >= 120 else "learning", "z": round(s.z, 1), "n": n}

    def steady_for(self, key, cond, now):
        if not cond:
            self.steady.pop(key, None); return 0
        return now - self.steady.setdefault(key, now)

    def update(self, st, objs, now, printing, amb):
        # fans: rpm at a commanded speed
        for o in objs:
            t = o.split(" ")[0]
            if t not in ("fan", "fan_generic", "heater_fan", "controller_fan", "temperature_fan"):
                continue
            f = st.get(o) or {}
            sp, rpm = f.get("speed") or 0, f.get("rpm")
            if rpm is None or sp < 0.25:
                self.rpmwin.pop(o, None); continue
            name = o.split(" ")[-1]
            key = "fan." + name
            if self.steady_for(key, True, now) < 8:
                continue                                  # fans need a few seconds to settle
            res = self.signal(key, floor=60).feed(round(sp, 1), rpm)
            self.judge(key, "Fan " + name, res, None, ("is slower than normal", "Spinning slower than usual at this speed (normal about {n} rpm). Clean it, check for dust or a worn bearing."))
            w = self.rpmwin.setdefault(o, deque(maxlen=20)); w.append(rpm)
            if len(w) == 20 and abs(sum(list(w)[:10]) - sum(list(w)[10:])) / 10 < 0.04 * max(sum(w) / 20, 1):   # a step change is not a wobble
                m = sum(w) / 20
                cv = (sum((x - m) ** 2 for x in w) / 20) ** .5 / max(m, 1)
                wk = "fanwobble." + name
                res2 = self.signal(wk, floor=0.01).feed(round(sp, 1), cv)
                self.judge(wk, "Fan " + name, res2, ("speed is unstable", "Its speed wobbles more than usual (normal wobble {n}%). Usually a worn bearing or a loose connector."), None, fmt=lambda m: "%.0f" % (m * 100))
        # heaters at a steady temperature
        fan = (st.get("fan") or {}).get("speed") or 0
        flow = abs((st.get("motion_report") or {}).get("live_extruder_velocity") or 0)
        ch = (st.get("temperature_sensor chamber") or {}).get("temperature") or amb or 25
        for o in objs:
            if not ((o.startswith("extruder") and " " not in o) or o == "heater_bed"):
                continue
            h = st.get(o) or {}
            T, tg, pw = h.get("temperature"), h.get("target") or 0, h.get("power")
            if T is None or pw is None or tg < 40:
                self.steady.pop(o, None); continue
            if self.steady_for(o, abs(T - tg) < 1.5, now) < 30:
                continue
            if o == "heater_bed":
                key, part = "bed", "Bed heater"
                ctx = (int(tg // 5 * 5), int(ch // 5 * 5))
                res = self.signal(key, 0.03).feed(ctx, pw)
                self.judge(key, part, res, ("needs more power than normal", "Holding this temperature takes more power than usual (normal {n}% power). Door open, a draft, or the bed's insulation or heater ageing."), None, fmt=lambda m: "%.0f" % (m * 100))
            else:
                key, part = "hotend." + o, "Hotend T0" if o == "extruder" else "Hotend T" + o[8:]
                fl = 0 if flow < 0.5 else 1 if flow < 3 else 2
                ctx = (int(tg // 5 * 5), int(round(fan * 5)), fl)
                res = self.signal(key, 0.025).feed(ctx, pw)
                self.judge(key, part, res,
                           ("needs more power than normal", "Holding temperature takes more power than usual for this fan and flow (normal {n}% power). Check the silicone sock, the part-fan duct aim and the heater wires."),
                           ("uses less power than normal while printing", "Less power than usual is going into melting plastic (normal {n}% power). Less filament may be flowing: check for a partial clog or a slipping extruder.") if fl else None, fmt=lambda m: "%.0f" % (m * 100))
        # electronics over the room temperature
        for o in objs:
            if not o.startswith("temperature_sensor "):
                continue
            n = o.split(" ", 1)[1]
            if not any(k in n for k in ("mcu", "host", "rpi", "pi", "board", "toolhead")):
                continue
            T = (st.get(o) or {}).get("temperature")
            if T is None:
                continue
            key = "elec." + n
            ctx = (int(ch // 5 * 5), 1 if printing else 0)
            res = self.signal(key, 1.0).feed(ctx, T - ch)
            # warmer than its own usual is only worth a warning once it leaves the part's safe range
            # (Pi 15-60 °C, mainboard up to 65 °C, toolhead board up to 70 °C): a Pi at 48 °C is fine
            try:
                from fused_health import board_kind
                kind = board_kind(n) or "mcu"
            except Exception:
                kind = "mcu"
            normal = {"host": 60, "mcu": 65, "tool": 70}[kind]
            hi = ("is warmer than normal", "%.0f °C: above its normal range (up to %d °C) and hotter than usual over the room temperature "
                  "(normal +{n} °C). Check the electronics fan and clean the dust filter." % (T, normal)) if T >= normal else None
            self.judge(key, "Electronics (%s)" % n, res, hi, None)
        self.save()
        return self.state
