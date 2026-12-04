"""Fused OS - resonance and vibration analysis (runs inside the fused-guard service).

Klipper writes its test results to /tmp, where the dashboard can't reach them.
This thread watches /tmp, turns each new file into a small JSON summary and
writes it to ~/printer_data/config/fused/analysis/, which Moonraker serves.

  calibration_data_<axis>_<name>.csv  (SHAPER_CALIBRATE)  -> shaper_<axis>.json
  resonances_<axis>_<name>.csv        (TEST_RESONANCES)   -> resonance_<name>.json
  resonances_*_belt_a.csv + belt_b    (FUSED_BELT_TEST)   -> belts.json
  <chip>-fsweep_<axis>_<speed>.csv    (FUSED_VIBRATION_SWEEP, raw accel) -> sweep_<axis>.json
"""
import glob, json, logging, os, re, threading, time

log = logging.getLogger("fused-analysis")
MAX_F = 200.0


def _read_csv(path):
    import numpy as np
    with open(path) as f:
        header = f.readline().lstrip("#").strip().split(",")
    data = np.genfromtxt(path, delimiter=",", skip_header=1)
    if data.ndim == 1:
        data = data[None, :]
    return header, data


def _peaks(freq, psd, n=3):
    import numpy as np
    if len(psd) < 5:
        return []
    thr = psd.max() * 0.15
    idx = [i for i in range(2, len(psd) - 2)
           if psd[i] > thr and psd[i] == psd[i - 2:i + 3].max()]
    idx = sorted(idx, key=lambda i: -psd[i])[:n]
    return [{"freq": round(float(freq[i]), 1), "psd": float(psd[i])} for i in sorted(idx)]


def _down(freq, *cols, step=1.0):
    import numpy as np
    m = freq <= MAX_F
    f = freq[m]
    grid = np.arange(max(f.min(), 1.0), f.max(), step)
    return [round(float(x), 1) for x in grid], [[float("%.4g" % v) for v in np.interp(grid, f, c[m])] for c in cols]


def shaper_summary(path):
    header, d = _read_csv(path)
    axis = re.search(r"calibration_data_([^_]+)_", os.path.basename(path)).group(1)
    freq = d[:, 0]
    cols = {h: d[:, i] for i, h in enumerate(header)}
    psd_cols = ["psd_x", "psd_y", "psd_z", "psd_xyz"]
    g, vals = _down(freq, *[cols[c] for c in psd_cols])
    shapers = {}
    for i, h in enumerate(header):
        m = re.match(r"(\w+)\(([\d.]+)\)", h)
        if m:
            _, sv = _down(freq, d[:, i])
            shapers[m.group(1)] = {"freq": float(m.group(2)), "resp": sv[0]}
    return {"type": "shaper", "axis": axis, "file": os.path.basename(path), "t": os.path.getmtime(path),
            "freq": g, "psd": dict(zip(["x", "y", "z", "xyz"], vals)), "shapers": shapers,
            "peaks": _peaks(freq[freq <= MAX_F], cols["psd_xyz"][freq <= MAX_F])}


def resonance_summary(path):
    header, d = _read_csv(path)
    freq = d[:, 0]
    cols = {h: d[:, i] for i, h in enumerate(header)}
    g, vals = _down(freq, cols["psd_x"], cols["psd_y"], cols["psd_z"], cols["psd_xyz"])
    return {"type": "resonance", "file": os.path.basename(path), "t": os.path.getmtime(path), "freq": g,
            "psd": dict(zip(["x", "y", "z", "xyz"], vals)),
            "peaks": _peaks(freq[freq <= MAX_F], cols["psd_xyz"][freq <= MAX_F])}


def belt_summary(a, b):
    import numpy as np
    ra, rb = resonance_summary(a), resonance_summary(b)
    fa, fb = np.array(ra["freq"]), np.array(rb["freq"])
    pa, pb = np.array(ra["psd"]["xyz"]), np.interp(fa, fb, rb["psd"]["xyz"])
    sim = float(np.dot(pa, pb) / (np.linalg.norm(pa) * np.linalg.norm(pb) + 1e-12)) * 100
    pka = ra["peaks"][-1]["freq"] if ra["peaks"] else None
    pkb = rb["peaks"][-1]["freq"] if rb["peaks"] else None
    # main belt peak: only 15-140 Hz (below is frame/motion noise, above is not the belt), refined to
    # a fraction of a hertz with a parabola through the top three points
    band = (fa >= 15) & (fa <= 140)
    if band.sum() < 5:
        band = fa > 0

    def peak(p):
        idx = np.nonzero(band)[0]
        i = idx[int(np.argmax(p[idx]))]
        if 0 < i < len(p) - 1:
            y0, y1, y2 = p[i - 1], p[i], p[i + 1]
            den = y0 - 2 * y1 + y2
            off = 0.5 * (y0 - y2) / den if den else 0.0
            return float(fa[i] + max(-0.5, min(0.5, off)) * (fa[1] - fa[0]))
        return float(fa[i])
    main_a, main_b = round(peak(pa), 1), round(peak(pb), 1)
    weak = max(pa[band].max(), pb[band].max()) < 1e2          # almost no vibration: sensor loose or not on the toolhead
    diff = abs(main_a - main_b)
    if sim > 90 and diff < 3:
        advice = "Belts look evenly tensioned."
    elif main_a > main_b:
        advice = "Belt A peaks %.1f Hz higher: loosen A slightly or tighten B." % diff
    else:
        advice = "Belt B peaks %.1f Hz higher: loosen B slightly or tighten A." % diff
    # easy-mode verdict for the dashboard pop-up: always tighten the looser (lower) belt
    sev = "ok" if sim > 90 and diff < 3 else "major" if sim < 80 or diff > 6 else "minor"
    if weak:
        sev, advice = "minor", "Very little vibration recorded: check the accelerometer is firmly mounted on the toolhead, then run the belt test again."
    turns = "" if sev == "ok" else "1/4" if diff <= 6 else "1/2" if diff <= 12 else "1"
    looser = "a" if main_a < main_b else "b"
    return {"type": "belts", "t": max(ra["t"], rb["t"]), "freq": ra["freq"], "a": ra["psd"]["xyz"],
            "looser": looser, "severity": sev, "turns": turns, "action": "" if sev == "ok" else "tighten",
            "b": [float("%.4g" % v) for v in pb], "similarity": round(sim, 1),
            "peak_a": main_a, "peak_b": main_b, "delta": round(diff, 1), "advice": advice,
            "peaks_a": ra["peaks"], "peaks_b": rb["peaks"], "pk_a": pka, "pk_b": pkb}


def sweep_summary(files, axis):
    import numpy as np
    pts = []
    for p in files:
        sp = int(re.search(r"fsweep_[xy]_(\d+)", p).group(1))
        _, d = _read_csv(p)
        if len(d) < 50:
            continue
        acc = d[:, 1:4] - d[:, 1:4].mean(axis=0)
        pts.append((sp, float(np.sqrt((acc ** 2).sum(axis=1).mean()))))
    pts.sort()
    if not pts:
        return None
    sp = [p[0] for p in pts]
    rms = [round(p[1], 1) for p in pts]
    med = float(np.median(rms))
    bad = [s for s, r in pts if r > med * 1.6]
    good = [s for s, r in pts if r <= med]
    return {"type": "sweep", "axis": axis, "t": max(os.path.getmtime(f) for f in files), "speeds": sp, "rms": rms,
            "median": round(med, 1), "resonant_speeds": bad, "quiet_speeds": good}


class Analyzer(threading.Thread):
    def __init__(self, out_dir, tmp="/tmp"):
        super().__init__(daemon=True)
        self.out, self.tmp, self.seen = os.path.expanduser(out_dir), tmp, {}
        os.makedirs(self.out, exist_ok=True)

    def _write(self, name, data):
        p = os.path.join(self.out, name)
        with open(p + ".tmp", "w") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(p + ".tmp", p)
        idx_p = os.path.join(self.out, "index.json")
        try:
            idx = json.load(open(idx_p))
        except Exception:
            idx = {}
        idx[name] = {"type": data.get("type"), "t": data.get("t")}
        with open(idx_p, "w") as f:
            json.dump(idx, f)
        log.info("analysis written: %s", name)

    def _changed(self, p):
        m = os.path.getmtime(p)
        if self.seen.get(p) == m or time.time() - m < 2:   # skip files still being written
            return False
        self.seen[p] = m
        return True

    def scan(self):
        for p in glob.glob(os.path.join(self.tmp, "calibration_data_*.csv")):
            if self._changed(p):
                s = shaper_summary(p)
                self._write("shaper_%s.json" % s["axis"], s)
        belts = {}
        for p in glob.glob(os.path.join(self.tmp, "resonances_*.csv")):
            m = re.search(r"_(belt_[ab])\.csv$", p)
            if m:
                belts[m.group(1)] = p
            if self._changed(p) and not m:
                s = resonance_summary(p)
                self._write("resonance_%s.json" % re.sub(r"\W", "_", os.path.basename(p)[11:-4]), s)
        if "belt_a" in belts and "belt_b" in belts:
            key = (os.path.getmtime(belts["belt_a"]), os.path.getmtime(belts["belt_b"]))
            if self.seen.get("belts") != key and time.time() - max(key) > 2:
                self.seen["belts"] = key
                self._write("belts.json", belt_summary(belts["belt_a"], belts["belt_b"]))
        for axis in "xy":
            files = glob.glob(os.path.join(self.tmp, "*-fsweep_%s_*.csv" % axis))
            if files:
                key = tuple(sorted(os.path.getmtime(f) for f in files))
                if self.seen.get("sweep" + axis) != key and time.time() - max(key) > 2:
                    self.seen["sweep" + axis] = key
                    s = sweep_summary(files, axis)
                    if s:
                        self._write("sweep_%s.json" % axis, s)

    def run(self):
        while True:
            try:
                self.scan()
            except Exception as e:
                log.error("analysis: %s", e)
            time.sleep(5)
