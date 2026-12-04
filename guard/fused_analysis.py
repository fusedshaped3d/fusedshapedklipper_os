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


def _belt_peak(path):
    """Main belt peak of one sweep (15-140 Hz), its sharpness and whether it is doubled."""
    import numpy as np
    r = resonance_summary(path)
    f, p = np.array(r["freq"]), np.array(r["psd"]["xyz"])
    band = (f >= 15) & (f <= 140)
    if band.sum() < 5:
        band = f > 0
    idx = np.nonzero(band)[0]
    i = idx[int(np.argmax(p[idx]))]
    pk = float(f[i])
    if 0 < i < len(p) - 1:
        y0, y1, y2 = p[i - 1], p[i], p[i + 1]
        den = y0 - 2 * y1 + y2
        off = 0.5 * (y0 - y2) / den if den else 0.0
        pk = float(f[i] + max(-0.5, min(0.5, off)) * (f[1] - f[0]))
    top = float(p[i])
    sharp = top / (float(np.median(p[idx])) + 1e-9)
    # a second strong peak more than 6 Hz away = the belt rings at two frequencies (rubbing or uneven)
    far = idx[np.abs(f[idx] - pk) > 6]
    second = float(p[far].max()) if len(far) else 0.0
    return {"r": r, "freq": r["freq"], "psd": r["psd"]["xyz"], "peak": round(pk, 1), "top": top,
            "sharp": round(sharp, 1), "double": bool(second > 0.7 * top), "weak": top < 1e2}


def belt_cart_summary(px, py, kin="cartesian"):
    """Bed slinger / cartesian: the X and Y belts have different lengths, so they are judged on their own."""
    bx, by = _belt_peak(px), _belt_peak(py)
    belts = []
    for key, lab, b in (("x", "X belt", bx), ("y", "Y belt (bed)", by)):
        if b["weak"]:
            st, msg = "minor", "Very little vibration: check the accelerometer is firmly mounted%s." % (" on the bed (or set accel_chip_y)" if key == "y" else " on the toolhead")
        elif b["double"]:
            st, msg = "minor", "Two peaks: the belt may be loose, twisted or rubbing. Check it runs straight, tighten slightly and test again."
        else:
            st, msg = "ok", "One clean peak: belt looks fine."
        belts.append({"key": key, "label": lab, "peak": b["peak"], "sharp": b["sharp"], "status": st, "advice": msg})
    sev = "ok" if all(b["status"] == "ok" for b in belts) else "minor"
    advice = "Both belts ring cleanly." if sev == "ok" else " ".join("%s: %s" % (b["label"], b["advice"]) for b in belts if b["status"] != "ok")
    return {"type": "belts", "kin": "cart", "kinematics": kin, "t": max(bx["r"]["t"], by["r"]["t"]), "freq": bx["freq"],
            "series": {"x": bx["psd"], "y": [float("%.4g" % v) for v in __import__("numpy").interp(bx["freq"], by["freq"], by["psd"])]},
            "belts": belts, "severity": sev, "advice": advice}


def belt_delta_summary(pa, pb, pc, kin="delta"):
    """Delta: the three tower belts are the same length, so their peaks should match."""
    import numpy as np
    T = [("a", "Tower A", _belt_peak(pa)), ("b", "Tower B", _belt_peak(pb)), ("c", "Tower C", _belt_peak(pc))]
    peaks = [b["peak"] for _, _, b in T]
    spread = round(max(peaks) - min(peaks), 1)
    lo = T[int(np.argmin(peaks))]
    weak = any(b["weak"] for _, _, b in T)
    sev = "ok" if spread < 3 else "minor" if spread <= 6 else "major"
    turns = "" if sev == "ok" else "1/4" if spread <= 6 else "1/2" if spread <= 12 else "1"
    if weak:
        sev, advice = "minor", "Very little vibration recorded: check the accelerometer is firmly mounted on the effector, then test again."
    elif sev == "ok":
        advice = "Tower belts look evenly tensioned."
    else:
        advice = "%s rings %.1f Hz lower than the others: tighten it about %s turn and test again." % (lo[1], spread, turns)
    f0 = T[0][2]["freq"]
    return {"type": "belts", "kin": "delta", "kinematics": kin, "t": max(b["r"]["t"] for _, _, b in T), "freq": f0,
            "series": {k: [float("%.4g" % v) for v in np.interp(f0, b["freq"], b["psd"])] for k, _, b in T},
            "belts": [{"key": k, "label": lab, "peak": b["peak"], "sharp": b["sharp"]} for k, lab, b in T],
            "looser": lo[0], "spread": spread, "delta": spread, "severity": sev, "turns": turns, "action": "" if sev == "ok" else "tighten",
            "advice": advice}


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
            m = re.search(r"_(belt_(?:a|b|x|y|ta|tb|tc))\.csv$", p)
            if m:
                belts[m.group(1)] = p
            if self._changed(p) and not m:
                s = resonance_summary(p)
                self._write("resonance_%s.json" % re.sub(r"\W", "_", os.path.basename(p)[11:-4]), s)
        # newest complete set wins: CoreXY (a, b), bed slinger (x, y) or delta (ta, tb, tc)
        sets = [(n, ks) for n, ks in (("corexy", ("belt_a", "belt_b")), ("cart", ("belt_x", "belt_y")),
                                      ("delta", ("belt_ta", "belt_tb", "belt_tc"))) if all(k in belts for k in ks)]
        if sets:
            n, ks = max(sets, key=lambda x: min(os.path.getmtime(belts[k]) for k in x[1]))
            key = tuple(os.path.getmtime(belts[k]) for k in ks)
            if self.seen.get("belts") != key and time.time() - max(key) > 2:
                self.seen["belts"] = key
                fs = [belts[k] for k in ks]
                r = belt_summary(*fs) if n == "corexy" else belt_cart_summary(*fs) if n == "cart" else belt_delta_summary(*fs)
                if n == "corexy":
                    r["kin"] = "corexy"
                self._write("belts.json", r)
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
