#!/usr/bin/env python3
"""Fused Maint - maintenance reminders from real use, not only from the calendar.

Every second it adds up what actually wears the printer, while it prints:
    h    print hours (Moonraker history)
    km   X/Y travel, integrated from the live toolhead speed (motion_report)
    m    filament pushed through the extruder, metres (print_stats.filament_used)
    ab   abrasive filament, metres (CF / GF / glow / wood / metal fill in the material name)
    hot  hours with a nozzle above 250 degC (PTFE-lined hotends, heater wiring)
    pr   finished prints
    tc   tool changes

A task is due when ANY of its limits is reached (for example "rails: 200 h or 100 km or 90 days").
Tasks and what was done live in Moonraker's database (namespace fused, key maint): the dashboard
edits them, this thread adds the usage limits and publishes the result in the
_FUSED_MAINT macro (usage, tasks, due) for the dashboard, the phone app and push notifications.
FUSED_MAINT_DONE TASK=<id> marks a task done from anywhere (the app uses it).
"""
import json, logging, threading, time, urllib.request

log = logging.getLogger("fused-maint")
MACRO = "_FUSED_MAINT"
UNITS = ("h", "km", "m", "ab", "hot", "pr", "tc")
ABRASIVE = ("CF", "GF", "CARBON", "GLASS", "GLOW", "WOOD", "METAL", "STEEL", "COPPER", "BRONZE", "MARBLE")
# id, name, then limits (0 = not used) in hours, days, km, filament m, abrasive m, hot hours, prints, tool changes
DEFAULTS = [
    ("plate",  "Clean the build plate (IPA or soap)",         20,   0,   0,    0,   0,   0, 15,    0),
    ("wiper",  "Clean the nozzle wiper and purge bin",          60,   0,   0,    0,   0,   0, 40,    0),
    ("nozzle", "Inspect / replace the nozzle",                 300,   0,   0, 2500, 300,   0,  0,    0),
    ("gears",  "Clean the extruder gears",                       0, 180,   0, 1500,   0,   0,  0,    0),
    ("rails",  "Clean and lubricate the linear rails",         200,  90, 100,    0,   0,   0,  0,    0),
    ("belts",  "Check belt tension (Resonance lab → belts)",   300,  90, 150,    0,   0,   0,  0,    0),
    ("docks",  "Check tool docks and pickup alignment",        150,  60,   0,    0,   0,   0,  0, 2000),
    ("zscrew", "Grease Z lead screws",                         400, 180,   0,    0,   0,   0,  0,    0),
    ("fans",   "Clean fans and hotend fins",                   250, 120,   0,    0,   0,   0,  0,    0),
    ("filter", "Replace the carbon / HEPA filter",             500, 180,   0,    0,   0,   0,  0,    0),
    ("ptfe",   "Inspect PTFE tubes and filament paths",        300, 180,   0,    0,   0, 120,  0,    0),
    ("wires",  "Check heater and thermistor wiring",          1000, 365,   0,    0,   0, 500,  0,    0),
    ("backup", "Back up the printer config",                     0,  30,   0,    0,   0,   0,  0,    0),
]
LIMIT_KEYS = ("h", "d", "km", "m", "ab", "hot", "pr", "tc")
UNIT_TXT = {"h": "print h", "km": "km", "m": "m filament", "ab": "m abrasive", "hot": "h above 250°C", "pr": "prints", "tc": "tool changes", "d": "days"}


def default_tasks():
    return [dict({"id": d[0], "n": d[1]}, **{k: v for k, v in zip(LIMIT_KEYS, d[2:]) if v}) for d in DEFAULTS]


def task_state(t, done, usage, now=None):
    """-> (fraction of the nearest limit, unit of that limit, amount left). 1.0 or more = due."""
    now = now or time.time()
    d = done.get(t["id"]) or {}
    base = dict(d.get("u") or {}); base.setdefault("h", d.get("h", 0.0))
    best = (0.0, "", 0.0)
    for k in LIMIT_KEYS:
        lim = float(t.get(k) or 0)
        if lim <= 0:
            continue
        if k == "d":
            used = (now - float(d.get("t") or now)) / 86400.0
        else:
            used = float(usage.get(k, 0.0)) - float(base.get(k, 0.0))
        p = max(0.0, used) / lim
        if p > best[0] or not best[1]:
            best = (p, k, lim - used)
    return best


class Maint(threading.Thread):
    def __init__(self, cfg, mr, cfgdir, now=time.time):
        super().__init__(daemon=True, name="fused-maint")
        self.mr, self.now = mr, now
        self.usage = {k: 0.0 for k in UNITS}
        self.last_t = None; self.last_fil = None; self.last_ext = None; self.last_state = None
        self.last_pub = 0.0; self.last_save = 0.0; self.prev_due = None; self.hours0 = None
        self.mt = None
        self.warned = False; self._chk_t = -1e9; self._has = False; self._last_sig = None

    # -- Moonraker database
    def db_get(self, key):
        try:
            with urllib.request.urlopen(self.mr.url + "/server/database/item?namespace=fused&key=" + key, timeout=5) as r:
                return json.loads(r.read().decode())["result"]["value"]
        except Exception:
            return None

    def db_set(self, key, value):
        try:
            self.mr._req("/server/database/item", json.dumps({"namespace": "fused", "key": key, "value": value}).encode())
        except Exception as e:
            log.warning("db save %s: %s", key, e)

    def load(self):
        u = self.db_get("usage")
        if isinstance(u, dict):
            for k in UNITS:
                self.usage[k] = float(u.get(k, 0.0) or 0.0)
        mt = self.db_get("maint")
        if not isinstance(mt, dict) or not mt.get("tasks"):
            mt = {"tasks": default_tasks(), "done": {}}
        self.merge_defaults(mt)
        self.mt = mt

    def merge_defaults(self, mt):
        """Older task lists (hours / days only) get the new usage limits; user edits are kept."""
        have = {t.get("id"): t for t in mt["tasks"]}
        changed = False
        for t in default_tasks():
            cur = have.get(t["id"])
            if cur is None:
                mt["tasks"].append(t); changed = True
                continue
            for k in ("km", "m", "ab", "hot", "pr", "tc"):
                if k in t and k not in cur:
                    cur[k] = t[k]; changed = True
        mt.setdefault("done", {})
        for d in mt["done"].values():                    # records from before usage tracking: count from now
            if isinstance(d, dict) and "u" not in d:
                d["u"] = dict(self.usage, h=d.get("h", 0.0)); changed = True
        for t in mt["tasks"]:
            if t["id"] not in mt["done"]:                 # start counting from today, not from zero
                mt["done"][t["id"]] = {"h": self.usage["h"], "t": self.now(), "u": dict(self.usage), "init": True}; changed = True
        if changed:
            self.db_set("maint", mt)
        return changed

    # -- usage
    def sample(self, st):
        t = self.now(); dt = 0.0 if self.last_t is None else min(5.0, t - self.last_t); self.last_t = t
        ps = st.get("print_stats") or {}; state = ps.get("state")
        printing = state == "printing"
        if printing and dt > 0:
            v = float((st.get("motion_report") or {}).get("live_velocity") or 0.0)
            self.usage["km"] += v * dt / 1e6
            ext = st.get("extruder") or {}
            if float(ext.get("temperature") or 0) > 250:
                self.usage["hot"] += dt / 3600.0
        fil = float(ps.get("filament_used") or 0.0)
        if self.last_fil is not None and fil > self.last_fil and state in ("printing", "paused"):
            m = (fil - self.last_fil) / 1000.0
            self.usage["m"] += m
            if self.abrasive(st):
                self.usage["ab"] += m
        self.last_fil = fil if state in ("printing", "paused") else 0.0
        ex = (st.get("toolhead") or {}).get("extruder")
        if printing and self.last_ext and ex and ex != self.last_ext:
            self.usage["tc"] += 1
        self.last_ext = ex
        if self.last_state == "printing" and state == "complete":
            self.usage["pr"] += 1
        self.last_state = state

    def abrasive(self, st):
        mats = []
        sp = (st.get("gcode_macro _FUSED_TOOLS") or {}).get("spools") or {}
        ex = (st.get("toolhead") or {}).get("extruder") or "extruder"
        tn = "T" + (ex[8:] or "0")
        if isinstance(sp, dict) and isinstance(sp.get(tn), dict):
            mats.append(str(sp[tn].get("type", "")))
        mm = st.get("mmu") or {}
        if isinstance(mm.get("active_filament"), dict):
            mats.append(str(mm["active_filament"].get("material", "")))
        return any(a in m.upper() for m in mats for a in ABRASIVE)

    def hours(self):
        try:
            with urllib.request.urlopen(self.mr.url + "/server/history/totals", timeout=5) as r:
                return float(json.loads(r.read().decode())["result"]["job_totals"]["total_print_time"]) / 3600.0
        except Exception:
            return None

    # -- tasks
    def evaluate(self):
        rows, due = [], []
        for t in self.mt["tasks"]:
            p, unit, left = task_state(t, self.mt["done"], self.usage, self.now())
            label = ("%d %s overdue" % (round(-left), UNIT_TXT.get(unit, unit))) if p >= 1 and unit else \
                    ("in %s %s" % (("%.0f" % left) if left >= 10 or unit != "km" else ("%.1f" % left), UNIT_TXT.get(unit, unit)) if unit else "")
            rows.append([t["id"], t.get("n", t["id"])[:60], round(min(p, 9.99), 3), label])
            if p >= 1:
                due.append(t["id"])
        rows.sort(key=lambda r: -r[2])
        return rows, due

    def done(self, tid, note=""):
        if not self.mt:
            return
        self.mt["done"][tid] = {"h": self.usage["h"], "t": self.now(), "u": dict(self.usage)}
        log_ = self.mt.setdefault("log", {}).setdefault(tid, [])
        log_.append({"h": self.usage["h"], "t": self.now(), "note": note[:140] or "done (phone/console)"})
        self.mt["log"][tid] = log_[-20:]
        self.db_set("maint", self.mt)
        self.mr.say("Fused Maint: '%s' marked done" % next((t.get("n", tid) for t in self.mt["tasks"] if t["id"] == tid), tid))

    def mr_has(self, macro):
        """True when Klipper has the macro (checked at most once a minute)."""
        t = self.now()
        if t - self._chk_t > 60:
            self._chk_t = t
            try:
                self._has = ("gcode_macro " + macro) in (self.mr._req("/printer/objects/list").get("objects") or [])
            except Exception:
                self._has = False
        return self._has

    def publish(self, force=False):
        rows, due = self.evaluate()
        from fused_guard import setvar
        usage = {k: round(v, 3) for k, v in self.usage.items()}
        sig = repr((usage, rows, due))
        if sig == self._last_sig and not force:          # nothing changed: don't spam the console
            return
        self._last_sig = sig
        setvar(self.mr, MACRO, "usage", usage)
        setvar(self.mr, MACRO, "tasks", rows)
        setvar(self.mr, MACRO, "due", due)
        new = [d for d in due if self.prev_due is not None and d not in self.prev_due]
        if new:
            names = [r[1] for r in rows if r[0] in new]
            self.mr.say("Fused Maint: due now: " + ", ".join(names))
        self.prev_due = due

    def step(self):
        st = self.mr.query("print_stats", "motion_report", "extruder", "toolhead", "gcode_macro _FUSED_TOOLS", "mmu", MACRO)
        self.sample(st)
        # fused_maint.cfg not loaded yet (older fused.cfg, or Klipper not restarted since the update):
        # keep counting usage, but don't send SET_GCODE_VARIABLE to a macro Klipper doesn't know.
        has = ("gcode_macro " + MACRO) in st or self.mr_has(MACRO)
        if not has:
            if not self.warned:
                log.warning("maint: macro %s is not loaded; add [include fused_maint.cfg] to fused.cfg and restart Klipper", MACRO)
                self.warned = True
            t = self.now()
            if self.mt is None:
                self.load()
            if t - self.last_save > 300:
                self.db_set("usage", {k: round(v, 4) for k, v in self.usage.items()}); self.last_save = t
            return
        self.warned = False
        req = str((st.get("gcode_macro " + MACRO) or {}).get("request") or "")
        if req:
            self.mr.gcode("SET_GCODE_VARIABLE MACRO=%s VARIABLE=request VALUE='\"\"'" % MACRO)
            if req.startswith("done:"):
                self.done(req[5:].strip())
                self.publish(True)
            elif req == "reload":
                self.mt = None
        t = self.now()
        if t - self.last_pub > 60 or self.mt is None:
            h = self.hours()
            if h is not None:
                self.usage["h"] = h
            if self.mt is None:
                self.load()
            else:
                fresh = self.db_get("maint")              # pick up edits made on the dashboard
                if isinstance(fresh, dict) and fresh.get("tasks"):
                    self.mt = fresh; self.merge_defaults(self.mt)
            self.publish(); self.last_pub = t
        if t - self.last_save > 300:
            self.db_set("usage", {k: round(v, 4) for k, v in self.usage.items()}); self.last_save = t

    def run(self):
        time.sleep(15)
        while True:
            try:
                self.step()
            except Exception as e:
                log.debug("maint: %s", e)
            time.sleep(1)
