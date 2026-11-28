#!/usr/bin/env python3
"""Fused Tools - toolchanger helpers for Fused OS (runs inside the fused-guard service).

  preheat   reads ahead in the G-code file and heats the next tool before its tool change,
            drops idle tools to standby, and turns off tools that are not used again
  stats     per-tool print hours, tool changes, filament used, heat-up time, nozzle hours
  toolcal   camera X/Y tool-offset calibration: a camera under the nozzles, circle centre by
            gradient voting (Hough-style radial symmetry), 2x2 pixel->mm matrix measured by
            moving the reference tool, offsets = old offset - measured error
  pascan    camera scoring of the "Pressure advance lines" test print through the bed
            homography (bed corners marked on the AI Guard page)
  nfc       OpenSpool NFC tags (NTAG215 / NTAG216 with a JSON record) through a PN532 reader

All state goes to the _FUSED_TOOLS macro (klipper/fused_tools.cfg) and to
<data_dir>/tools.json, which survives Klipper restarts.
"""
import io, json, logging, os, re, threading, time, urllib.request

log = logging.getLogger("fused-tools")
TOOL_RE = re.compile(rb"^\s*(?:T(\d+)|FUSED_T\s+T=(\d+)|SELECT_TOOL\s+T=(\d+))\b", re.I)
TEMP_RE = re.compile(rb"^\s*M10[49]\b(?=.*\bS(\d+(?:\.\d+)?))(?=.*\bT(\d+))", re.I)


# ------------------------------------------------------------ image maths
def gray_full(jpeg, max_w=800):
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(jpeg)).convert("L")
    if im.width > max_w:
        im = im.resize((max_w, round(im.height * max_w / im.width)))
    return np.asarray(im, dtype=np.float32)


def nozzle_center(g, rmin=8, rmax=70, step=2):
    """Centre of the round nozzle tip seen from below.
    Every strong edge pixel votes along its gradient direction at radii rmin..rmax, both ways
    (a bright face on a dark background and a dark orifice both vote for the same centre).
    The accumulator peak, refined by a weighted centroid, is the centre. Returns (x, y, conf)."""
    import numpy as np
    a = g - g.mean()
    gx = np.zeros_like(a); gy = np.zeros_like(a)
    gx[1:-1, 1:-1] = (a[1:-1, 2:] - a[1:-1, :-2]) * 2 + (a[:-2, 2:] - a[:-2, :-2]) + (a[2:, 2:] - a[2:, :-2])
    gy[1:-1, 1:-1] = (a[2:, 1:-1] - a[:-2, 1:-1]) * 2 + (a[2:, :-2] - a[:-2, :-2]) + (a[2:, 2:] - a[:-2, 2:])
    mag = np.hypot(gx, gy)
    thr = np.percentile(mag, 92)
    ys, xs = np.nonzero(mag > max(thr, 1e-3))
    if len(xs) < 20:
        return None
    if len(xs) > 30000:
        k = np.random.default_rng(0).choice(len(xs), 30000, replace=False)
        ys, xs = ys[k], xs[k]
    m = mag[ys, xs]; ux = gx[ys, xs] / m; uy = gy[ys, xs] / m
    h, w = g.shape
    acc = np.zeros((h, w), np.float32)
    for r in range(rmin, rmax + 1, step):
        for s in (1, -1):
            cx = np.rint(xs + s * r * ux).astype(int); cy = np.rint(ys + s * r * uy).astype(int)
            ok = (cx >= 0) & (cx < w) & (cy >= 0) & (cy < h)
            np.add.at(acc, (cy[ok], cx[ok]), 1.0)
    for _ in range(2):                                   # 5x5 box blur, twice
        c = np.cumsum(np.cumsum(np.pad(acc, 3), 0), 1)
        acc = (c[5:, 5:] - c[:-5, 5:] - c[5:, :-5] + c[:-5, :-5])[:h, :w] / 25.0
    py, px = np.unravel_index(np.argmax(acc), acc.shape)
    y0, y1, x0, x1 = max(py - 4, 0), min(py + 5, h), max(px - 4, 0), min(px + 5, w)
    win = acc[y0:y1, x0:x1]; win = np.clip(win - win.min(), 0, None)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    tot = win.sum() or 1.0
    conf = float(acc[py, px] / (acc.mean() + 1e-6))
    return float((xx * win).sum() / tot), float((yy * win).sum() / tot), conf


def bilinear(g, u, v):
    import numpy as np
    h, w = g.shape
    u = np.clip(u, 0, w - 1.001); v = np.clip(v, 0, h - 1.001)
    x0 = u.astype(int); y0 = v.astype(int); fx = u - x0; fy = v - y0
    return (g[y0, x0] * (1 - fx) * (1 - fy) + g[y0, x0 + 1] * fx * (1 - fy) +
            g[y0 + 1, x0] * (1 - fx) * fy + g[y0 + 1, x0 + 1] * fx * fy)


def pa_scan(g, H, pat):
    """Score each pressure-advance line. pat: cx, y0, n, pitch, start, step (mm, from the dashboard
    generator: slow cx-40..cx-20, fast cx-20..cx+20, slow cx+20..cx+40).
    For each line the bed is resampled top-down at 0.1 mm through the homography, the line
    width is measured per column, and the score is the width error at the two speed changes
    (bulge or gap) plus the unevenness of the fast section. Lowest score = best K."""
    import numpy as np
    cx, y0, n, pitch = pat["cx"], pat["y0"], int(pat["n"]), pat.get("pitch", 5.0)
    xs = np.arange(cx - 44, cx + 44, 0.1)
    off = np.arange(-2.4, 2.41, 0.1)
    def to_px(X, Y):
        d = H[2, 0] * X + H[2, 1] * Y + H[2, 2]
        return (H[0, 0] * X + H[0, 1] * Y + H[0, 2]) / d, (H[1, 0] * X + H[1, 1] * Y + H[1, 2]) / d
    a, b = to_px(np.array([cx - 1, cx + 1]), np.array([y0, y0]))
    ppmm = float(np.hypot(a[1] - a[0], b[1] - b[0]) / 2)
    out = []
    for i in range(n):
        yy = y0 + i * pitch
        X, Y = np.meshgrid(xs, yy + off)
        u, v = to_px(X, Y)
        p = bilinear(g, u, v)                                    # rows: across the line
        bg = np.median(np.concatenate([p[:4], p[-4:]]), axis=0)
        sd = np.std(np.concatenate([p[:4], p[-4:]]) - bg) + 2.0
        dv = np.clip(np.abs(p[6:-6] - bg) - sd, 0, None)
        peak = np.percentile(dv.max(0), 90)
        if peak < max(4 * sd, 15):
            out.append({"line": i + 1, "k": round(pat["start"] + i * pat["step"], 4), "score": None})
            continue
        # integrated contrast / line contrast = width; blur spreads a line but keeps its integral
        wdt = dv.sum(0) * 0.1 / peak                              # mm, per column
        k = lambda x: int(round((x - xs[0]) / 0.1))
        fast = wdt[k(cx - 15):k(cx + 15)]
        if fast.mean() < 0.15:
            out.append({"line": i + 1, "k": round(pat["start"] + i * pat["step"], 4), "score": None})
            continue
        wf = float(np.median(fast))
        acc = wdt[k(cx - 22):k(cx - 17)]; dec = wdt[k(cx + 17):k(cx + 22)]
        sc = (abs(acc.mean() - wf) + abs(dec.max() - wf) + abs(dec.min() - wf) * .5 + fast.std()) / max(wf, .2)
        out.append({"line": i + 1, "k": round(pat["start"] + i * pat["step"], 4), "score": round(float(sc), 3),
                    "width": round(wf, 2)})
    good = [o for o in out if o["score"] is not None]
    best = min(good, key=lambda o: o["score"]) if good else None
    return {"lines": out, "best": best, "px_per_mm": round(ppmm, 2),
            "reliable": bool(best) and ppmm >= 6 and len(good) >= max(3, n * .6)}


# ------------------------------------------------------------ service
class Tools(threading.Thread):
    MACRO = "_FUSED_TOOLS"

    def __init__(self, cfg, mr, data_dir):
        super().__init__(daemon=True, name="fused-tools")
        self.cfg, self.mr, self.dir = cfg, mr, data_dir
        self.gdir = os.path.expanduser(cfg.get("gcode_dir", "~/printer_data/gcodes"))
        self.path = os.path.join(data_dir, "tools.json")
        try:
            self.db = json.load(open(self.path))
        except Exception:
            self.db = {}
        self.db.setdefault("stats", {}); self.db.setdefault("spools", {})
        self.index = None; self.index_file = None
        self.rate = []                       # (time, file_position)
        self.pre_t = {}                      # tool -> (time preheat sent, target)
        self.last = {}; self.dirty = False; self.saved_t = 0; self.pushed = {}
        self.nfc = None

    # --- helpers
    def var(self, k, v):
        if isinstance(v, str):
            v = "'\"%s\"'" % v.replace('"', "'")
        elif isinstance(v, bool):
            v = "True" if v else "False"
        elif isinstance(v, (dict, list)):
            v = '"%s"' % repr(v).replace('"', "'")
        self.mr.gcode("SET_GCODE_VARIABLE MACRO=%s VARIABLE=%s VALUE=%s" % (self.MACRO, k, v))

    def say(self, msg, err=False):
        self.mr.gcode('RESPOND %sMSG="Fused Tools: %s"' % ("TYPE=error " if err else "", msg.replace('"', "'")))

    def save(self):
        if not self.dirty or time.time() - self.saved_t < 30:
            return
        try:
            tmp = self.path + ".tmp"
            json.dump(self.db, open(tmp, "w"), indent=1); os.replace(tmp, self.path)
            self.dirty, self.saved_t = False, time.time()
        except Exception as e:
            log.warning("save: %s", e)

    def heater(self, st, t):
        o = st.get("tool T%d" % t) or {}
        return o.get("extruder") or ("extruder" if t == 0 else "extruder%d" % t)

    def stat(self, t):
        return self.db["stats"].setdefault(str(t), {"changes": 0, "print_s": 0.0, "filament_mm": 0.0,
                                                     "nozzle_s": 0.0, "heat_s": None, "temp": None})

    # --- G-code look-ahead index
    def build_index(self, fn):
        p = os.path.join(self.gdir, fn)
        ch, temps = [], {}
        try:
            with open(p, "rb") as f:
                pos = 0
                for line in f:
                    if line[:1] in (b"T", b"t", b"F", b"S", b" ") or line[:3] in (b"M10",):
                        m = TOOL_RE.match(line)
                        if m:
                            ch.append((pos, int(next(x for x in m.groups() if x))))
                        else:
                            m = TEMP_RE.match(line)
                            if m and float(m.group(1)) > 0:
                                temps.setdefault(int(m.group(2)), []).append((pos, float(m.group(1))))
                    pos += len(line)
        except Exception as e:
            log.warning("index %s: %s", fn, e)
            return None
        log.info("indexed %s: %d tool changes", fn, len(ch))
        return {"changes": ch, "temps": temps}

    def temp_for(self, t, pos, st):
        tl = (self.index or {}).get("temps", {}).get(t) or []
        before = [v for p, v in tl if p <= pos + 4096]
        if before:
            return before[-1]
        if tl:
            return tl[0][1]
        return self.stat(t).get("temp") or (st.get(self.heater(st, self.active(st))) or {}).get("target") or 0

    @staticmethod
    def active(st):
        tc = st.get("toolchanger") or {}
        n = tc.get("tool_number")
        if n is not None:
            return int(n)
        e = (st.get("toolhead") or {}).get("extruder", "extruder")
        return int(e[8:] or 0) if e.startswith("extruder") else 0

    # --- preheat / standby
    def preheat(self, st, v, printing):
        if not (printing and v.get("preheat")):
            return
        fn = st["print_stats"].get("filename")
        if fn != self.index_file:
            self.index_file, self.index = fn, self.build_index(fn)
            self.rate = []
        if not self.index:
            return
        pos = (st.get("virtual_sdcard") or {}).get("file_position") or 0
        now = time.time()
        self.rate = [r for r in self.rate if now - r[0] < 180] + [(now, pos)]
        if len(self.rate) < 5 or self.rate[-1][1] <= self.rate[0][1]:
            return
        bps = (self.rate[-1][1] - self.rate[0][1]) / max(self.rate[-1][0] - self.rate[0][0], 1)
        act = self.active(st)
        lead = float(v.get("preheat_s", 45)); stby = float(v.get("standby_temp", 150))
        stby_after = float(v.get("standby_after_s", 300))
        for t in (st.get("toolchanger") or {}).get("tool_numbers") or []:
            if t == act:
                continue
            h = self.heater(st, t); hs = st.get(h) or {}
            tgt, temp = hs.get("target") or 0, hs.get("temperature") or 0
            nxt = next((p for p, n in self.index["changes"] if p > pos and n == t), None)
            hs_learn = self.stat(t).get("heat_s") or 0
            need = max(lead, hs_learn * 1.25 + 5)
            if nxt is None:
                if tgt > 0 and v.get("off_unused", True):
                    self.mr.gcode("SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % h)
                continue
            eta = (nxt - pos) / bps
            want = self.temp_for(t, nxt, st)
            if eta <= need and want and tgt < want - 1:
                self.mr.gcode("SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f" % (h, want))
                self.pre_t[t] = (now, want, temp)
                log.info("preheat T%d to %.0f, change in %.0f s", t, want, eta)
            elif eta > stby_after + need and tgt > stby + 1:
                self.mr.gcode("SET_HEATER_TEMPERATURE HEATER=%s TARGET=%.0f" % (h, stby))
            pt = self.pre_t.get(t)
            if pt and temp >= pt[1] - 3:
                s = self.stat(t); d = now - pt[0]
                if pt[1] - pt[2] > 30:                      # only learn from a real heat-up
                    s["heat_s"] = round(d if not s.get("heat_s") else s["heat_s"] * .7 + d * .3, 1)
                    self.dirty = True
                del self.pre_t[t]

    # --- statistics
    def stats(self, st, printing):
        now = time.time(); act = self.active(st)
        ps = st["print_stats"]; fil = ps.get("filament_used") or 0
        L = self.last
        if L.get("tool") is not None and act != L["tool"] and act >= 0 and printing:
            self.stat(act)["changes"] += 1; self.dirty = True
        if printing and L.get("t") and act >= 0:
            dt = min(now - L["t"], 30); s = self.stat(act)
            s["print_s"] += dt; s["nozzle_s"] += dt
            if L.get("fil") is not None and fil >= L["fil"]:
                s["filament_mm"] += fil - L["fil"]
            tg = (st.get(self.heater(st, act)) or {}).get("target")
            if tg and tg > 150:
                s["temp"] = tg
            self.dirty = True
        self.last = {"tool": act, "t": now, "fil": fil if printing else None}

    # --- camera tool offset calibration
    def snap(self, url):
        with urllib.request.urlopen(url, timeout=6) as r:
            return r.read()

    def measure(self, url, n=5):
        import numpy as np
        rmin, rmax = int(self.cfg.get("nozzle_rmin", 8)), int(self.cfg.get("nozzle_rmax", 70))
        pts = []
        for _ in range(n):
            c = nozzle_center(gray_full(self.snap(url), 640), rmin, rmax)
            if c and c[2] > 3:
                pts.append(c[:2])
            time.sleep(.25)
        if len(pts) < 3:
            raise RuntimeError("nozzle not found in the camera picture (check focus and light)")
        p = np.array(pts)
        return p.mean(0), float(p.std(0).max())

    def toolcal(self, st, v):
        import numpy as np
        url = self.cfg.get("nozzle_cam_url", "").strip()
        if not url:
            return self.say("set nozzle_cam_url in guard.conf first", True)
        if "xyz" not in ((st.get("toolhead") or {}).get("homed_axes") or ""):
            return self.say("home the printer first", True)
        tools = [int(t) for t in (v.get("cal_tools") or (st.get("toolchanger") or {}).get("tool_numbers") or [])]
        cx, cy, cz = float(v.get("cam_x", 0)), float(v.get("cam_y", 0)), float(v.get("cam_z", 0))
        if not tools or not (cx or cy):
            return self.say("set the camera position (cam_x, cam_y, cam_z) on the Tools page", True)
        ref = tools[0]; res = {}; G = self.mr.gcode
        go = "G90\nG0 Z%.2f F1500\nG0 X%.3f Y%.3f F6000\nG0 Z%.2f F600\nM400\nG4 P600" % (cz + 5, cx, cy, cz)
        try:
            self.var("cal_state", "Reference tool T%d" % ref)
            G("T%d" % ref); G(go)
            c0, sd0 = self.measure(url)
            J = np.zeros((2, 2))
            for k, ax in enumerate("XY"):
                self.var("cal_state", "Measuring camera scale (%s)" % ax)
                G("G91\nG0 %s0.5 F600\nG90\nM400\nG4 P500" % ax)
                c1, _ = self.measure(url, 3)
                J[:, k] = (c1 - c0) / 0.5
                G("G91\nG0 %s-0.5 F600\nG90\nM400\nG4 P500" % ax)
            if abs(np.linalg.det(J)) < 1:
                raise RuntimeError("camera scale too small: move the camera closer or zoom in")
            Ji = np.linalg.inv(J); scale = float(np.sqrt(abs(np.linalg.det(J))))
            res[str(ref)] = {"dx": 0, "dy": 0, "std_um": round(sd0 / scale * 1000, 1), "ref": True}
            for t in tools[1:]:
                self.var("cal_state", "Measuring T%d" % t)
                G("T%d" % t); G(go)
                c, sd = self.measure(url)
                d = Ji @ (c - c0)
                o = st.get("tool T%d" % t) or {}
                ox, oy = float(o.get("gcode_x_offset") or 0), float(o.get("gcode_y_offset") or 0)
                res[str(t)] = {"dx": round(float(d[0]), 3), "dy": round(float(d[1]), 3), "old_x": ox, "old_y": oy,
                               "new_x": round(ox - float(d[0]), 3), "new_y": round(oy - float(d[1]), 3),
                               "std_um": round(sd / scale * 1000, 1)}
            G("G0 Z%.2f F1500\nT%d" % (cz + 10, ref))
            out = {"time": time.time(), "px_per_mm": round(scale, 1), "ref": ref, "tools": res}
            self.db["toolcal"] = out; self.dirty = True; self.saved_t = 0
            self.var("cal_results", out); self.var("cal_state", "done")
            worst = max((r["std_um"] for r in res.values()), default=0)
            self.say("tool offsets measured (repeatability %.0f um). Review and apply them on the Tools page." % worst)
        except Exception as e:
            self.var("cal_state", "failed: %s" % e); self.say("calibration stopped: %s" % e, True)

    def apply_cal(self):
        tpl = self.cfg.get("toolcal_apply", "SET_TOOL_PARAMETER TOOL={tool} PARAMETER=gcode_x_offset VALUE={x}\n"
                                            "SET_TOOL_PARAMETER TOOL={tool} PARAMETER=gcode_y_offset VALUE={y}").replace("\\n", "\n")
        r = (self.db.get("toolcal") or {}).get("tools") or {}
        for t, o in r.items():
            if not o.get("ref"):
                self.mr.gcode(tpl.format(tool=t, x=o["new_x"], y=o["new_y"]))
        self.say("offsets applied to %d tools (live until restart; SAVE_TOOL_PARAMETER or copy into the config to keep them)" % (len(r) - 1))

    # --- pressure advance camera scan
    def pascan(self, v):
        import numpy as np
        url = self.cfg.get("snapshot_url", "").strip()
        g = self.mr.query("gcode_macro _FUSED_GUARD").get("gcode_macro _FUSED_GUARD") or {}
        cr = g.get("bed_corners") or []
        pat = v.get("pa_pattern") or {}
        if len(cr) != 4 or not url or not pat:
            return self.say("mark the bed corners on the AI Guard page and print the PA lines first", True)
        ax = (self.mr.query("toolhead").get("toolhead") or {}).get("axis_maximum") or [300, 300]
        img = gray_full(self.snap(url), 1600)
        h, w = img.shape
        from fused_guard import Img
        H = Img.homography([(0, 0), (ax[0], 0), (ax[0], ax[1]), (0, ax[1])], [(c[0] * w, c[1] * h) for c in cr])
        r = pa_scan(img, H, pat); r["time"] = time.time()
        self.var("pa_result", r)
        b = r.get("best")
        self.say(("best line %d, K=%.4f" % (b["line"], b["k"]) if b else "no lines found") +
                 ("" if r["reliable"] else " (low confidence: %.1f px/mm, check by eye)" % r["px_per_mm"]))

    # --- NFC
    def nfc_tag(self, tag):
        v = self.mr.query("gcode_macro " + self.MACRO).get("gcode_macro " + self.MACRO) or {}
        t = int(v.get("nfc_target", -1))
        if t >= 0:
            self.db["spools"][str(t)] = tag; self.dirty = True; self.saved_t = 0
            self.var("spools", self.db["spools"]); self.var("nfc_target", -1)
            self.say("T%d: %s %s" % (t, tag.get("brand", ""), tag.get("type", "")))
        self.var("nfc_last", tag)

    def start_nfc(self):
        dev = self.cfg.get("nfc_device", "").strip()
        if not dev:
            return
        try:
            from fused_nfc import Reader
            self.nfc = Reader(dev, self.nfc_tag); self.nfc.start()
        except Exception as e:
            log.warning("NFC reader not started: %s", e)

    # --- main loop
    def run(self):
        self.start_nfc()
        was = False
        while True:
            try:
                objs = self.mr.objects()
                q = ["print_stats", "virtual_sdcard", "toolhead", "gcode_macro " + self.MACRO] + [
                    o for o in objs if o == "toolchanger" or o.startswith("tool ") or o.startswith("extruder")]
                st = self.mr.query(*q)
                v = st.get("gcode_macro " + self.MACRO)
                if v is None:
                    time.sleep(20); continue
                printing = st["print_stats"].get("state") == "printing"
                if printing and not was:
                    self.var("toolmap", {}); self.var("empty", [])
                was = printing
                # keep the spool table: Klipper restarts reset macro variables
                ms = v.get("spools") or {}
                if ms and ms != self.db["spools"]:
                    self.db["spools"] = ms; self.dirty = True
                elif not ms and self.db["spools"]:
                    self.var("spools", self.db["spools"])
                req = v.get("request") or ""
                if req:
                    self.var("request", "")
                    if req == "toolcal": self.toolcal(st, v)
                    elif req == "toolcal_apply": self.apply_cal()
                    elif req == "pascan": self.pascan(v)
                    elif req.startswith("nozzle_reset:"):
                        self.stat(int(req[13:]))["nozzle_s"] = 0.0; self.dirty = True; self.saved_t = 0
                    elif req == "nfc_write" and self.nfc:
                        self.nfc.write_next(v.get("nfc_write") or {})
                        self.say("hold a blank tag on the reader")
                self.preheat(st, v, printing)
                self.stats(st, printing)
                pub = {k: {**s, "print_h": round(s["print_s"] / 3600, 2), "nozzle_h": round(s["nozzle_s"] / 3600, 2),
                           "filament_m": round(s["filament_mm"] / 1000, 1)} for k, s in self.db["stats"].items()}
                for s in pub.values():
                    for k in ("print_s", "nozzle_s", "filament_mm"):
                        s.pop(k, None)
                if pub != self.pushed.get("stats") and time.time() - self.pushed.get("t", 0) > 20:
                    self.var("stats", pub); self.pushed = {"stats": pub, "t": time.time()}
                if self.db.get("toolcal") and not v.get("cal_results"):
                    self.var("cal_results", self.db["toolcal"])
                self.save()
            except Exception as e:
                log.error("%s", e); time.sleep(5)
            time.sleep(2)
