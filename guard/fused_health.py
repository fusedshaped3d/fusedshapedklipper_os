#!/usr/bin/env python3
"""Fused Health - self-test and predictive maintenance for Fused OS.

Self-test (FUSED_SELFTEST, or from the dashboard; offered on first boot and every N print hours):
  controllers  connection, MCU load, retransmit rate, host throttling / under-voltage, CPU temp
  sensors      every thermistor plausible and in agreement when cold
  homing       X/Y homing repeatability from the stepper positions (GET_POSITION, 3 homings)
  motors       TMC driver flags and temperatures, a move to the four corners
  probe        Z repeatability (PROBE x5 at the bed centre), mesh flatness and drift vs last test
  heaters      heat-up rate, hold power and overshoot for the bed and every tool
  fans         speed at 100 % and 50 % for fans with a tachometer
  tools        pick up and park every tool, time each change, check the toolchanger state
  accel        accelerometer responds and reads gravity
  filament     sensor states;  camera: snapshot not black

Predictive maintenance ("Fused Health" model), per metric:
  1. robust baseline: median and MAD of the printer's own history (adapts to this machine)
  2. anomaly: robust z-score  z = 0.6745 (x - median) / MAD
  3. drift: two-sided CUSUM on z (k = 0.5, h = 5) catches slow wear before any limit is crossed
  4. forecast: Theil-Sen slope vs print hours, Mann-Kendall significance test, time until the
     metric reaches its wear limit
  5. multivariate: Mahalanobis distance of each component's feature vector (shrinkage covariance)
  6. health 0..100 per component, alerts on change, maintenance date from the forecast
Continuous metrics while printing: heater hold power per degree, heater temperature noise,
fan speed per PWM, MCU retransmits, MCU load, host CPU temperature and throttling, TMC
temperature / warnings, tool-change time per tool.
"""
from fused_zlevel import analyze as zanalyze
import glob, json, logging, math, os, re, shutil, threading, time, urllib.request

log = logging.getLogger("fused-health")
MACRO = "_FUSED_HEALTH"

# metric -> (component, label, unit, wear direction (+1 = higher is worse), limit (relative to baseline or absolute))
METRICS = {
    "heater.{h}.k":       ("heater:{h}", "Hold power per °C", "%/°C", +1, ("rel", 0.35)),
    "heater.{h}.noise":   ("heater:{h}", "Temperature noise", "°C", +1, ("abs", 0.6)),
    "heater.{h}.rate":    ("heater:{h}", "Heat-up rate", "°C/s", -1, ("rel", 0.30)),
    "heater.{h}.over":    ("heater:{h}", "Overshoot", "°C", +1, ("abs", 6.0)),
    "fan.{f}.rpm":        ("fan:{f}", "Speed at 100 %", "rpm", -1, ("rel", 0.25)),
    "fan.{f}.jitter":     ("fan:{f}", "Speed jitter", "%", +1, ("abs", 8.0)),
    "mcu.{m}.retx":       ("mcu:{m}", "Retransmit rate", "%", +1, ("abs", 0.5)),
    "mcu.{m}.load":       ("mcu:{m}", "Load", "%", +1, ("abs", 70.0)),
    "host.cpu_temp":      ("host", "CPU temperature", "°C", +1, ("abs", 80.0)),
    "temp.host.{s}":      ("host", "Host temperature ({s})", "°C", +1, ("abs", 80.0)),
    "temp.mcu.{s}":       ("board:{s}", "Board temperature", "°C", +1, ("abs", 85.0)),
    "temp.tool.{s}":      ("board:{s}", "Toolhead board temperature", "°C", +1, ("abs", 90.0)),
    "host.throttled":     ("host", "Throttling / under-voltage events", "", +1, ("abs", 1.0)),
    "host.disk_free":     ("host", "Free disk", "GB", -1, ("abs", 2.0)),
    "tmc.{s}.temp":       ("motor:{s}", "Driver temperature", "°C", +1, ("abs", 100.0)),
    "tmc.{s}.warn":       ("motor:{s}", "Driver warnings", "", +1, ("abs", 1.0)),
    "home.{a}.spread":    ("motor:stepper_{a}", "Homing repeatability", "mm", +1, ("abs", 0.05)),
    "probe.std":          ("probe", "Probe repeatability (σ)", "mm", +1, ("abs", 0.008)),
    "probe.range":        ("probe", "Probe range", "mm", +1, ("abs", 0.025)),
    "bed.mesh_range":     ("bed", "Mesh flatness (range)", "mm", +1, ("abs", 0.4)),
    "bed.mesh_drift":     ("bed", "Mesh change since last test", "mm", +1, ("abs", 0.08)),
    "tool.{t}.change_s":  ("tool:{t}", "Tool change time", "s", +1, ("rel", 0.40)),
    "tool.{t}.fail":      ("tool:{t}", "Pickup failures", "", +1, ("abs", 1.0)),
    "heater.{h}.gain":    ("heater:{h}", "Heating strength vs new", "%", -1, ("rel", 0.25)),
    "heater.{h}.loss":    ("heater:{h}", "Heat loss vs new", "×", +1, ("rel", 0.40)),
    "motor.{s}.load":     ("motor:{s}", "Motor load (StallGuard)", "", +1, ("rel", 0.35)),
    "motor.{s}.lost":     ("motor:{s}", "Skipped steps per print", "mm", +1, ("abs", 0.1)),
    "accel.g":            ("accel", "Gravity reading error", "%", +1, ("abs", 10.0)),
}


# Fixed safe ranges from the hardware itself. Inside the normal range a metric is never an alert, however far it moved
# from the learned baseline: a Pi at 55 °C on a warm day is normal even if it usually sits at 42 °C.
INF = float("inf")
BANDS = {
    # Raspberry Pi / host computer: normal about 15-60 °C, throttles from 80 °C (85 °C hard limit)
    "host.cpu_temp":  ((60, "ok"), (70, "watch"), (80, "warn"), (INF, "fail")),
    "temp.host.{s}":  ((60, "ok"), (70, "watch"), (80, "warn"), (INF, "fail")),
    # mainboard MCU (STM32 / RP2040 internal sensor, board thermistor): fine to ~65 °C, rated to 85 °C
    "temp.mcu.{s}":   ((65, "ok"), (75, "watch"), (85, "warn"), (INF, "fail")),
    # toolhead boards (EBB36/42, SB2209/2240, Nitehawk, SHT ...) sit next to the hotend in a warm chamber
    "temp.tool.{s}":  ((70, "ok"), (80, "watch"), (90, "warn"), (INF, "fail")),
    # MCU busy time: a healthy board is far below 30 %
    "mcu.{m}.load":   ((30, "ok"), (50, "watch"), (70, "warn"), (INF, "fail")),
    # TMC driver junction temperature (TMC2240/5160 report it): otpw is ~120 °C, ot ~150 °C
    "tmc.{s}.temp":   ((85, "ok"), (100, "watch"), (115, "warn"), (INF, "fail")),
}
NORMAL_TXT = {"host.cpu_temp": "15-60 °C", "temp.host.{s}": "15-60 °C", "temp.mcu.{s}": "up to 65 °C",
              "temp.tool.{s}": "up to 70 °C", "mcu.{m}.load": "under 30 %", "tmc.{s}.temp": "up to 85 °C"}


def band_of(key):
    for pat, b in BANDS.items():
        rx = "^" + re.sub(r"\\\{[a-z]\\\}", ".+", re.escape(pat)) + "$"
        if re.match(rx, key):
            return pat, b
    return None, None


def band_state(bands, v):
    for upper, st in bands:
        if v < upper:
            return st
    return bands[-1][1]


def board_kind(name, sensor_type=""):
    """Which safe range a [temperature_sensor <name>] belongs to: host, toolhead board, mainboard, or none."""
    n, t = name.lower(), (sensor_type or "").lower()
    if t == "temperature_host" or re.search(r"(^|[^a-z])(host|rpi|raspberry|pi|cpu|soc|cb1|cb2|orange|pi4|pi5)([^a-z]|$)", n):
        return "host"
    if re.search(r"ebb|sb22|sb2209|sb2240|nitehawk|sht36|sht42|toolhead|tool_board|toolboard|hermit|fly_?sb|^t\d+_?(mcu|board)", n):
        return "tool"
    if t == "temperature_mcu" or re.search(r"mcu|board|octopus|manta|spider|skr|kraken|leviathan|catalyst|electronics|stm32|rp2040|mainboard", n):
        return "mcu"
    return ""


def metric_def(key):
    for pat, d in METRICS.items():
        rx = "^" + re.escape(pat).replace(r"\{h\}", "(?P<x>.+)").replace(r"\{f\}", "(?P<x>.+)").replace(
            r"\{m\}", "(?P<x>.+)").replace(r"\{s\}", "(?P<x>.+)").replace(r"\{a\}", "(?P<x>.+)").replace(r"\{t\}", "(?P<x>.+)") + "$"
        m = re.match(rx, key)
        if m:
            x = m.groupdict().get("x", "")
            return (d[0].replace("{h}", x).replace("{f}", x).replace("{m}", x).replace("{s}", x).replace("{a}", x).replace("{t}", x),) + d[1:]
    return ("other", key, "", +1, ("rel", 0.5))


# ---------------------------------------------------------------- statistics
def median(v):
    s = sorted(v); n = len(s)
    return 0.0 if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def theil_sen(x, y):
    sl = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(x)) for j in range(i + 1, len(x)) if x[j] != x[i]]
    if not sl:
        return 0.0, median(y)
    b = median(sl)
    return b, median([y[i] - b * x[i] for i in range(len(x))])


def mann_kendall(y):
    """Returns (tau, significant at ~95 %)."""
    n = len(y)
    if n < 6:
        return 0.0, False
    s = sum((y[j] > y[i]) - (y[j] < y[i]) for i in range(n) for j in range(i + 1, n))
    var = n * (n - 1) * (2 * n + 5) / 18.0
    z = (s - (s > 0) + (s < 0)) / math.sqrt(var) if s else 0.0
    return s / (n * (n - 1) / 2), abs(z) > 1.96


def analyse(key, series):
    """series: list of [time, value, print_hours]. Returns the per-metric verdict."""
    comp, label, unit, worse, (ltype, lim) = metric_def(key)
    vals = [s[1] for s in series]
    out = {"key": key, "component": comp, "label": label, "unit": unit, "n": len(vals),
           "value": round(vals[-1], 4) if vals else None, "state": "learning"}
    if len(vals) < 5:
        return out
    base_v = vals[:-3] if len(vals) > 12 else vals
    hist = base_v[:max(8, min(len(base_v), 40))]          # early history = "healthy" reference
    med = median(hist)
    mad = median([abs(v - med) for v in hist]) * 1.4826
    floor = max(abs(med) * 0.02, {"abs": lim * 0.05, "rel": abs(med) * lim * 0.1}[ltype], 1e-6)
    mad = max(mad, floor)
    z = [(v - med) / mad * worse for v in vals]          # positive = worse
    # CUSUM for a sustained shift towards "worse"
    c, cmax, alarm_at = 0.0, 0.0, None
    for i, zi in enumerate(z):
        c = max(0.0, c + zi - 0.5)
        if c > 5 and alarm_at is None:
            alarm_at = i
        cmax = max(cmax, c)
    # trend vs print hours, last 30 points
    tail = series[-30:]
    xs = [s[2] if s[2] is not None else s[0] / 3600 for s in tail]
    ys = [s[1] for s in tail]
    slope, icpt = theil_sen(xs, ys)
    tau, sig = mann_kendall(ys)
    limit = med * (1 + worse * lim) if ltype == "rel" else lim
    cur = slope * xs[-1] + icpt
    eta_h = None
    if sig and slope * worse > 0:
        eta_h = max(0.0, (limit - cur) / slope)
    over = (vals[-1] - limit) * worse >= 0
    zl = z[-1]
    score = 100 - min(60, max(0, zl - 2) * 8) - (20 if cmax > 5 else 0) - (35 if over else 0) - \
        (15 if eta_h is not None and eta_h < 50 else 8 if eta_h is not None and eta_h < 200 else 0)
    score = max(0, min(100, round(score)))
    out.update(baseline=round(med, 4), mad=round(mad, 4), z=round(zl, 2), cusum=round(cmax, 1), drift=cmax > 5,
               slope_per_100h=round(slope * 100, 4), trend_sig=sig, limit=round(limit, 4), eta_h=None if eta_h is None else round(eta_h, 1),
               over=over, score=score, state="fail" if over or zl > 6 else "warn" if zl > 3.5 or cmax > 5 or (eta_h is not None and eta_h < 50)
               else "watch" if zl > 2.5 or eta_h is not None else "ok")
    pat, bands = band_of(key)
    if bands:
        # the hardware's safe range decides; a change from the baseline alone can at most mean "watch"
        rank = {"ok": 0, "watch": 1, "warn": 2, "fail": 3}
        bs = band_state(bands, vals[-1])
        st = max(bs, "watch" if rank[out["state"]] >= 2 else "ok", key=lambda x: rank[x])
        out["state"], out["band"], out["normal"] = st, bs, NORMAL_TXT.get(pat, "")
        out["score"] = min({"ok": 100, "watch": 80, "warn": 55, "fail": 25}[bs], 100 if rank[out["state"]] == 0 else 85 if bs == "ok" else out["score"])
    return out


def mahalanobis_components(results, feats):
    """Multivariate check per component: distance of the newest feature vector from its history."""
    import numpy as np
    out = {}
    for comp, keys in feats.items():
        if len(keys) < 2:
            continue
        rows = list(zip(*[results[k] for k in keys]))
        if len(rows) < 12:
            continue
        X = np.array(rows[:-1], float); x = np.array(rows[-1], float)
        mu = np.median(X, 0); sd = X.std(0) + 1e-9
        Xs = (X - mu) / sd; xs = (x - mu) / sd
        S = np.cov(Xs.T); S = 0.8 * S + 0.2 * np.eye(len(keys))       # shrinkage
        d = float(np.sqrt(xs @ np.linalg.solve(S, xs)))
        out[comp] = round(d, 2)
    return out


# ---------------------------------------------------------------- service
class Health(threading.Thread):
    def __init__(self, cfg, mr, data_dir):
        super().__init__(daemon=True, name="fused-health")
        self.cfg, self.mr, self.dir = cfg, mr, data_dir
        self.path = os.path.join(data_dir, "health.json")
        try:
            self.db = json.load(open(self.path))
        except Exception:
            self.db = {}
        self.db.setdefault("series", {}); self.db.setdefault("tests", []); self.db.setdefault("alerts", [])
        self.db.setdefault("first_done", False); self.db.setdefault("last_test_h", 0.0)
        self.sensor_types, self.sensor_types_t = {}, 0
        self.buf = {}; self.last_eval = 0; self.dirty = False; self.saved_t = 0; self.prev = {}
        self.tc_start = None; self.hours = 0.0; self.lock = threading.RLock()

    # --- io
    def var(self, k, v):
        """Publish a value to the dashboard. Never raises: a failed update must not abort a test."""
        from fused_guard import setvar
        for i in range(2):
            try:
                setvar(self.mr, MACRO, k, v); return True
            except Exception as e:
                log.warning("could not set %s (%s)%s", k, e, ", retrying" if not i else "")
                time.sleep(1)
        return False

    def say(self, m, err=False):
        self.mr.say("Fused Health: " + m, err)

    def get(self, path):
        with urllib.request.urlopen(self.mr.url + path, timeout=8) as r:
            return json.loads(r.read().decode())["result"]

    def console(self, n=60):
        try:
            return [g["message"] for g in self.get("/server/gcode_store?count=%d" % n)["gcode_store"]]
        except Exception:
            return []

    def alert(self, component, state, msg):
        """Immediate alert from another detector (Fused Watch): shown as a dashboard pop-up."""
        with self.lock:
            self.db["alerts"].append({"time": time.time(), "component": component, "state": state, "msg": msg})
            self.db["alerts"] = self.db["alerts"][-30:]
            self.dirty = True
        try:
            self.var("alerts", self.db["alerts"][-10:])
        except Exception:
            pass

    def mcu_after(self, marker):
        lines = self.console(120)
        idx = max((i for i, l in enumerate(lines) if marker in l), default=None)
        if idx is None:
            return None
        for l in lines[idx:idx + 6]:
            if "mcu:" in l:
                return {k: int(v) for k, v in re.findall(r"(stepper_\w+):(-?\d+)", l.split("stepper:")[0])}
        return None

    def add(self, key, value, t=None):
        with self.lock:
            self._add(key, value, t)

    def _add(self, key, value, t=None):
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return
        s = self.db["series"].setdefault(key, [])
        s.append([round(t or time.time()), round(float(value), 5), round(self.hours, 2)])
        if len(s) > 400:
            del s[:len(s) - 400]
        self.dirty = True

    def save(self, force=False):
        if not (self.dirty or force) or (not force and time.time() - self.saved_t < 60):
            return
        try:
            with self.lock:
                txt = json.dumps(self.db)
            tmp = self.path + ".tmp"; open(tmp, "w").write(txt); os.replace(tmp, self.path)
            self.dirty, self.saved_t = False, time.time()
        except Exception as e:
            log.warning("save: %s", e)

    # --- continuous sampling (every 10 s); per-print summaries become samples
    def sample(self, st, objs, printing):
        now = time.time()
        for o in objs:
            k = o.split(" ")[-1]
            s = st.get(o) or {}
            if (o.startswith("extruder") or o == "heater_bed" or o.startswith("heater_generic")) and s.get("target", 0) > 40:
                T, tg, pw = s.get("temperature", 0), s.get("target", 0), s.get("power", 0)
                b = self.buf.setdefault("h:" + k, {"k": [], "t": [], "rise": None, "peak": 0, "tg": tg})
                if abs(T - tg) < 1.5:
                    amb = (st.get("temperature_sensor chamber") or {}).get("temperature") or 25
                    b["k"].append(pw * 100 / max(tg - amb, 10)); b["t"].append(T)
                if b["tg"] != tg:
                    b.update(rise=(now, T), peak=0, tg=tg)
                if b["rise"] and T >= tg - 2 and tg - b["rise"][1] > 40:
                    self.add("heater.%s.rate" % k, (T - b["rise"][1]) / max(now - b["rise"][0], 1)); b["rise"] = None
                    b["peak"] = T
                if b["peak"]:
                    b["peak"] = max(b["peak"], T)
            if o.split(" ")[0] in ("fan", "fan_generic", "heater_fan", "controller_fan", "temperature_fan") and s.get("rpm") is not None:
                if s.get("speed", 0) > 0.95:
                    self.buf.setdefault("f:" + k, []).append(s["rpm"])
            if o == "mcu" or o.startswith("mcu "):
                ls = s.get("last_stats") or {}
                w = ls.get("bytes_write") or 0; rt = ls.get("bytes_retransmit") or 0
                p = self.prev.get(o)
                if p and w > p[0]:
                    self.buf.setdefault("m:" + (k if o != "mcu" else "mcu"), []).append(((rt - p[1]) / (w - p[0]) * 100, (ls.get("mcu_awake") or 0) / 5 * 100))
                self.prev[o] = (w, rt)
            if o.startswith("temperature_sensor ") and s.get("temperature") is not None:
                kind = board_kind(k, self.sensor_types.get(o, ""))
                if kind:
                    self.buf.setdefault("b:%s:%s" % (kind, k), []).append(s["temperature"])
            if o.startswith("tmc"):
                if s.get("temperature") is not None:
                    self.buf.setdefault("t:" + k, []).append(s["temperature"])
                dv = s.get("drv_status") or {}
                if dv.get("otpw") or dv.get("ot"):
                    self.add("tmc.%s.warn" % k, 1)
        # tool change timing
        tc = st.get("toolchanger") or {}
        if tc:
            n, status = tc.get("tool_number"), tc.get("status", "")
            if status == "changing" and not self.tc_start:
                self.tc_start = now
            elif self.tc_start and status != "changing":
                if n is not None and n >= 0:
                    self.add("tool.%s.change_s" % n, now - self.tc_start)
                self.tc_start = None

    def summarise(self):
        """Turn the buffers into one sample each (end of a print, or every 30 min)."""
        for k, b in list(self.buf.items()):
            kind, name = k.split(":", 1)
            if kind == "h" and len(b["k"]) > 20:
                self.add("heater.%s.k" % name, median(b["k"]))
                t = b["t"][-60:]; m = sum(t) / len(t)
                self.add("heater.%s.noise" % name, math.sqrt(sum((v - m) ** 2 for v in t) / len(t)))
                if b.get("peak"):
                    self.add("heater.%s.over" % name, max(0, b["peak"] - b["tg"]))
            elif kind == "f" and len(b) > 10:
                m = median(b); self.add("fan.%s.rpm" % name, m)
                self.add("fan.%s.jitter" % name, (max(b) - min(b)) / max(m, 1) * 100)
            elif kind == "m" and len(b) > 5:
                self.add("mcu.%s.retx" % name, median([x[0] for x in b])); self.add("mcu.%s.load" % name, max(x[1] for x in b))
            elif kind == "t" and b:
                self.add("tmc.%s.temp" % name, max(b))
            elif kind == "b" and b:
                bk, bn = name.split(":", 1)
                self.add("temp.%s.%s" % (bk, bn), median(b[-30:]))
        self.buf = {}
        try:
            ps = self.get("/machine/proc_stats")
            if ps.get("cpu_temp") is not None:
                self.add("host.cpu_temp", ps["cpu_temp"])
            th = (ps.get("throttled_state") or {}).get("flags") or []
            self.add("host.throttled", 1 if any("Under-Voltage" in f or "Throttled" in f for f in th) else 0)
        except Exception:
            pass
        try:
            self.add("host.disk_free", shutil.disk_usage(os.path.expanduser("~")).free / 1e9)
        except Exception:
            pass

    # --- evaluation and alerts
    def evaluate(self, announce=True):
        with self.lock:
            series = {k: list(v) for k, v in self.db["series"].items()}
        res = {k: analyse(k, s) for k, s in series.items()}
        comps = {}
        for r in res.values():
            c = comps.setdefault(r["component"], {"metrics": [], "score": 100, "state": "learning"})
            c["metrics"].append({k: r.get(k) for k in ("key", "label", "unit", "value", "baseline", "normal", "z", "drift", "eta_h", "limit", "state", "n", "slope_per_100h")})
            if r["state"] != "learning":
                c["score"] = min(c["score"], r["score"])
        order = {"learning": 0, "ok": 1, "watch": 2, "warn": 3, "fail": 4}
        feats = {}
        for k, s in series.items():
            feats.setdefault(res[k]["component"], []).append(k)
        aligned = {}
        for comp, keys in feats.items():
            n = min(len(series[k]) for k in keys)
            for k in keys:
                aligned[k] = [v[1] for v in series[k][-n:]]
        md = mahalanobis_components(aligned, feats)
        for name, c in comps.items():
            st = max((m["state"] for m in c["metrics"]), key=lambda s: order[s])
            if md.get(name, 0) > 4.5 and order[st] < 3:
                st = "warn"; c["score"] = min(c["score"], 70)
            c["state"], c["mahalanobis"] = st, md.get(name)
            etas = [m["eta_h"] for m in c["metrics"] if m.get("eta_h") is not None]
            c["eta_h"] = min(etas) if etas else None
        prev = self.db.get("comp_state", {})
        for name, c in comps.items():
            if announce and order.get(c["state"], 0) >= 3 and order.get(prev.get(name, "ok"), 0) < order[c["state"]]:
                worst = max(c["metrics"], key=lambda m: order[m["state"]])
                msg = "%s: %s %s%s (normal %s)%s" % (name, worst["label"], round(worst["value"], 1) if isinstance(worst["value"], (int, float)) else worst["value"], worst["unit"], worst.get("normal") or worst.get("baseline"),
                                                  " - limit in about %.0f print hours" % worst["eta_h"] if worst.get("eta_h") is not None else "")
                self.db["alerts"].append({"time": time.time(), "component": name, "state": c["state"], "msg": msg, "eta_h": c["eta_h"]})
                self.db["alerts"] = self.db["alerts"][-30:]
                self.say(msg, c["state"] == "fail")
        self.db["comp_state"] = {k: v["state"] for k, v in comps.items()}
        overall = round(sum(c["score"] for c in comps.values()) / len(comps)) if comps else 100
        self.var("components", comps); self.var("alerts", self.db["alerts"][-10:]); self.var("score", overall)
        self.dirty = True
        return comps

    # --- self-test
    def push_report(self, rep, plan, cur=None, extra=None):
        self.var("report", dict({"time": self.t_start, "steps": rep, "plan": plan, "running": True,
                                 "current": cur, "quick": self.quick, "setup": getattr(self, "setup_mode", False)}, **(extra or {})))

    def step(self, rep, plan, tid, name, fn):
        cur = {"id": tid, "name": name, "t": time.time()}
        log.info("self-test step %s started", tid)
        self.var("state", "running: " + name); self.push_report(rep, plan, cur)
        r = {"id": tid, "name": name, "status": "pass", "detail": "", "t": round(time.time())}
        try:
            out = fn()
            if out:
                r.update(out)
        except Exception as e:
            msg = str(e)
            m = re.search(r"'message':\s*'([^']+)'|\"message\":\s*\"([^\"]+)\"", msg)
            det = (m.group(1) or m.group(2)) if m else msg[:200]
            if re.search(r"Klippy Host not connected|Klippy (is )?not ready|klippy.*(startup|disconnect)|Connection refused", det, re.I):
                # Klipper was restarting (update, Fused Revive): no verdict on the hardware
                r.update(status="skip", detail="Klipper was restarting during this step: run the self-test again")
                r["secs"] = round(time.time() - cur["t"]); rep.append(r); self.push_report(rep, plan)
                return r
            r.update(status="fail", detail=det)
            if self.recover():
                r["detail"] += " (Klipper stopped; it was restarted and the test went on)"
        r["secs"] = round(time.time() - cur["t"])
        log.info("self-test step %s: %s in %ss %s", tid, r["status"], r["secs"], r.get("detail", "")[:120])
        rep.append(r); self.push_report(rep, plan)
        return r

    def recover(self):
        """After a Klipper shutdown inside a step: FIRMWARE_RESTART, wait for ready, heaters off."""
        try:
            ks = (self.mr.query("webhooks").get("webhooks") or {}).get("state")
        except Exception:
            ks = None
        if ks in (None, "ready"):
            return False
        log.warning("Klipper is %s after a failed step: firmware restart", ks)
        try:
            self.mr._req("/printer/firmware_restart", b"{}")
        except Exception:
            pass
        for _ in range(60):
            time.sleep(2)
            try:
                if (self.mr.query("webhooks").get("webhooks") or {}).get("state") == "ready":
                    self.mr.gcode("TURN_OFF_HEATERS", timeout=10); return True
            except Exception:
                pass
        return True

    def backup(self, why):
        """Copy printer.cfg and the Fused config folder to ~/fused_backups/<date>-<why>/."""
        import shutil
        cfgdir = os.path.dirname(os.path.abspath(self.dir))
        dst = os.path.join(os.path.expanduser(self.cfg.get("backup_dir", "~/fused_backups") if hasattr(self.cfg, "get") else "~/fused_backups"),
                           time.strftime("%Y%m%d-%H%M%S") + "-" + why)
        os.makedirs(dst, exist_ok=True)
        for f in glob.glob(os.path.join(cfgdir, "*.cfg")):
            shutil.copy(f, dst)
        fd = os.path.join(dst, "fused"); os.makedirs(fd, exist_ok=True)
        for f in glob.glob(os.path.join(self.dir, "*")):
            if os.path.isfile(f) and not os.path.islink(f) and os.path.getsize(f) < 5e6:
                shutil.copy(f, fd)
        return dst

    def restore_backup(self, path):
        import shutil
        root = os.path.realpath(os.path.expanduser(self.cfg.get("backup_dir", "~/fused_backups") if hasattr(self.cfg, "get") else "~/fused_backups"))
        src = os.path.realpath(os.path.expanduser(path))
        if not src.startswith(root + os.sep) or not os.path.isfile(os.path.join(src, "printer.cfg")):
            raise ValueError("not a Fused backup: %s" % path)
        cfgdir = os.path.dirname(os.path.abspath(self.dir))
        self.backup("before-restore")
        shutil.copy(os.path.join(src, "printer.cfg"), os.path.join(cfgdir, "printer.cfg"))
        mn = os.path.join(src, "fused", "motor_noise.cfg")
        if os.path.exists(mn):
            shutil.copy(mn, os.path.join(self.dir, "motor_noise.cfg"))
        elif os.path.exists(os.path.join(self.dir, "motor_noise.cfg")):
            os.remove(os.path.join(self.dir, "motor_noise.cfg"))
        self.mr.gcode("RESTART", timeout=10)

    def set_max_accel(self, v):
        """Write max_accel in the [printer] section of printer.cfg (after a backup), and use it now."""
        cfgdir = os.path.dirname(os.path.abspath(self.dir)); p = os.path.join(cfgdir, "printer.cfg")
        txt = open(p).read()
        m = re.search(r"(?ms)^\[printer\][^\[]*", txt)
        if not m:
            raise ValueError("no [printer] section in printer.cfg")
        sec = m.group(0)
        new = re.sub(r"(?m)^max_accel\s*[:=].*$", "max_accel: %d" % v, sec) if re.search(r"(?m)^max_accel\s*[:=]", sec) else sec.rstrip("\n") + "\nmax_accel: %d\n\n" % v
        self.backup("before-max-accel")
        open(p, "w").write(txt[:m.start()] + new + txt[m.end():])
        self.mr.gcode("SET_VELOCITY_LIMIT ACCEL=%d" % v)

    def cancelled(self):
        try:
            v = self.mr.query("gcode_macro " + MACRO).get("gcode_macro " + MACRO) or {}
            if v.get("request") == "cancel":
                self.var("request", ""); return True
        except Exception:
            pass
        return False

    def selftest(self, quick=False, only=None, calib=(), setup=False):
        """Runs the test; whatever goes wrong, the dashboard always gets a finished report."""
        self.t_start = time.time()
        try:
            self._selftest(quick, only, calib, setup)
        except Exception as e:
            log.exception("self-test aborted")
            rep = list(getattr(self, "_rep", []) or [])
            res = {"time": time.time(), "started": self.t_start, "steps": rep, "plan": [{"id": r["id"], "name": r["name"]} for r in rep],
                   "quick": quick, "running": False, "stopped": True, "error": str(e)[:300], "result": "fail" if rep else "error"}
            self.var("report", res); self.var("state", "idle")
            self.say("self-test stopped by an error: %s" % str(e)[:200], True)
            try:
                self.mr.gcode("TURN_OFF_HEATERS\nM107", timeout=10)
            except Exception:
                pass

    def _selftest(self, quick=False, only=None, calib=(), setup=False):
        G = self.mr.gcode
        # Klipper may still be starting (after an update, a restart or Fused Revive): wait for it, otherwise
        # every part would look "missing" and the test would finish at once with skips
        for _ in range(45):
            try:
                if (self.mr._req("/server/info", timeout=5) or {}).get("klippy_state") == "ready":
                    break
            except Exception:
                pass
            self.var("state", "running: waiting for Klipper to be ready"); time.sleep(2)
        objs = []
        for _ in range(6):                                  # the object list can lag right after a restart
            try:
                objs = self.mr.objects()
            except Exception:
                objs = []
            if objs:
                break
            time.sleep(2)
        st = lambda *o: self.mr.query(*o)
        cfgset = (st("configfile").get("configfile") or {}).get("settings", {})
        rep = []; self._rep = rep
        ps = st("print_stats")["print_stats"]
        if ps.get("state") in ("printing", "paused"):
            self.var("report", {"time": time.time(), "steps": [], "plan": [], "running": False, "stopped": True, "error": "not available during a print", "result": "error"})
            return self.say("self-test is not available during a print", True)

        def controllers():
            q = st(*[o for o in objs if o == "mcu" or o.startswith("mcu ")])
            bad = [k for k, v in q.items() if not (v or {}).get("last_stats")]
            d = ", ".join("%s load %.0f%%" % (k, (v["last_stats"].get("mcu_awake") or 0) / 5 * 100) for k, v in q.items() if v.get("last_stats"))
            try:
                fl = (self.get("/machine/proc_stats").get("throttled_state") or {}).get("flags") or []
            except Exception:
                fl = []
            if fl:
                d += "; host: " + ", ".join(fl)
            return {"status": "fail" if bad else "warn" if fl else "pass", "detail": ("no data from " + ", ".join(bad) + "; ") * bool(bad) + d}

        def sensors():
            hs = [o for o in objs if o.startswith("extruder") and " " not in o or o == "heater_bed" or o.startswith(("temperature_sensor", "heater_generic", "temperature_fan"))]
            q = st(*hs); temps = {k: (v or {}).get("temperature") for k, v in q.items()}
            bad = [k for k, t in temps.items() if t is None or t < -5 or t > 400]
            cold = [t for k, t in temps.items() if t is not None and (q[k] or {}).get("target", 0) == 0 and not k.startswith(("temperature_sensor host", "temperature_sensor mcu", "temperature_sensor rpi", "temperature_sensor pi"))]
            spread = (max(cold) - min(cold)) if len(cold) > 1 else 0
            return {"status": "fail" if bad else "warn" if spread > 10 else "pass", "value": round(spread, 1),
                    "detail": ("implausible: %s; " % ", ".join(bad) if bad else "") + "%d sensors, cold spread %.1f °C" % (len(temps), spread)}

        def homing():
            # Home once. Repeatability comes from comparing the X/Y endstop positions of
            # this home with the next X/Y home (the stress-test reference), so the printer
            # is not re-homed over and over just to measure scatter.
            G("G28\nM400\nRESPOND MSG=FUSED_SELFTEST_HOME\nGET_POSITION"); time.sleep(.5)
            first = self.mcu_after("FUSED_SELFTEST_HOME") or {}
            G("G28 X Y\nM400\nRESPOND MSG=FUSED_SELFTEST_REF\nGET_POSITION"); time.sleep(.5)
            ref = self.mcu_after("FUSED_SELFTEST_REF")
            out = []
            for a in "xy":
                k = "stepper_" + a
                s = cfgset.get(k, {})
                mm_step = float(s.get("rotation_distance", 40)) / (float(s.get("full_steps_per_rotation", 200)) * float(s.get("microsteps", 16)))
                if ref and k in first and k in ref:
                    spread = abs(ref[k] - first[k]) * mm_step
                    self.add("home.%s.spread" % a, spread); out.append("%s ±%.3f mm" % (a.upper(), spread / 2))
            worst = max([self.db["series"].get("home.%s.spread" % a, [[0, 0]])[-1][1] for a in "xy"])
            lost_txt, lost_worst = "", 0.0
            if not quick:
                # stress test: fast zig-zags at full acceleration, then re-home and compare step counters
                th = st("toolhead")["toolhead"]; ax = th.get("axis_maximum") or [300, 300]; acc = th.get("max_accel") or 5000
                zz = "\n".join("G0 X%.0f Y%.0f F%d" % ((ax[0] * .2 if i % 2 else ax[0] * .8), (ax[1] * .25 + (i % 7) * ax[1] * .07), 30000) for i in range(30))
                G("SET_VELOCITY_LIMIT ACCEL=%d\nG90\n%s\nM400" % (acc, zz))
                G("G28 X Y\nM400\nRESPOND MSG=FUSED_SELFTEST_CHECK\nGET_POSITION"); time.sleep(.5)
                now = self.mcu_after("FUSED_SELFTEST_CHECK")
                if ref and now:
                    lost = {}
                    for k in ref:
                        if k in now and not k.startswith("stepper_z"):
                            s = cfgset.get(k, {})
                            mm = float(s.get("rotation_distance", 40)) / (float(s.get("full_steps_per_rotation", 200)) * float(s.get("microsteps", 16)))
                            lost[k] = (now[k] - ref[k]) * mm
                    lost_worst = max((abs(v) for v in lost.values()), default=0)
                    lost_txt = "; stress test at %d mm/s²: %s" % (acc, ", ".join("%s %+.2f mm" % (k[8:].upper(), v) for k, v in lost.items()))
            return {"status": "fail" if lost_worst > .2 else "warn" if worst > .05 or lost_worst > .05 else "pass",
                    "detail": (", ".join(out) or "positions not readable (GET_POSITION)") + lost_txt}

        def motors():
            tm = [o for o in objs if o.startswith("tmc")]
            q = st(*tm) if tm else {}
            flags = [k for k, v in q.items() if any((v or {}).get("drv_status", {}).get(f) for f in ("ot", "otpw", "s2ga", "s2gb", "ola", "olb", "uv_cp"))]
            ax = (st("toolhead")["toolhead"].get("axis_maximum") or [300, 300])
            G("G90\nG0 Z10 F1200\nG0 X10 Y10 F9000\nG0 X%.0f Y10\nG0 X%.0f Y%.0f\nG0 X10 Y%.0f\nG0 X%.0f Y%.0f\nM400" % (ax[0] - 10, ax[0] - 10, ax[1] - 10, ax[1] - 10, ax[0] / 2, ax[1] / 2))
            for k, v in q.items():
                if (v or {}).get("temperature") is not None:
                    self.add("tmc.%s.temp" % k.split(" ")[-1], v["temperature"])
            return {"status": "fail" if flags else "pass", "detail": ("driver flags on " + ", ".join(flags)) if flags else "%d drivers OK, corner moves done" % len(q)}

        def probe():
            if "probe" not in objs and not any(o.startswith(("probe_eddy_current", "cartographer", "beacon", "bltouch")) for o in objs):
                return {"status": "skip", "detail": "no probe", "missing": [{"part": "Bed probe", "where": "probe port on the toolhead board, or an eddy probe", "config": "[probe] / [probe_eddy_current]", "why": "probe and bed checks"}]}
            ax = (st("toolhead")["toolhead"].get("axis_maximum") or [300, 300])
            G("G0 X%.0f Y%.0f Z10 F9000" % (ax[0] / 2, ax[1] / 2))
            zs = []
            for _ in range(5):
                G("PROBE\nG91\nG0 Z3 F600\nG90"); zs.append(st("probe")["probe"].get("last_z_result") or 0)
            m = sum(zs) / len(zs); sd = math.sqrt(sum((z - m) ** 2 for z in zs) / len(zs))
            self.add("probe.std", sd); self.add("probe.range", max(zs) - min(zs))
            det = "σ %.4f mm, range %.4f mm" % (sd, max(zs) - min(zs))
            if not quick:
                G("BED_MESH_CALIBRATE PROFILE=fused_selftest")
                bm = st("bed_mesh")["bed_mesh"]; pm = bm.get("probed_matrix") or []
                flat = [v for r in pm for v in r]
                if flat:
                    rng = max(flat) - min(flat); self.add("bed.mesh_range", rng); det += "; mesh range %.3f mm" % rng
                    prev = self.db.get("last_mesh")
                    if prev and len(prev) == len(flat):
                        drift = max(abs(a - b) for a, b in zip(flat, prev)); self.add("bed.mesh_drift", drift); det += ", changed %.3f mm" % drift
                    self.db["last_mesh"] = flat
            return {"status": "warn" if sd > .008 else "pass", "value": round(sd, 4), "detail": det}

        def heaters():
            hs = [o for o in objs if (o.startswith("extruder") and " " not in o) or o == "heater_bed"]
            res = []
            for h in hs:
                s0 = st(h)[h]; t0 = s0["temperature"]
                tgt = (t0 + 30) if quick else (60 if h == "heater_bed" else 160)
                G("SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f" % (h, tgt)); t1 = time.time()
                peak, reached, pw = t0, None, []
                while time.time() - t1 < (240 if h == "heater_bed" else 120):
                    s = st(h)[h]; peak = max(peak, s["temperature"])
                    if reached is None and s["temperature"] >= tgt - 1:
                        reached = time.time() - t1
                    if reached is not None:
                        pw.append(s.get("power", 0))
                        if time.time() - t1 - reached > 15:
                            break
                    time.sleep(1)
                hf_bad = []
                if h != "heater_bed":                      # hotend fans must spin while the hotend is hot
                    for f in [o for o in objs if o.startswith("heater_fan")]:
                        fv = st(f).get(f) or {}
                        if fv.get("rpm") is not None and (fv.get("speed") or 0) > 0.1 and (fv.get("rpm") or 0) < 300:
                            hf_bad.append(f.split(" ")[-1])
                G("SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % h)
                name = h if h != "extruder" else "extruder"
                if hf_bad:
                    res.append("NOT spinning while hot: %s" % ", ".join(hf_bad))
                if reached:
                    rate = (tgt - t0) / reached; self.add("heater.%s.rate" % name, rate); self.add("heater.%s.over" % name, max(0, peak - tgt))
                    res.append("%s %.1f °C/s" % (h, rate))
                else:
                    res.append("%s did NOT reach %.0f °C" % (h, tgt))
            return {"status": "fail" if any("NOT" in r for r in res) else "pass", "detail": ", ".join(res)}

        def fans():
            fs = [o for o in objs if o.split(" ")[0] in ("fan", "fan_generic", "heater_fan", "controller_fan")]
            q = st(*fs) if fs else {}
            out, bad = [], []
            for f, v in q.items():
                if (v or {}).get("rpm") is None:
                    continue
                auto = f.startswith(("heater_fan", "controller_fan"))
                if auto and (v.get("speed") or 0) < 0.1:
                    out.append("%s auto (checked in the heater test)" % f.split(" ")[-1]); continue
                if f.startswith(("fan_generic", "fan")) and not auto:
                    cmd = "M106 S255" if f == "fan" else "SET_FAN_SPEED FAN=%s SPEED=1" % f.split(" ")[1]
                    off = "M106 S0" if f == "fan" else "SET_FAN_SPEED FAN=%s SPEED=0" % f.split(" ")[1]
                    G(cmd); time.sleep(4); r = st(f)[f].get("rpm") or 0; G(off)
                else:
                    r = v.get("rpm") or 0
                if r:
                    self.add("fan.%s.rpm" % f.split(" ")[-1], r)
                (bad if r < 300 else out).append("%s %d rpm" % (f.split(" ")[-1], r))
            r = {"status": "fail" if bad else "pass" if out else "skip", "detail": ", ".join(bad + out) or "no fans with a tachometer"}
            if not out and not bad:
                r["missing"] = [{"part": "Fan tachometer wires", "where": "fan 3rd wire to a free input pin", "config": "tachometer_pin: ^<pin>", "why": "fan checks"}]
            return r

        def tools():
            tc = st("toolchanger").get("toolchanger") if "toolchanger" in objs else None
            if not tc:
                return {"status": "skip", "detail": "no toolchanger"}
            out, bad = [], []
            for n in tc.get("tool_numbers") or []:
                t1 = time.time()
                try:
                    G("T%d" % n); ok = st("toolchanger")["toolchanger"].get("tool_number") == n
                except Exception:
                    ok = False
                dt = time.time() - t1
                self.add("tool.%s.change_s" % n, dt); self.add("tool.%s.fail" % n, 0 if ok else 1)
                (out if ok else bad).append("T%d %.1f s" % (n, dt))
            return {"status": "fail" if bad else "pass", "detail": ("failed: " + ", ".join(bad) + "; ") * bool(bad) + ", ".join(out)}

        def accel():
            ac = [o for o in objs if o.split(" ")[0] in ("adxl345", "lis2dw", "lis3dh", "mpu9250", "mpu6050", "mpu6500", "icm20948", "bmi160", "beacon", "cartographer")]
            if not ac:
                return {"status": "skip", "detail": "no accelerometer", "missing": [{"part": "Accelerometer", "where": "toolhead board SPI or USB", "config": "[adxl345]", "why": "accelerometer check"}]}
            out, bad = [], []
            for chip in ac:                                 # every accelerometer, by name when there are several
                nm = chip.split(" ", 1)[1] if " " in chip else ""
                if chip.split(" ")[0] in ("beacon", "cartographer"):
                    out.append(chip.split(" ")[0]); continue
                try:
                    G("ACCELEROMETER_QUERY" + (" CHIP=" + nm if nm else ""))
                except Exception as e:
                    bad.append("%s: %s" % (chip, str(e)[:60])); continue
                for line in reversed(self.console(20)):
                    m = re.search(r"\(x, y, z\): ([-\d.]+), ([-\d.]+), ([-\d.]+)", line)
                    if m:
                        g = math.sqrt(sum(float(v) ** 2 for v in m.groups())) / 9806.65
                        err = abs(g - 1) * 100; self.add("accel.g", err)
                        (bad if err > 25 else out).append("%s %.2f g" % (chip.split(" ")[0] if not nm else nm, g))
                        break
                else:
                    bad.append("%s: no reading" % chip)
            if bad:
                return {"status": "fail" if not out else "warn", "detail": "; ".join(bad + out)}
            return {"status": "pass", "detail": "reads " + ", ".join(out)}

        def filament():
            fs = [o for o in objs if o.startswith(("filament_switch_sensor", "filament_motion_sensor", "hall_filament_width_sensor"))]
            if not fs:
                return {"status": "skip", "detail": "no filament sensors", "missing": [{"part": "Filament sensor", "where": "one per tool, to free endstop pins", "config": "[filament_switch_sensor t0]", "why": "runout and backup spool"}]}
            q = st(*fs)
            empty = [k.split(" ")[-1] for k, v in q.items() if v.get("filament_detected") is False]
            return {"status": "warn" if empty else "pass", "detail": ("no filament: " + ", ".join(empty)) if empty else "%d sensors see filament" % len(fs)}

        def camera():
            url = self.cfg.get("snapshot_url", "").strip()
            if not url:                                     # cameras added in Moonraker / the dashboard count too
                try:
                    cams = [c for c in (self.mr._req("/server/webcams/list", timeout=5) or {}).get("webcams", []) if c.get("enabled", True)]
                    u = (cams[0].get("snapshot_url") or "") if cams else ""
                    url = ("http://127.0.0.1" + u) if u.startswith("/") else u
                except Exception:
                    url = ""
            if not url:
                return {"status": "skip", "detail": "no camera", "missing": [{"part": "Chamber camera", "where": "USB camera looking at the plate", "config": "snapshot_url = …  (guard.conf)", "why": "camera checks and AI Guard"}]}
            with urllib.request.urlopen(url, timeout=6) as r:
                data = r.read()
            from PIL import Image
            import io
            im = Image.open(io.BytesIO(data)).convert("L"); m = sum(im.resize((32, 24)).getdata()) / 768
            return {"status": "warn" if m < 12 else "pass", "detail": "%dx%d, brightness %.0f" % (im.width, im.height, m)}

        save = {}

        def console_after(pattern, n=200):
            out = []
            for line in self.console(n):
                out += re.findall(pattern, line)
            return out

        def shaper():
            if not any(o.split(" ")[0] in ("adxl345", "lis2dw", "lis3dh", "mpu9250", "icm20948", "resonance_tester") for o in objs):
                return {"status": "skip", "detail": "no accelerometer", "missing": [{"part": "Accelerometer", "where": "ADXL345 / LIS2DW on the toolhead board SPI, or USB", "config": "[adxl345] + [resonance_tester]", "why": "vibration compensation"}]}
            G("G28" if "xy" not in (st("toolhead")["toolhead"].get("homed_axes") or "") else "M400")
            G("SHAPER_CALIBRATE", timeout=900)
            rec = console_after(r"Recommended shaper_type_(\w) = (\w+), shaper_freq_\w = ([\d.]+)")
            if not rec:
                return {"status": "warn", "detail": "finished, but no recommendation found in the console"}
            vals = {a: {"type": t, "freq": float(f)} for a, t, f in rec[-2:]}
            save["shaper"] = vals
            return {"detail": ", ".join("%s: %s @ %.1f Hz" % (a.upper(), v["type"], v["freq"]) for a, v in vals.items()), "values": vals, "save": True}

        def pid():
            tc = st("toolchanger").get("toolchanger") if "toolchanger" in objs else None
            hs = []
            if "pid_all" in calib and tc:
                hs = [("extruder%s" % (n or "")) for n in tc.get("tool_numbers") or []]
            else:
                hs = [(st("toolhead")["toolhead"].get("extruder") or "extruder")]
            hs.append("heater_bed")
            out = {}
            for h in hs:
                self.var("state", "running: PID " + h)
                G("PID_CALIBRATE HEATER=%s TARGET=%d" % (h, 60 if h == "heater_bed" else 220), timeout=1200)
                kv = console_after(r"pid_Kp=([\d.]+) pid_Ki=([\d.]+) pid_Kd=([\d.]+)", 60)
                if kv:
                    out[h] = [float(x) for x in kv[-1]]
            if not out:
                return {"status": "fail", "detail": "no PID result (see console)"}
            save["pid"] = out
            return {"detail": "; ".join("%s Kp %.2f Ki %.3f Kd %.1f" % (h, *v) for h, v in out.items()), "values": out, "save": True}

        def mesh():
            if not any(o == "bed_mesh" for o in objs):
                return {"status": "skip", "detail": "no [bed_mesh]"}
            G("G28" if "xyz" not in (st("toolhead")["toolhead"].get("homed_axes") or "") else "M400")
            G("BED_MESH_CALIBRATE PROFILE=default", timeout=1200)
            bm = st("bed_mesh")["bed_mesh"]; pm = bm.get("probed_matrix") or []
            flat = [v for r in pm for v in r]
            rng = (max(flat) - min(flat)) if flat else 0
            save["mesh"] = True
            return {"status": "warn" if rng > .4 else "pass", "detail": "%dx%d points, range %.3f mm%s" % (len(pm[0]) if pm else 0, len(pm), rng, " (bed is not flat: check the bed screws / tram)" if rng > .4 else ""), "save": True}

        ACC = ("adxl345", "lis2dw", "lis3dh", "mpu9250", "icm20948", "beacon", "cartographer")
        PROBES = ("probe", "bltouch", "smart_effector", "probe_eddy_current", "cartographer", "beacon")
        has_acc = any(o.split(" ")[0] in ACC for o in objs)
        has_probe = any(o.split(" ")[0] in PROBES for o in objs)
        tcv = (st("gcode_macro _FUSED_TOOLS").get("gcode_macro _FUSED_TOOLS") or {}) if "gcode_macro _FUSED_TOOLS" in objs else {}

        def inventory():
            """What is connected, and what is missing with how to connect it."""
            tc = st("toolchanger").get("toolchanger") if "toolchanger" in objs else None
            tools = (tc or {}).get("tool_numbers") or []
            fq = st(*[o for o in objs if o.split(" ")[0] in ("fan", "fan_generic", "heater_fan", "controller_fan")]) or {}
            no_tach = [k.split(" ")[-1] for k, v in fq.items() if (v or {}).get("rpm") is None]
            fil = [o for o in objs if o.startswith(("filament_switch_sensor", "filament_motion_sensor"))]
            found, miss = [], []
            def need(ok, part, where, cfg, why):
                (found if ok else miss).append(part if ok else {"part": part, "where": where, "config": cfg, "why": why})
            need(has_probe, "Bed probe", "Toolhead: BLTouch on the probe port, or an eddy probe (BTT Eddy / Cartographer) on USB or I2C",
                 "[probe]  or  [probe_eddy_current btt_eddy]  (templates in fused/probes/)", "bed mesh, Z offset, probe and bed checks")
            need(has_acc, "Accelerometer", "ADXL345 / LIS2DW on the toolhead board SPI, or a USB accelerometer (BTT ADXL345 V2)",
                 "[adxl345]\ncs_pin: <toolboard>:gpioX\n[resonance_tester]\naccel_chip: adxl345\nprobe_points: 150, 150, 20", "vibration compensation, belt check, motor vibration trend")
            need(bool(fil) and (not tools or len(fil) >= len(tools)), "Filament sensor%s" % (" per tool (%d of %d)" % (len(fil), len(tools)) if tools else ""),
                 "A switch or motion sensor in each tool's filament path, to a free endstop pin", "[filament_switch_sensor t0]\nswitch_pin: ^<pin>\nrunout_gcode: FUSED_RUNOUT TOOL=0", "runout, backup spool, filament check")
            need(not no_tach, "Fan speed (tachometer) wires" + (": " + ", ".join(no_tach[:6]) if no_tach else ""),
                 "The fan's 3rd (yellow/blue) wire to a free input pin", "tachometer_pin: ^<pin>   (in each fan section)", "fan failure and wear detection")
            need("temperature_sensor chamber" in objs or any(o.startswith("temperature_fan chamber") for o in objs), "Chamber temperature",
                 "A thermistor or BME280 inside the enclosure", "[temperature_sensor chamber]\nsensor_type: Generic 3950\nsensor_pin: <adc pin>", "heater health model accuracy, enclosure control")
            need(bool(self.cfg.get("snapshot_url", "").strip()), "Chamber camera", "USB camera looking at the plate; add it under Settings > Webcams", "snapshot_url = http://127.0.0.1/webcam/?action=snapshot  (guard.conf)", "AI Guard, plate checks, PA camera scan")
            if tools:
                need(bool(self.cfg.get("nozzle_cam_url", "").strip()), "Nozzle camera", "USB microscope pointing up at the nozzles, at a fixed spot on the frame",
                     "nozzle_cam_url = http://127.0.0.1/webcam2/?action=snapshot  (guard.conf)", "automatic tool X/Y offsets")
            need(any(o.startswith("tmc") for o in objs), "Smart stepper drivers (TMC UART/SPI)", "Driver UART/SPI pins in each stepper's [tmc...] section", "[tmc2209 stepper_x]\nuart_pin: <pin>\nrun_current: 1.2", "driver fault detection")
            st2 = "pass"          # optional parts are listed under "Not connected", not counted as a fault
            return {"status": st2, "detail": "%d connected, %d not connected%s" % (len(found), len(miss), (": " + ", ".join(m["part"] for m in miss)) if miss else ""),
                    "found": found, "missing": miss}

        def level():
            # by Z motor count: 1 = mesh only (K1C), 2-3 = Z tilt (K2 Plus, Trident), 4 = QGL (Voron 2.4)
            z = zanalyze(cfgset, objs)
            warn = (" · " + " ".join(z["warn"])) if z["warn"] else ""
            if not z["cmd"]:
                fine = z["kind"] in ("mesh_only", "delta")
                r = {"status": "warn" if z["warn"] or not fine else "skip",
                     "detail": z["detail"] + ("" if fine or not z["need"] else ": needs " + z["need"]) + warn}
                if z["snippet"]:
                    r["missing"] = [{"part": "Leveling config", "where": "printer.cfg", "config": z["snippet"], "why": z["detail"]}]
                return r
            G("G28" if "xyz" not in (st("toolhead")["toolhead"].get("homed_axes") or "") else "M400")
            G(z["cmd"], timeout=900)
            return {"detail": "%s done (%d Z motor%s)%s" % (z["title"], z["motors"], "s" if z["motors"] > 1 else "", warn),
                    "status": "warn" if z["warn"] else "pass"}

        def belts():
            if not has_acc:
                return {"status": "skip", "detail": "needs an accelerometer", "missing": [{"part": "Accelerometer", "where": "toolhead board SPI or USB", "config": "[adxl345] + [resonance_tester]", "why": "belt comparison"}]}
            G("G28" if "xy" not in (st("toolhead")["toolhead"].get("homed_axes") or "") else "M400"); G("FUSED_BELT_TEST", timeout=900)
            time.sleep(8)
            try:
                b = json.load(open(os.path.join(self.dir, "analysis", "belts.json")))
                sim = b.get("similarity")
                return {"status": "warn" if sim is not None and sim < .9 else "pass", "detail": "belt paths %.0f%% similar%s" % ((sim or 0) * 100, " (re-tension the belts)" if sim is not None and sim < .9 else "")}
            except Exception:
                return {"detail": "recorded; see Resonance lab"}

        def motornoise():
            from fused_motornoise import MotorNoise
            r = MotorNoise(self.mr, self.dir, objs, cfgset, self.console, self.cancelled,
                           progress=lambda m: self.var("state", "running: Motor noise tuning: " + m), mcu_after=self.mcu_after).run()
            if r.get("values"):
                self.db["motornoise"] = r["values"]; self.var("motornoise", r["values"])
                save["motornoise"] = {k: v.get("pct", 0) for k, v in r["values"]["groups"].items()}
            return r

        def tooloffs():
            if "gcode_macro _FUSED_TOOLS" not in objs or "toolchanger" not in objs:
                return {"status": "skip", "detail": "no toolchanger"}
            if not self.cfg.get("nozzle_cam_url", "").strip():
                return {"status": "skip", "detail": "no nozzle camera", "missing": [{"part": "Nozzle camera", "where": "USB microscope pointing up at the nozzles", "config": "nozzle_cam_url = …  (guard.conf)", "why": "automatic tool offsets"}]}
            G("FUSED_TOOL_CAL"); t0 = time.time()
            while time.time() - t0 < 900:
                time.sleep(3)
                cs = (st("gcode_macro _FUSED_TOOLS").get("gcode_macro _FUSED_TOOLS") or {}).get("cal_state", "")
                if cs == "done" or cs.startswith("failed"):
                    break
            r = (st("gcode_macro _FUSED_TOOLS").get("gcode_macro _FUSED_TOOLS") or {}).get("cal_results") or {}
            if not cs.startswith("done"):
                return {"status": "fail", "detail": cs or "timed out"}
            worst = max((max(abs(o.get("dx", 0)), abs(o.get("dy", 0))) for o in (r.get("tools") or {}).values()), default=0)
            return {"detail": "%d tools measured, largest error %.0f µm: apply on the Tools page" % (len(r.get("tools") or {}), worst * 1000)}

        steps = [("inventory", "Sensor inventory", inventory), ("mcu", "Controllers & host", controllers), ("sensors", "Temperature sensors", sensors), ("filament", "Filament sensors", filament),
                 ("camera", "Camera", camera), ("homing", "Homing & skipped steps", homing), ("motors", "Motors & drivers", motors),
                 ("probe", "Probe & bed", probe), ("fans", "Fans", fans), ("accel", "Accelerometer", accel), ("tools", "Tool pickups", tools),
                 ("heaters", "Heaters", heaters)]
        cal = [("level", "Gantry leveling", level), ("belts", "Belt check", belts), ("motornoise", "Motor noise tuning", motornoise),
               ("shaper", "Vibration compensation (input shaper)", shaper),
               ("pid", "Heater PID tuning", pid), ("mesh", "Bed mesh", mesh), ("tooloffs", "Tool offsets (camera)", tooloffs)]
        has_tmc_xy = any(re.match(r"tmc\w+ stepper_[xy]\d*$", o) for o in objs)
        if "all" in calib:                                   # full calibration: everything this printer supports
            zl = zanalyze(cfgset, objs)       # runs when it can level, or to report the missing config
            calib = [c for c, ok in (("level", bool(zl["cmd"]) or zl["kind"] == "setup_needed" or bool(zl["warn"])), ("shaper", has_acc), ("belts", has_acc),
                                     ("motornoise", has_acc and has_tmc_xy),
                                     ("pid_all", True), ("mesh", "bed_mesh" in objs and has_probe),
                                     ("tooloffs", "toolchanger" in objs and bool(self.cfg.get("nozzle_cam_url", "").strip()))) if ok]
        steps += [c for c in cal if c[0] in calib or (c[0] == "pid" and "pid_all" in calib)]
        if "toolchanger" not in objs:                       # single-tool printer: no tool pickup / offset steps
            steps = [x for x in steps if x[0] not in ("tools", "tooloffs")]
        if only:
            steps = [x for x in steps if x[0] in only]
        needs_home = {"motors", "probe", "tools", "shaper", "mesh", "level", "belts", "tooloffs", "motornoise"}
        needs = {"belts": ("accel", "the accelerometer check failed"), "shaper": ("accel", "the accelerometer check failed"),
                 "motornoise": ("accel", "the accelerometer check failed"), "mesh": ("probe", "the probe check failed"),
                 "level": ("probe", "the probe check failed")}
        skip = set((self.cfg.get("selftest_skip", "") or "").replace(" ", "").split(","))
        plan = [{"id": t, "name": n} for t, n, _ in steps]
        self.t_start, self.quick = time.time(), quick
        self.setup_mode = bool(setup)
        backup = None
        if setup:
            try:
                backup = self.backup("setup")
            except Exception as e:
                log.warning("backup failed: %s", e)
        self.say("%s started (%d checks)" % ("first-time setup" if setup else "self-test", len(steps)))
        stopped = False
        for tid, name, fn in steps:
            if tid in skip:
                rep.append({"id": tid, "name": name, "status": "skip", "detail": "disabled in guard.conf"}); continue
            if stopped or self.cancelled():
                stopped = True
                rep.append({"id": tid, "name": name, "status": "skip", "detail": "stopped by you"}); continue
            hf = next((r for r in rep if r["id"] == "homing" and r["status"] == "fail"), None)
            if tid in needs_home and hf:
                rep.append({"id": tid, "name": name, "status": "skip", "detail": "skipped: homing failed"}); self.push_report(rep, plan); continue
            dep = needs.get(tid)
            if dep and any(r["id"] == dep[0] and r["status"] == "fail" for r in rep):
                rep.append({"id": tid, "name": name, "status": "skip", "detail": "skipped because " + dep[1]}); self.push_report(rep, plan); continue
            self.step(rep, plan, tid, name, fn)
        try:
            G("TURN_OFF_HEATERS\nM107")
        except Exception:
            pass
        if only and self.db["tests"]:                       # a retest updates the last full report in place
            new = {r["id"]: dict(r, retested=True) for r in rep}
            rep = [new.pop(x["id"], x) for x in self.db["tests"][-1].get("steps", [])] + list(new.values())
        pend = False
        if setup and save and not stopped:
            try:
                pend = bool((self.mr.query("configfile").get("configfile") or {}).get("save_config_pending"))
            except Exception:
                pass
        auto = bool(setup and not stopped and (pend or (save.get("motornoise") and any(save["motornoise"].values()))))
        res = {"time": time.time(), "started": self.t_start, "steps": rep, "plan": [{"id": r["id"], "name": r["name"]} for r in rep], "quick": quick, "hours": self.hours,
               "running": False, "stopped": stopped, "save_pending": bool(save) and not auto, "save": save, "setup": bool(setup),
               "auto_saved": auto, "backup": backup,
               "result": "fail" if any(s["status"] == "fail" for s in rep) else "warn" if any(s["status"] == "warn" for s in rep) else "pass"}
        self.db["tests"].append(res); self.db["tests"] = self.db["tests"][-20:]
        if not setup or not stopped:
            self.db["first_done"] = True
        self.db["last_test_h"] = self.hours
        self.var("report", res); self.var("state", "idle"); self.var("due", "")
        self.evaluate(); self.save(True)
        if auto:          # one SAVE_CONFIG for everything that passed; failed steps left nothing pending
            try:
                if pend:
                    self.say("setup finished: saving the calibration and restarting Klipper")
                    time.sleep(2); self.mr.gcode("SAVE_CONFIG", timeout=30)
            except Exception as e:
                log.warning("auto save failed: %s", e)
        self.say("self-test %s (%d passed, %d warnings, %d failed)" % (res["result"], sum(s["status"] == "pass" for s in rep),
                 sum(s["status"] == "warn" for s in rep), sum(s["status"] == "fail" for s in rep)), res["result"] == "fail")

    # --- main loop
    def run(self):
        last_sum, was = time.time(), False
        time.sleep(3)
        while True:
            try:
                objs = self.mr.objects()
                if not self.sensor_types_t or time.time() - self.sensor_types_t > 3600:
                    self.sensor_types_t = time.time()
                    try:
                        cs = (self.mr.query("configfile").get("configfile") or {}).get("settings") or {}
                        self.sensor_types = {o: (cs.get(o) or {}).get("sensor_type", "") for o in objs if o.startswith("temperature_sensor ")}
                    except Exception:
                        pass
                q = ["print_stats", "toolchanger", "gcode_macro " + MACRO, "temperature_sensor chamber"] + [o for o in objs if o.startswith(("extruder", "heater_bed", "heater_generic", "fan", "heater_fan", "controller_fan", "temperature_fan", "mcu", "tmc"))] + \
                    [o for o in objs if o.startswith("temperature_sensor ") and board_kind(o.split(" ", 1)[1], self.sensor_types.get(o, ""))]
                st = self.mr.query(*[o for o in q if o in objs or o.startswith("gcode_macro")])
                v = st.get("gcode_macro " + MACRO)
                if v is None:
                    time.sleep(5); continue
                if (v.get("report") or {}).get("running") and not (v.get("request") or "").startswith("selftest"):
                    # a test is never running while this loop runs: this report is left from a crash or restart
                    old = dict(v["report"], running=False, stopped=True, error="interrupted (the Fused service or Klipper restarted)")
                    old["result"] = old.get("result") or "error"
                    self.var("report", old); self.var("state", "idle")
                try:
                    self.hours = self.get("/server/history/totals")["job_totals"]["total_print_time"] / 3600
                except Exception:
                    pass
                printing = st["print_stats"].get("state") == "printing"
                req = v.get("request") or ""
                if req:
                    self.var("request", "")
                    if req.startswith("selftest"):
                        # selftest | selftest_quick | selftest:quick=1;steps=a,b;calib=shaper,pid,mesh
                        opt = dict(kv.split("=", 1) for kv in re.split(r"[|;]", req.split(":", 1)[1]) if "=" in kv) if ":" in req else {}
                        self.selftest(quick=req == "selftest_quick" or opt.get("quick") == "1",
                                      only=[x for x in opt.get("steps", "").split(",") if x] or None,
                                      calib=[x for x in opt.get("calib", "").split(",") if x], setup=opt.get("setup") == "1")
                    elif req == "motornoise_undo":
                        from fused_motornoise import undo
                        msg = undo(self.dir); self.db.pop("motornoise", None); self.var("motornoise", {}); self.dirty = True
                        self.say(msg + ", restarting Klipper"); self.mr.gcode("RESTART", timeout=10)
                    elif req == "factory_reset":
                        try:
                            b = self.backup("factory-reset")
                            for f in ("motor_noise.cfg", "motor_noise.cfg.prev", "guard_learn.json"):
                                if os.path.exists(os.path.join(self.dir, f)):
                                    os.remove(os.path.join(self.dir, f))
                            self.db.update(first_done=False, tests=[], alerts=[], last_test_h=self.hours); self.db.pop("motornoise", None)
                            self.var("report", {}); self.var("motornoise", {}); self.var("due", "first"); self.save(True)
                            self.say("factory reset done (backup in %s): the first-time setup starts now" % b)
                        except Exception as e:
                            self.say("factory reset failed: %s" % e, True)
                    elif req == "setup_skip":
                        self.db["first_done"] = True; self.var("due", ""); self.save(True); self.say("first-time setup skipped")
                    elif req.startswith("restore:"):
                        try:
                            self.restore_backup(req[8:]); self.say("previous configuration restored, Klipper restarting")
                        except Exception as e:
                            self.say("restore failed: %s" % e, True)
                    elif req.startswith("set_accel:"):
                        try:
                            self.set_max_accel(int(float(req[10:]))); self.say("max_accel set to %d in printer.cfg (active now; kept after restarts)" % int(float(req[10:])))
                        except Exception as e:
                            self.say("could not set max_accel: %s" % e, True)
                    elif req == "hwscan":
                        self.var("state", "scanning")
                        try:
                            from fused_hw import scan
                            cs = (self.mr.query("configfile").get("configfile") or {}).get("settings", {})
                            try:
                                wc = self.get("/server/webcams/list").get("webcams", [])
                            except Exception:
                                wc = []
                            res = scan(cs, objs, wc, self.cfg)
                            self.var("hw", res); self.db["hw"] = res; self.dirty = True
                            self.say("hardware scan: %d working, %d not set up, %d not found" % (res["counts"]["ok"], res["counts"]["new"], res["counts"]["missing"]))
                        except Exception as e:
                            self.say("hardware scan failed: %s" % e, True)
                        self.var("state", "idle")
                    elif req == "evaluate":
                        self.evaluate()
                    elif req == "ack":
                        self.db["alerts"] = [dict(a, ack=True) for a in self.db["alerts"]]; self.var("alerts", self.db["alerts"][-10:])
                self.sample(st, objs, printing)
                if (was and not printing) or time.time() - last_sum > 1800:
                    self.summarise(); self.evaluate(); last_sum = time.time()
                was = printing
                every = float(v.get("every_h", 50) or 0)
                due = "" if printing else "first" if not self.db["first_done"] else "hours" if every and self.hours - self.db["last_test_h"] >= every else ""
                if due != v.get("due"):
                    self.var("due", due)
                if v.get("motornoise") in ({}, None) and self.db.get("motornoise"):
                    self.var("motornoise", self.db["motornoise"])
                if v.get("report") in ({}, None) and self.db["tests"]:
                    self.var("report", self.db["tests"][-1]); self.evaluate(announce=False)
                self.save()
            except Exception as e:
                log.error("%s", e); time.sleep(5)
            for _ in range(5):                      # answer dashboard requests within ~2 s
                time.sleep(2)
                try:
                    q = self.mr.query("gcode_macro " + MACRO).get("gcode_macro " + MACRO) or {}
                    if q.get("request"):
                        break
                except Exception:
                    pass
