#!/usr/bin/env python3
"""Fused Guard v2 - print failure detection for Fused OS.

Camera checks (need one snapshot URL; detector models are optional):
  spaghetti    spaghetti / blobs, from the edges baseline or an ONNX model
  plate        build plate moved or missing (compared with an empty-plate reference)
  foreign      object or old print left on the plate before printing starts
  first_layer  nothing appeared on the plate after the first layer
  detach       print area stops changing (part knocked off, air printing, clog)
  layer_shift  experimental: print area jumps sideways while the plate stays put
  plate_type   the plate on the bed is not the one the file was sliced for
  chute        purge / waste chute piling up (needs roi_chute)

Accuracy measures (v3): every frame is lighting-normalised and compared on
gradients rather than raw brightness, so LED colour changes and daylight do not
look like failures; with the four bed corners marked in the dashboard, a
homography maps each object's footprint (from exclude_object) into the image,
so spaghetti is scored outside the expected print area; scores are smoothed
with an exponential moving average and need N bad frames in a row.

Sensor checks (no camera): fans (stalled tachometer), heaters (weak heater or
heater that keeps heating past target), drivers (TMC over-temperature flags),
temps (host / MCU / chamber limits) and filament (runout while printing).

State goes to the _FUSED_GUARD macro so the dashboard and Klipper both see it.
Each check is switched on/off and set to pause or notify from the dashboard.
"""
import configparser, io, json, logging, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request

log = logging.getLogger("fused-guard")
CAM_CHECKS = ["camera", "spaghetti", "plate", "foreign", "first_layer", "detach", "layer_shift"]
SENSOR_CHECKS = ["fans", "heaters", "drivers", "temps", "filament", "extrusion", "door", "stall"]
CAM_CHECKS += ["plate_type", "chute"]


def klit(v):
    """A Python literal that survives Klipper's G-code parser: Klipper cuts a line at any ';',
    shlex-splits the parameters ('#' comments, quotes) and then runs ast.literal_eval on VALUE.
    Strings are double-quoted with every risky character escaped (\\xNN / \\uNNNN), so the
    literal never contains ; # ' or a raw quote and can be wrapped in single quotes."""
    if v is None:
        return "None"
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return "None" if v != v or v in (float("inf"), float("-inf")) else repr(round(v, 6))
    if isinstance(v, str):
        out = []
        for ch in v:
            o = ord(ch)
            if ch in "\\\"'#;*" or o < 32 or o == 127:
                out.append("\\x%02x" % o)
            elif o > 126:
                out.append("\\u%04x" % o if o < 0x10000 else "\\U%08x" % o)
            else:
                out.append(ch)
        return '"' + "".join(out) + '"'
    if isinstance(v, dict):
        return "{" + ",".join("%s:%s" % (klit(k if isinstance(k, (int, float)) else str(k)), klit(x)) for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple, set)):
        return "[" + ",".join(klit(x) for x in v) + "]"
    return klit(str(v))


def kmsg(m):
    """Text for RESPOND MSG="...": no ';' (Klipper treats it as a comment) and no double quotes."""
    return str(m).replace(";", ",").replace('"', "'").replace("\n", " ").replace("\r", " ")


def setvar(mr, macro, k, v):
    mr.gcode("SET_GCODE_VARIABLE MACRO=%s VARIABLE=%s VALUE='%s'" % (macro, k, klit(v)))


class MoonrakerError(RuntimeError):
    def __init__(self, msg, status):
        super().__init__(msg)
        self.status = status


class Moonraker:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def _req(self, path, data=None, timeout=10):
        req = urllib.request.Request(self.url + path, data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())["result"]
        except urllib.error.HTTPError as e:            # surface Klipper's own message, keep the HTTP status
            try:
                msg = json.loads(e.read().decode())["error"]["message"]
            except Exception:
                msg = str(e)
            raise MoonrakerError(msg, e.code) from None

    @property
    def remote(self):
        """True when this service runs on a helper device (Pi/PC) and talks to a printer over the network,
        e.g. a Creality K1C/K2 or Snapmaker whose own board is too small for the AI and cloud services."""
        host = urllib.parse.urlparse(self.url).hostname or ""
        return host not in ("127.0.0.1", "localhost", "::1", "")

    def download(self, root, rel, dest, timeout=120):
        """Copy a printer file (e.g. root='gcodes') to a local path through Moonraker."""
        url = self.url + "/server/files/%s/%s" % (root, urllib.parse.quote(rel.lstrip("/")))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with urllib.request.urlopen(url, timeout=timeout) as r, open(dest + ".part", "wb") as f:
            while True:
                b = r.read(1 << 16)
                if not b:
                    break
                f.write(b)
        os.replace(dest + ".part", dest)
        return dest

    def upload(self, local, rel, root="gcodes", timeout=300):
        """Send a local file to the printer through Moonraker (multipart, streamed from disk)."""
        bnd = "----fused" + str(int(time.time() * 1000))
        d, name = os.path.split(rel.lstrip("/"))
        head = ("--%s\r\nContent-Disposition: form-data; name=\"root\"\r\n\r\n%s\r\n" % (bnd, root)
                + ("--%s\r\nContent-Disposition: form-data; name=\"path\"\r\n\r\n%s\r\n" % (bnd, d) if d else "")
                + "--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\nContent-Type: application/octet-stream\r\n\r\n" % (bnd, name)).encode()
        tail = ("\r\n--%s--\r\n" % bnd).encode()
        body = head + open(local, "rb").read() + tail
        req = urllib.request.Request(self.url + "/server/files/upload", data=body,
                                     headers={"Content-Type": "multipart/form-data; boundary=" + bnd})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode()).get("result")

    def objects(self):
        return self._req("/printer/objects/list")["objects"]

    def query(self, *objects):
        q = "&".join(urllib.parse.quote(o) for o in objects)
        return self._req("/printer/objects/query?" + q)["status"]

    def gcode(self, script, timeout=60):
        return self._req("/printer/gcode/script", json.dumps({"script": script}).encode(), timeout=timeout)

    def webcams(self):
        try:
            return self._req("/server/webcams/list").get("webcams", [])
        except Exception:
            return []

    def set_var(self, name, value):
        setvar(self, "_FUSED_GUARD", name, value)

    def say(self, msg, err=False):
        self.gcode('RESPOND %sMSG="%s"' % ("TYPE=error " if err else "", kmsg(msg)))


def fetch(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- image tools
class Img:
    def __init__(self):
        import numpy as np
        from PIL import Image
        self.np, self.Image = np, Image

    def gray(self, jpeg, size=(320, 240)):
        return self.np.asarray(self.Image.open(io.BytesIO(jpeg)).convert("L").resize(size), dtype=self.np.float32)

    def roi(self, a, r):
        h, w = a.shape
        return a[int(r[1] * h):int(r[3] * h), int(r[0] * w):int(r[2] * w)]

    def shift(self, a, b):
        """Phase correlation: (dy, dx, peak). Peak near 1 = same scene, near 0 = different."""
        np = self.np
        a = (a - a.mean()) * np.hanning(a.shape[0])[:, None] * np.hanning(a.shape[1])[None, :]
        b = (b - b.mean()) * np.hanning(b.shape[0])[:, None] * np.hanning(b.shape[1])[None, :]
        F = np.fft.fft2(a) * np.conj(np.fft.fft2(b))
        r = np.fft.ifft2(F / (np.abs(F) + 1e-9)).real
        dy, dx = np.unravel_index(np.argmax(r), r.shape)
        if dy > a.shape[0] // 2: dy -= a.shape[0]
        if dx > a.shape[1] // 2: dx -= a.shape[1]
        return int(dy), int(dx), float(r.max())

    def norm(self, a):
        """Lighting normalisation: zero mean, unit contrast, back to 0..255 scale."""
        return (a - a.mean()) / (a.std() + 1e-6) * 48 + 128

    def grad(self, a):
        np = self.np
        gx = np.zeros_like(a); gy = np.zeros_like(a)
        gx[:, 1:-1] = a[:, 2:] - a[:, :-2]
        gy[1:-1, :] = a[2:, :] - a[:-2, :]
        return np.hypot(gx, gy)

    def gchanged(self, a, b, thr=40, mask=None):
        """Change measured on gradients of normalised frames: ignores global light changes."""
        np = self.np
        d = np.abs(self.grad(self.norm(a)) - self.grad(self.norm(b))) > thr
        if mask is not None:
            d &= mask
            tot = max(int(mask.sum()), 1)
        else:
            tot = d.size
        return float(d.sum()) / tot

    @staticmethod
    def homography(src, dst):
        """DLT homography from 4 point pairs (bed mm -> image px)."""
        import numpy as np
        A = []
        for (x, y), (u, v) in zip(src, dst):
            A += [[-x, -y, -1, 0, 0, 0, u * x, u * y, u], [0, 0, 0, -x, -y, -1, v * x, v * y, v]]
        _, _, vt = np.linalg.svd(np.array(A, dtype=float))
        H = vt[-1].reshape(3, 3)
        return H / H[2, 2]

    def poly_mask(self, shape, pts):
        """Boolean mask of a polygon given in pixel coordinates."""
        from PIL import Image, ImageDraw
        im = Image.new("1", (shape[1], shape[0]), 0)
        ImageDraw.Draw(im).polygon([tuple(p) for p in pts], fill=1)
        return self.np.asarray(im, dtype=bool)

    def changed(self, a, b, thr=35):
        """Fraction of pixels that differ clearly, and the bounding box of the change (fractions)."""
        np = self.np
        m = np.abs(a - b) > thr
        frac = float(m.mean())
        if not m.any():
            return frac, None
        ys, xs = np.nonzero(m)
        h, w = m.shape
        return frac, [round(float(xs.min()) / w, 2), round(float(ys.min()) / h, 2), round(float(xs.max()) / w, 2), round(float(ys.max()) / h, 2)]


class EdgeDetector:
    """Spaghetti baseline without ML: learns the normal fine-edge density of the
    first frames of a print and scores rises above it."""
    def __init__(self, cfg, img):
        self.img, self.np = img, img.np
        self.r = [float(v) for v in cfg.get("roi", "0.15,0.45,0.85,0.95").split(",")]
        self.learn = cfg.getint("baseline_frames", 15)
        self.reset()

    def reset(self):
        self.base = []

    def score(self, g, mask=None):
        """Thin-structure density: spaghetti shows up as many fine edges.
        With a mask (bed area outside the objects' footprint) only unexpected
        regions count; without one the bed ROI is used."""
        n = self.img.norm(g)
        e = self.img.grad(n) > 60
        if mask is not None and mask.any():
            dens = float((e & mask).sum()) / max(int(mask.sum()), 1)
        else:
            dens = float(self.img.roi(e.astype(self.np.float32), self.r).mean())
        if len(self.base) < self.learn:
            self.base.append(dens)
            return 0.0
        mean = sum(self.base) / len(self.base)
        return max(0.0, min(1.0, (dens - mean) / max(mean, 0.01) / 1.5))


class OnnxDetector:
    """YOLOv8-style ONNX export, output [1, 4+classes, N]; score = best failure-class confidence."""
    def __init__(self, cfg, img):
        import onnxruntime as ort
        self.img, self.np = img, img.np
        self.sess = ort.InferenceSession(os.path.expanduser(cfg.get("model")), providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0]
        self.size = self.inp.shape[2] if isinstance(self.inp.shape[2], int) else 640
        self.classes = [int(c) for c in cfg.get("failure_classes", "0").split(",")]
        self.jpeg = None

    def reset(self):
        pass

    def score(self, g, mask=None):
        im = self.img.Image.open(io.BytesIO(self.jpeg)).convert("RGB").resize((self.size, self.size))
        x = self.np.asarray(im, dtype=self.np.float32).transpose(2, 0, 1)[None] / 255.0
        out = self.sess.run(None, {self.inp.name: x})[0][0]
        return float(max(out[4 + c].max() for c in self.classes if 4 + c < out.shape[0]))


# ---------------------------------------------------------------- guard
class Guard:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mr = Moonraker(cfg.get("moonraker", "http://127.0.0.1:7125"))
        self.dir = os.path.expanduser(cfg.get("data_dir", "~/printer_data/config/fused"))
        self.snap = cfg.get("snapshot_url", "").strip()
        self.img = Img()
        kind = cfg.get("detector", "v4")
        global annotate, toolhead_mask
        from fused_vision import SpaghettiV4, Quality, annotate, toolhead_mask
        self.res_alert_msg, self.res_alert_t, self.tool_mask = "", 0, None
        self.v4 = SpaghettiV4(cfg)                        # "edges" in an old guard.conf also gets v4
        self.quality = Quality(cfg)
        self.det = OnnxDetector(cfg, self.img) if kind == "onnx" else EdgeDetector(cfg, self.img) if kind == "edges_v3" else None
        self.learnf = os.path.join(os.path.expanduser(cfg.get("data_dir", "~/printer_data/config/fused")), "guard_learn.json")
        try:
            self.learned = json.load(open(self.learnf))
        except Exception:
            self.learned = {}
        self.learned.setdefault("offset", {}); self.learned.setdefault("false", {}); self.learned.setdefault("true", {})
        f = lambda k, d: [float(v) for v in cfg.get(k, d).split(",")]
        self.r_bed, self.r_plate = f("roi", "0.15,0.45,0.85,0.95"), f("roi_plate", "0.05,0.82,0.95,0.99")
        self.ref = self._load_ref()
        self.res = {c: {"state": "idle"} for c in CAM_CHECKS + SENSOR_CHECKS}
        self.cnt, self.last_push, self.objs = {}, 0, []
        self.ema, self.H, self.bed_mask, self.corners_key = 0.0, None, None, None
        self.ext_pw = []          # extruder power baseline while extruding
        self.done_t = None
        self.ext_drop, self.burst, self.nocam, self.frozen, self.prev_g = 0.0, False, 0, 0, None
        self.fpos, self.fpos_t = None, time.time()
        self.reset_print()

    def reset_print(self):
        self.pre = None          # frame taken before the first layer
        self.hist = {}           # layer -> frame (for detach / shift checks)
        self.fl_done = False
        self.cnt = {}
        self.v4.reset(); self.quality.reset()
        if self.det:
            self.det.reset()

    def _load_ref(self):
        p = os.path.join(self.dir, "guard_ref.jpg")
        try:
            return self.img.gray(open(p, "rb").read())
        except Exception:
            return None

    def _save(self, name, jpeg):
        try:
            with open(os.path.join(self.dir, name), "wb") as f:
                f.write(jpeg)
        except Exception as e:
            log.warning("could not save %s: %s", name, e)

    def geometry(self, g, gm, st):
        """Bed corners (image fractions, set on the dashboard) -> homography and masks."""
        corners = gm.get("bed_corners") or []
        if len(corners) != 4:
            self.H = None
            return None, None
        h, w = g.shape
        key = (str(corners), w, h)
        if key != self.corners_key:
            ax = st.get("toolhead", {}).get("axis_maximum") or [300, 300]
            bed = [(0, 0), (ax[0], 0), (ax[0], ax[1]), (0, ax[1])]       # FL, FR, BR, BL in mm
            px = [(c[0] * w, c[1] * h) for c in corners]
            self.H = self.img.homography(bed, px)
            self.bed_mask = self.img.poly_mask(g.shape, px)
            self.corners_key = key
        foot = None
        objs = (st.get("exclude_object") or {}).get("objects") or []
        if objs and self.H is not None:
            np = self.img.np
            foot = np.zeros(g.shape, dtype=bool)
            m = self.cfg.getfloat("footprint_margin_mm", 6)
            for o in objs:
                poly = o.get("polygon") or []
                if len(poly) < 3:
                    continue
                cx = sum(p[0] for p in poly) / len(poly); cy = sum(p[1] for p in poly) / len(poly)
                pts = []
                for x, y in poly:
                    dx, dy = x - cx, y - cy; l = (dx * dx + dy * dy) ** .5 or 1
                    v = self.H @ np.array([x + dx / l * m, y + dy / l * m, 1.0])
                    pts.append((v[0] / v[2], v[1] / v[2]))
                foot |= self.img.poly_mask(g.shape, pts)
            self.foot0 = foot.copy()                    # layer-1 footprint (before the rise below)
            # extend the footprint upwards in the image: tall parts cover more pixels
            rise = int(self.cfg.getfloat("footprint_rise_px", 40))
            for k in range(1, rise, 4):
                foot[:-k] |= foot[k:]
        return self.bed_mask, foot

    def frame(self):
        if not self.snap:
            cams = [c for c in self.mr.webcams() if c.get("snapshot_url")]
            if not cams:
                return None, None
            u = cams[0]["snapshot_url"]
            self.snap = u if u.startswith("http") else "http://127.0.0.1" + u
        try:
            import fused_camfeed                     # shares the one live stream with the phone app: no extra camera load
            j = fused_camfeed.get(self.snap, max_age=2.0)
        except ImportError:
            j = fetch(self.snap)
        return j, self.img.gray(j)

    def set(self, check, state, **kw):
        self.res[check] = dict(state=state, **kw)

    def bump(self, key, cond, need):
        self.cnt[key] = self.cnt.get(key, 0) + 1 if cond else 0
        return self.cnt[key] >= need

    def trigger(self, check, msg, st, ccfg, score=1.0):
        if self.res.get(check, {}).get("state") == "alert":
            return
        self.set(check, "alert", msg=msg, t=int(time.time()))
        act = ccfg.get(check, {}).get("action", "pause")
        log.warning("%s: %s", check, msg)
        self.mr.gcode("_FUSED_GUARD_TRIGGER CHECK=%s SCORE=%.3f ACTION=%s MSG=\"%s\"" % (check, score, act, kmsg(msg)))

    # ---- camera checks
    def plate_type(self, g, want, ccfg):
        """Compare against every saved plate reference guard_ref_<name>.jpg."""
        import glob
        refs = {}
        for p in glob.glob(os.path.join(self.dir, "guard_ref_*.jpg")):
            try:
                refs[os.path.basename(p)[10:-4]] = self.img.gray(open(p, "rb").read())
            except Exception:
                pass
        if not want or len(refs) < 2 or not ccfg.get("plate_type", {}).get("on", True):
            return
        sc = {n: self.img.shift(self.img.roi(r, self.r_plate), self.img.roi(g, self.r_plate))[2] for n, r in refs.items()}
        best = max(sc, key=sc.get)
        norm = lambda s: s.lower().replace(" ", "_").replace("-", "_")
        if norm(best) not in norm(want) and norm(want) not in norm(best):
            self.trigger("plate_type", "Plate looks like '%s' but the file is sliced for '%s'" % (best, want), {}, ccfg)
        else:
            self.set("plate_type", "ok", plate=best)

    def preflight(self, g, jpeg, ccfg, want_plate=""):
        self.pre = g
        self.plate_type(g, want_plate, ccfg)
        if self.ref is None:
            self.set("plate", "info", msg="No empty-plate reference yet")
            self.set("foreign", "info", msg="No empty-plate reference yet")
            return True
        ok = True
        dy, dx, peak = self.img.shift(self.img.roi(self.ref, self.r_plate), self.img.roi(g, self.r_plate))
        lim = self.cfg.getfloat("plate_shift_px", 6)
        if ccfg.get("plate", {}).get("on", True):
            if peak < self.cfg.getfloat("plate_peak_min", 0.06):
                self.trigger("plate", "Build plate missing or not seated", {}, ccfg); ok = False
            elif max(abs(dx), abs(dy)) > lim:
                self.trigger("plate", "Build plate moved by %d,%d px" % (dx, dy), {}, ccfg); ok = False
            else:
                self.set("plate", "ok", shift=[dx, dy], peak=round(peak, 2))
        if ccfg.get("foreign", {}).get("on", True):
            ref = self.img.np.roll(self.ref, (dy, dx), axis=(0, 1))
            if self.bed_mask is not None:
                frac = self.img.gchanged(ref, g, thr=self.cfg.getfloat("foreign_gthr", 45), mask=self.bed_mask)
                box = None
            else:
                frac, box = self.img.changed(self.img.roi(ref, self.r_bed), self.img.roi(g, self.r_bed), thr=self.cfg.getfloat("foreign_thr", 18))
            if frac > (self.cfg.getfloat("foreign_gfrac", 0.004) if self.bed_mask is not None else self.cfg.getfloat("foreign_frac", 0.012)):
                self.trigger("foreign", "Something is on the plate (%.1f%% of the bed area)" % (frac * 100), {}, ccfg, frac); ok = False
                self.res["foreign"]["box"] = box
            else:
                self.set("foreign", "ok", frac=round(frac, 4))
        if not ok:
            self._save("guard_alert.jpg", jpeg)
        return ok

    def feedback(self, req):
        """feedback:false:<check> after a false alarm, feedback:true:<check> after a real failure."""
        _, kind, check = (req.split(":") + ["", ""])[:3]
        off = self.learned["offset"].get(check, 0.0)
        if kind == "false":
            off = min(0.25, off + 0.05)
            self.learned["false"][check] = self.learned["false"].get(check, 0) + 1
            self.v4.reset()                              # the scene changed: learn it again
            self.mr.say("Fused Guard: thanks, %s is now a little less sensitive (+%d%%)" % (check, off * 100))
        elif kind == "true":
            off = max(0.0, off - 0.03)
            self.learned["true"][check] = self.learned["true"].get(check, 0) + 1
        elif kind == "reset":
            off = 0.0
        self.learned["offset"][check] = round(off, 3)
        try:
            json.dump(self.learned, open(self.learnf, "w"))
        except Exception as e:
            log.warning("could not save %s: %s", self.learnf, e)
        self.mr.set_var("learned", self.learned)

    # ---- AI first-layer check (runs once, when layer 2 starts)
    def first_layer(self, g, jpeg, ccfg, masks):
        """Compare the plate before the print with the plate after layer 1.
        With bed corners set (homography) the slicer's object outlines say where plastic must be:
          coverage  share of the outlines that changed      low  -> gaps, under-extrusion, not sticking
          stray     changed area outside the outlines        high -> blobs, strings, part dragged / lifted
          fill      how solid the changed area is inside its bounding box (holes = gaps between lines)
        Without bed corners only 'nothing printed' and the fill can be judged."""
        np = self.img.np
        pre = self.pre
        dy, dx, _ = self.img.shift(self.img.roi(pre, self.r_bed), self.img.roi(g, self.r_bed))
        pre = np.roll(pre, (dy, dx), axis=(0, 1))
        diff = np.abs(g - pre) > self.cfg.getfloat("first_layer_thr", 28)
        bed = masks[0] if masks and masks[0] is not None else None
        foot = getattr(self, "foot0", None) if masks and masks[1] is not None else None
        if bed is None:
            r = self.r_bed; h, w = g.shape; bed = np.zeros(g.shape, dtype=bool)
            bed[int(r[1] * h):int(r[3] * h), int(r[0] * w):int(r[2] * w)] = True
        ch = diff & bed
        frac = float(ch.sum()) / max(int(bed.sum()), 1)
        box = None
        if ch.any():
            ys, xs = np.nonzero(ch); H, W = ch.shape
            y1, y2, x1, x2 = ys.min(), ys.max(), xs.min(), xs.max()
            box = [round(x1 / W, 3), round(y1 / H, 3), round(x2 / W, 3), round(y2 / H, 3)]
            fill = float(ch[y1:y2 + 1, x1:x2 + 1].mean())
        else:
            fill = 0.0
        cov = stray = None
        if foot is not None and foot.any():
            fa = max(int(foot.sum()), 1)
            cov = float((ch & foot).sum()) / fa
            stray = float((ch & ~foot).sum()) / fa
        # quality 0..100: coverage most, then little stray material, then solid fill
        q = (min(1.0, cov / 0.8) * 60 if cov is not None else min(1.0, fill / 0.5) * 60) \
            + (max(0.0, 1 - stray / 0.6) * 25 if stray is not None else 25 * (frac > 0)) + min(1.0, fill / 0.5) * 15
        q = int(round(max(0, min(100, q))))
        if frac < self.cfg.getfloat("first_layer_min", 0.004):
            bad = "Nothing visible on the plate after the first layer (not sticking or nozzle blocked)"
        elif cov is not None and cov < self.cfg.getfloat("first_layer_cov", 0.35):
            bad = "First layer incomplete: only %d%% of the part area printed (gaps, under-extrusion or poor adhesion)" % (cov * 100)
        elif stray is not None and stray > self.cfg.getfloat("first_layer_stray", 0.8):
            bad = "Plastic outside the part after layer 1 (blobs, strings, or the part lifted / dragged)"
        else:
            bad = ""
        verdict = bad or "First layer looks good (quality %d/100)" % q
        try:
            self._save("guard_first_layer.jpg", annotate(jpeg, box, ("Layer 1: %d/100" % q) if not bad else "Layer 1 problem", ok=not bad))
        except Exception:
            self._save("guard_first_layer.jpg", jpeg)
        extra = dict(frac=round(frac, 4), fill=round(fill, 3), quality=q, verdict=verdict, t=int(time.time()))
        if cov is not None:
            extra.update(coverage=round(cov, 3), stray=round(stray, 3))
        if bad:
            self._save("guard_alert.jpg", annotate(jpeg, box, "First layer problem"))
            self.trigger("first_layer", bad, {}, ccfg, 1 - q / 100.0)
            self.res["first_layer"].update(extra)
        else:
            self.set("first_layer", "ok", **extra)
        log.info("first layer: %s %s", verdict, extra)

    def camera_check(self, g, st, masks):
        q = self.quality.check(g)
        self.res["camera"] = {"state": "ok" if q["ok"] else "warn", "msg": ("Camera: " + "; ".join(q["issues"])) if q["issues"] else "",
                              **{k: q[k] for k in ("brightness", "contrast", "sharpness", "sharp_normal")}}
        if self.ref is not None and self.ref.shape == g.shape and getattr(self, "_camchk", 0) < time.time() - 60:
            self._camchk = time.time()
            dy, dx, pk = self.img.shift(self.ref, g)
            if pk > 0.08 and max(abs(dx), abs(dy)) > self.cfg.getfloat("camera_moved_px", 14):
                self.res["camera"].update(state="warn", msg="Camera seems to have moved (%d,%d px): set the bed corners again" % (dx, dy))
        mr = st.get("motion_report") or {}
        if self.prev_g is not None and self.prev_g.shape == g.shape:
            diff = float(self.img.np.abs(g.astype(self.img.np.int16) - self.prev_g.astype(self.img.np.int16)).mean())
            moving = (mr.get("live_velocity") or 0) > 5
            self.frozen = self.frozen + 1 if (diff < 0.05 and moving) else 0
            if self.frozen >= self.cfg.getint("frozen_frames", 15):
                self.res["camera"].update(state="warn", msg="Camera picture is frozen while the printer moves: restart the camera stream")
                if self.frozen == self.cfg.getint("frozen_frames", 15):
                    self.mr.say("Fused Guard: camera picture frozen - the AI checks cannot see the print")
                self.prev_g = g
                return False
        self.prev_g = g
        pos = (mr.get("live_position") or [None, None])[:2]
        sz = [float(v) for v in self.cfg.get("toolhead_mask_px", "70,110").split(",")]
        self.tool_mask = toolhead_mask(g.shape, self.H, pos if pos[0] is not None else None, sz)
        return q["usable"]

    def during(self, g, jpeg, layer, ccfg, thr, frames, masks=(None, None)):
        on = lambda c: ccfg.get(c, {}).get("on", c not in ("layer_shift", "chute"))
        bed, foot = masks
        if not self.camera_check(g, getattr(self, "_st", {}), masks):
            return                                      # can't trust this frame: don't score it
        if on("chute") and self.cfg.get("roi_chute", ""):
            rc = [float(v) for v in self.cfg.get("roi_chute").split(",")]
            if self.ref is not None:
                frac = self.img.gchanged(self.img.roi(self.ref, rc), self.img.roi(g, rc), thr=45)
                if self.bump("chute", frac > self.cfg.getfloat("chute_frac", 0.25), frames):
                    self.trigger("chute", "Purge chute is filling up (%.0f%% changed)" % (frac * 100), {}, ccfg)
                elif self.res["chute"].get("state") != "alert":
                    self.set("chute", "ok", frac=round(frac, 3))
        if on("spaghetti"):
            mask = bed & ~foot if (bed is not None and foot is not None) else bed
            raw = self.v4.score(g, mask, getattr(self, "tool_mask", None))
            info = dict(self.v4.last)
            if self.det is not None:                    # ONNX model or the old detector: combined with v4 (noisy-OR)
                if isinstance(self.det, OnnxDetector):
                    self.det.jpeg = jpeg
                other = self.det.score(g, mask)
                raw = 1 - (1 - raw) * (1 - other)
                info["model"] = round(other, 3)
            a = self.cfg.getfloat("ema_alpha", 0.6)
            self.ema = a * raw + (1 - a) * self.ema
            s = round(self.ema, 3)
            thr_eff = min(0.97, thr + self.learned["offset"].get("spaghetti", 0.0))
            st_ = self.res.get("spaghetti", {}).get("state")
            self.res["spaghetti"] = dict(score=s, thr=round(thr_eff, 2), state="alert" if st_ == "alert" else "learning" if info.get("learning") else "ok",
                                         **{k: v for k, v in info.items() if k in ("box", "grid", "cells", "strength", "size", "tangle", "growth", "learned", "of", "model")})
            if st_ == "alert":
                self.res["spaghetti"].update(msg=self.res_alert_msg, t=self.res_alert_t)
            # evidence fusion: a rising picture score plus a heater-load drop (no plastic flowing) confirms sooner
            fused = s >= 0.75 * thr_eff and self.ext_drop > self.cfg.getfloat("fusion_drop", 0.25)
            self.res["spaghetti"]["support"] = round(self.ext_drop, 2)
            self.burst = s >= 0.5 * thr_eff                 # look again sooner while the score is rising
            if self.bump("spag", s >= thr_eff, frames) or self.bump("spag_hi", s >= 0.97, 2) or self.bump("spag_fused", fused, max(2, frames - 1)):
                box = info.get("box")
                self._save("guard_alert.jpg", annotate(jpeg, box, "Spaghetti %d%%" % (s * 100)))
                kind = "Spaghetti" if (info.get("tangle") or 0) >= 0.9 else "Blob or spaghetti"
                if fused and s < thr_eff:
                    kind += " (picture and heater load agree)"
                self.res_alert_msg = "%s detected (%d%% sure)" % (kind, s * 100); self.res_alert_t = int(time.time())
                self.trigger("spaghetti", self.res_alert_msg, {}, ccfg, s)
                self.res["spaghetti"].update(box=box)
        if on("plate") and self.ref is not None:
            dy, dx, peak = self.img.shift(self.img.roi(self.ref, self.r_plate), self.img.roi(g, self.r_plate))
            bad = max(abs(dx), abs(dy)) > self.cfg.getfloat("plate_shift_px", 6) and peak > 0.04
            if self.res["plate"].get("state") != "alert":
                self.set("plate", "ok", shift=[dx, dy], peak=round(peak, 2))
            if self.bump("plate", bad, frames + 1):
                self._save("guard_alert.jpg", jpeg)
                self.trigger("plate", "Build plate moved during the print (%d,%d px)" % (dx, dy), {}, ccfg)
        if on("first_layer") and not self.fl_done and layer >= 2 and self.pre is not None:
            self.fl_done = True
            self.first_layer(g, jpeg, ccfg, masks)
        step = self.cfg.getint("detach_layers", 10)
        if layer > 0 and layer % step == 0 and layer not in self.hist:
            self.hist[layer] = g
            prev = self.hist.get(layer - step)
            if prev is not None:
                if on("detach") and layer > step:
                    frac, _ = self.img.changed(self.img.roi(prev, self.r_bed), self.img.roi(g, self.r_bed), thr=25)
                    if self.bump("detach", frac < self.cfg.getfloat("detach_min", 0.002), 2):
                        self._save("guard_alert.jpg", jpeg)
                        self.trigger("detach", "Print area stopped changing: part detached or nothing extruding", {}, ccfg)
                    elif self.res["detach"].get("state") != "alert":
                        self.set("detach", "ok", frac=round(frac, 4))
                if on("layer_shift"):
                    pdy, pdx, _ = self.img.shift(self.img.roi(prev, self.r_plate), self.img.roi(g, self.r_plate))
                    ody, odx, pk = self.img.shift(self.img.roi(prev, self.r_bed), self.img.roi(g, self.r_bed))
                    jump = max(abs(odx - pdx), abs(ody - pdy))
                    if jump > self.cfg.getfloat("layer_shift_px", 5) and pk > 0.08:
                        self._save("guard_alert.jpg", jpeg)
                        self.trigger("layer_shift", "Print looks shifted by %d px between layers %d and %d" % (jump, layer - step, layer), {}, ccfg)
                    elif self.res["layer_shift"].get("state") != "alert":
                        self.set("layer_shift", "ok", jump=jump)
            for k in [k for k in self.hist if k < layer - 2 * step]:
                del self.hist[k]

    # ---- sensor checks
    def sensors(self, st, printing, ccfg):
        on = lambda c: ccfg.get(c, {}).get("on", True)
        if on("fans"):
            bad = [o for o in self.objs if o.split(" ")[0] in ("fan", "fan_generic", "heater_fan", "controller_fan", "temperature_fan")
                   and st.get(o, {}).get("rpm") is not None and (st[o].get("speed") or 0) > 0.3 and (st[o].get("rpm") or 0) < 100]
            if self.bump("fans", bool(bad), 3):
                self.trigger("fans", "Fan not spinning: " + ", ".join(o.split(" ")[-1] for o in bad), st, ccfg)
            elif not bad and self.res["fans"].get("state") != "alert":
                self.set("fans", "ok")
        if on("heaters"):
            msg = None
            for o in self.objs:
                if o == "heater_bed" or o.startswith("extruder") and o[8:].isdigit() or o == "extruder":
                    h = st.get(o, {})
                    t, g, p = h.get("temperature") or 0, h.get("target") or 0, h.get("power") or 0
                    k = "heat_" + o
                    prev = self.cnt.get(k + "_t", t)
                    self.cnt[k + "_t"] = t
                    if g > 0 and p > 0.98 and t < g - 15 and t - prev < 0.05:
                        if self.bump(k, True, 10):
                            msg = "%s at full power but not heating up" % o
                    elif g > 0 and t > g + 15 and p < 0.05:
                        if self.bump(k, True, 5):
                            msg = "%s keeps heating past its target: check the heater MOSFET" % o
                    else:
                        self.cnt[k] = 0
            if msg:
                self.trigger("heaters", msg, st, ccfg)
            elif self.res["heaters"].get("state") != "alert":
                self.set("heaters", "ok")
        if on("drivers"):
            hot = [o.split(" ")[-1] for o in self.objs if o.startswith("tmc") and (st.get(o, {}).get("drv_status") or {}).get("ot")]
            warm = [o.split(" ")[-1] for o in self.objs if o.startswith("tmc") and (st.get(o, {}).get("drv_status") or {}).get("otpw")]
            if hot:
                self.trigger("drivers", "Stepper driver over temperature: " + ", ".join(hot), st, ccfg)
            elif self.res["drivers"].get("state") != "alert":
                self.set("drivers", "warn" if warm else "ok", msg=("Driver getting hot: " + ", ".join(warm)) if warm else "")
        if on("temps"):
            lim = {"host": self.cfg.getfloat("host_max", 80), "mcu": self.cfg.getfloat("mcu_max", 75), "chamber": self.cfg.getfloat("chamber_max", 65)}
            over = []
            for o in self.objs:
                if o.startswith("temperature_sensor "):
                    n = o.split(" ", 1)[1]
                    for k, v in lim.items():
                        if k in n and (st.get(o, {}).get("temperature") or 0) > v:
                            over.append("%s %.0f°" % (n, st[o]["temperature"]))
            if over:
                self.trigger("temps", "Too hot: " + ", ".join(over), st, ccfg)
            elif self.res["temps"].get("state") != "alert":
                self.set("temps", "ok")
        if on("filament"):
            out = [o.split(" ")[-1] for o in self.objs if o.startswith("filament_") and st.get(o, {}).get("enabled") and st.get(o, {}).get("filament_detected") is False]
            if printing and out:
                self.trigger("filament", "No filament at " + ", ".join(out), st, ccfg)
            elif self.res["filament"].get("state") != "alert":
                self.set("filament", "ok" if not out else "warn", msg=("Sensor empty: " + ", ".join(out)) if out else "")

    def extrusion(self, st, ccfg, printing):
        """Air printing / clog from the heater: melting filament costs power. While
        the extruder moves, a sustained drop of heater power below the learned
        baseline means no plastic is flowing (idea from the Klipper community)."""
        if not ccfg.get("extrusion", {}).get("on", True) or not printing:
            self.ext_pw, self.ext_drop = [], 0.0
            return
        mr = st.get("motion_report") or {}
        ev = mr.get("live_extruder_velocity") or 0
        en = (st.get("toolhead") or {}).get("extruder") or "extruder"
        pw = (st.get(en) or {}).get("power")
        if pw is None or ev < self.cfg.getfloat("extrude_min_speed", 0.8):
            return
        self.ext_pw.append(pw)
        learn = self.cfg.getint("extrude_learn", 40)
        if len(self.ext_pw) <= learn:
            self.set("extrusion", "info", msg="Learning heater load (%d/%d)" % (len(self.ext_pw), learn))
            return
        base = sorted(self.ext_pw[:learn])[learn // 2]
        recent = self.ext_pw[-self.cfg.getint("extrude_window", 10):]
        avg = sum(recent) / len(recent)
        drop = (base - avg) / max(base, 0.01)
        self.ext_drop = max(0.0, drop)
        if self.bump("extr", drop > self.cfg.getfloat("extrude_drop", 0.35), 3):
            self.trigger("extrusion", "Heater load dropped %d%% while extruding: possible clog or air printing" % (drop * 100), st, ccfg)
        elif self.res["extrusion"].get("state") != "alert":
            self.set("extrusion", "ok", load=round(avg, 2), base=round(base, 2))
        if len(self.ext_pw) > 2000:
            del self.ext_pw[learn:learn + 500]

    def stall(self, st, ccfg, printing):
        """Print stalled: the file position does not move for stall_minutes while printing and
        no heater is still warming up (M109 / M190 waits are normal)."""
        if not ccfg.get("stall", {}).get("on", True) or not printing:
            self.fpos, self.fpos_t = None, time.time()
            if self.res["stall"].get("state") != "alert":
                self.set("stall", "idle")
            return
        pos = (st.get("virtual_sdcard") or {}).get("file_position")
        now = time.time()
        heating = any((st.get(o) or {}).get("target") and abs(((st.get(o) or {}).get("temperature") or 0) - st[o]["target"]) > 3
                      for o in self.objs if o == "heater_bed" or o.startswith("extruder"))
        if pos is None or pos != self.fpos or heating:
            self.fpos, self.fpos_t = pos, now
            if self.res["stall"].get("state") != "alert":
                self.set("stall", "ok")
            return
        lim = self.cfg.getfloat("stall_minutes", 10) * 60
        if now - self.fpos_t > lim:
            self.trigger("stall", "Print has not moved on for %d min: firmware, host or a macro is stuck" % max(1, (now - self.fpos_t) // 60), st, ccfg)
            self.fpos_t = now                               # don't repeat every loop

    def door(self, st, ccfg, printing):
        if not ccfg.get("door", {}).get("on", True):
            return
        doors = [o for o in self.objs if o.startswith("gcode_button") and "door" in o]
        opened = [o.split(" ")[-1] for o in doors if (st.get(o) or {}).get("state") == "RELEASED"]
        if printing and opened and self.bump("door", True, 2):
            self.trigger("door", "Door opened during the print", st, ccfg)
        elif not opened and self.res["door"].get("state") != "alert":
            self.cnt["door"] = 0
            self.set("door", "ok" if doors else "idle", msg="" if doors else "No door switch configured")

    def auto_off(self, st, g):
        """Power off (Moonraker power device) or shut down after a finished print once cool."""
        mode = g.get("auto_off") or ""
        if not mode:
            return
        ps = (st.get("print_stats") or {}).get("state")
        hot = max([(st.get(o) or {}).get("temperature") or 0 for o in self.objs if o.startswith("extruder")] + [0])
        if ps == "complete":
            self.done_t = self.done_t or time.time()
            if hot < self.cfg.getfloat("auto_off_temp", 50) and time.time() - self.done_t > float(g.get("auto_off_delay", 300)):
                log.info("auto power-off: %s", mode)
                self.mr.gcode('RESPOND MSG="Fused: print finished and cooled, powering off"')
                self.done_t = None
                if mode == "shutdown":
                    self.mr._req("/machine/shutdown", b"{}")
                else:
                    self.mr._req("/machine/device_power/off?" + urllib.parse.quote(mode), b"{}")
        else:
            self.done_t = None

    def push(self, force=False):
        s = json.dumps(self.res, sort_keys=True)
        if force or s != getattr(self, "_last", None) or time.time() - self.last_push > 15:
            self._last, self.last_push = s, time.time()
            self.mr.set_var("checks", self.res)

    def _fix_update_conf(self):
        """Older installs listed fused-guard in managed_services; newer Moonraker rejects that and disables Fused OS
        updates. Rewrite it to "klipper" (fused-guard restarts itself after an update) and restart Moonraker."""
        f = os.path.join(self.dir, "fused-update.conf")
        try:
            if os.path.islink(f) or not os.path.isfile(f):
                return False                  # a link to the repository's file: fixed by the update itself
            txt = open(f).read()
            new = re.sub(r"(?m)^managed_services:.*fused-guard.*$", "managed_services: klipper", txt)
            if new == txt:
                return False
            open(f, "w").write(new)
            log.info("fixed managed_services in %s (Moonraker rejected fused-guard)", f)
            try:
                self.mr._req("/server/restart", b"{}")
            except Exception:
                pass
            return True
        except Exception as e:
            log.debug("update conf: %s", e)
            return False

    def _exit_on_update(self):
        """An OTA update changed Fused OS: exit so the service manager starts the new version. Moonraker restarts
        systemd services itself, but BusyBox/OpenWrt printers (Creality K1/K2) have no systemd."""
        vf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION")
        read = lambda: open(vf).read().strip() if os.path.exists(vf) else ""
        start = read()
        while True:
            time.sleep(60)
            try:
                now = read()
                if now and start and now != start:
                    log.info("Fused OS updated %s -> %s: restarting fused-guard", start, now)
                    time.sleep(5)
                    os._exit(0)
            except Exception as e:
                log.debug("update watch: %s", e)

    def _restart_when_idle(self, files):
        """New macro files were linked after an update: restart Klipper when nothing is printing so they load."""
        time.sleep(20)
        for _ in range(24 * 60):                       # give up after a day
            try:
                st = self.mr.query("print_stats", "webhooks")
                ps = (st.get("print_stats") or {}).get("state", "")
                if (st.get("webhooks") or {}).get("state") == "ready" and ps not in ("printing", "paused"):
                    self.mr.say("Fused OS: loading new macro files (%s), restarting Klipper" % ", ".join(files))
                    time.sleep(2)
                    self.mr.gcode("RESTART")
                    return
            except Exception as e:
                log.debug("restart_when_idle: %s", e)
            time.sleep(60)

    def run(self):
        interval = self.cfg.getfloat("interval", 3.0)
        self.start_services()
        self.vision_loop(interval)

    def start_services(self):
        """Everything except the camera AI: these also run on boards where numpy/Pillow can't be installed."""
        threading.Thread(target=self._exit_on_update, daemon=True, name="fused-update-watch").start()
        self._fix_update_conf()
        try:                                   # installs without git (Creality K2 from a zip): update from GitHub
            from fused_selfupdate import SelfUpdate
            SelfUpdate(self.cfg, self.mr, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))).start()
        except Exception as e:
            log.warning("self-update not started: %s", e)
        try:                                   # daily config backups + restore (klipper/fused_backup.cfg)
            from fused_backup import Backup
            Backup(self.cfg, self.mr, self.dir).start()
        except Exception as e:
            log.warning("backups not started: %s", e)
        try:
            from fused_analysis import Analyzer
            Analyzer(os.path.join(self.dir, "analysis")).start()
        except Exception as e:
            log.warning("analysis thread not started: %s", e)
        try:
            from fused_health import Health
            health = Health(self.cfg, self.mr, self.dir); health.start()
            from fused_watch import Watch
            Watch(self.cfg, self.mr, self.dir, health).start()
        except Exception as e:
            log.warning("health thread not started: %s", e)
        try:
            from fused_tools import Tools
            Tools(self.cfg, self.mr, self.dir).start()
        except Exception as e:
            log.warning("tools thread not started: %s", e)
        try:
            from fused_range import Range
            Range(self.cfg, self.mr, self.dir).start()
        except Exception as e:
            log.warning("range thread not started: %s", e)
        try:
            from fused_maint import Maint
            Maint(self.cfg, self.mr, self.dir).start()
        except Exception as e:
            log.warning("maint thread not started: %s", e)
        try:
            from fused_revive import Revive
            Revive(self.cfg, self.mr, self.dir).start()
        except Exception as e:
            log.warning("revive thread not started: %s", e)
        linked = []
        try:                                   # new macro files after an OTA update: link them into config/fused
            kdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "klipper")
            for f in os.listdir(kdir):
                dst = os.path.join(self.dir, f)
                if f.endswith(".cfg") and not os.path.lexists(dst):
                    os.symlink(os.path.join(kdir, f), dst); linked.append(f)
                    log.info("linked new macro file %s", f)
        except Exception as e:
            log.warning("could not link macro files: %s", e)
        units = None
        try:                                   # Creality/Flashforge/Sovol installs: this printer's own fused.cfg
            from fused_units import Units
            units = Units(self.mr, self.dir, kdir)
            units = units if units.device_install() else None
        except Exception as e:
            log.warning("units: %s", e)
        if units is not None and units.todo():  # new parts after an update: add each one Klipper accepts
            threading.Thread(target=units.sync, daemon=True, name="fused-units").start()
        elif linked:                           # load them: restart Klipper once it is idle (never during a print)
            threading.Thread(target=self._restart_when_idle, args=(linked,), daemon=True).start()
        try:
            if str(self.cfg.get("link", "true")).strip().lower() in ("0", "false", "no", "off"):
                raise RuntimeError("link = false in guard.conf (the printer itself runs Fused Cloud)")
            from fused_link import Link
            Link(self.cfg, self.mr, self.dir).start()
        except Exception as e:
            log.warning("link thread not started: %s", e)

    def vision_loop(self, interval):
        was_printing, last_state = False, None
        while True:
            try:
                if not self.objs:
                    self.objs = self.mr.objects()
                q = ["print_stats", "gcode_macro _FUSED_GUARD"] + [o for o in self.objs if o.split(" ")[0] in (
                    "fan", "fan_generic", "heater_fan", "controller_fan", "temperature_fan", "heater_bed", "temperature_sensor",
                    "filament_switch_sensor", "filament_motion_sensor", "gcode_button") or o.startswith("extruder") or o.startswith("tmc")
                    or o in ("toolhead", "motion_report", "exclude_object", "virtual_sdcard")]
                st = self.mr.query(*q)
                g = st.get("gcode_macro _FUSED_GUARD")
                if g is None:
                    log.warning("_FUSED_GUARD macro missing - include fused/fused.cfg"); time.sleep(15); self.objs = []; continue
                ccfg = g.get("checks_cfg") or {}
                ps = st["print_stats"]
                printing = ps.get("state") == "printing"
                layer = (ps.get("info") or {}).get("current_layer") or 0
                req = g.get("request") or ""
                if req.startswith("feedback:"):
                    self.mr.set_var("request", ""); self.feedback(req); req = ""
                if req:
                    self.mr.set_var("request", "")
                    jpeg, fr = self.frame()
                    if fr is None:
                        self.mr.gcode('RESPOND TYPE=error MSG="Fused Guard: no camera snapshot available"')
                    elif req == "reference":
                        self._save("guard_ref.jpg", jpeg); self.ref = fr
                        self.mr.gcode('RESPOND MSG="Fused Guard: empty-plate reference saved"')
                    elif req.startswith("reference_"):
                        self._save("guard_ref_%s.jpg" % req[10:].replace("/", "_"), jpeg)
                        if not os.path.exists(os.path.join(self.dir, "guard_ref.jpg")):
                            self._save("guard_ref.jpg", jpeg); self.ref = fr
                        self.mr.say("Fused Guard: reference for plate %s saved" % req[10:])
                    elif req.startswith("preflight"):
                        self.geometry(fr, g, st)
                        ok = self.preflight(fr, jpeg, ccfg, req[10:] if req.startswith("preflight:") else "")
                        self._save("guard_last.jpg", jpeg)
                        self.mr.gcode('RESPOND MSG="Fused Guard: plate check %s"' % ("passed" if ok else "FAILED"))
                    elif req == "snapshot":
                        self._save("guard_last.jpg", jpeg)
                    elif req.startswith("feedback:"):
                        self.feedback(req)
                    self.push(True)
                if printing and not was_printing:
                    self.reset_print(); self.ema = 0.0; self.ext_pw = []
                    for c in CAM_CHECKS + SENSOR_CHECKS:
                        if self.res[c].get("state") == "alert":
                            self.set(c, "idle")
                was_printing = printing
                if g.get("state") == "watching":
                    for c in self.res:            # dashboard dismissed the alert
                        if self.res[c].get("state") == "alert":
                            self.set(c, "ok")
                self.sensors(st, printing, ccfg)
                self.extrusion(st, ccfg, printing)
                self.door(st, ccfg, printing)
                self.stall(st, ccfg, printing)
                self.auto_off(st, g)
                if g.get("enabled") and printing and g.get("state") != "alert":
                    if last_state != "watching":
                        self.mr.set_var("state", "watching"); last_state = "watching"
                    try:
                        jpeg, fr = self.frame()
                    except Exception:
                        jpeg, fr = None, None
                    if fr is None:
                        self.nocam += 1
                        if self.nocam == self.cfg.getint("nocam_frames", 5):
                            self.set("camera", "warn", msg="No camera picture: AI checks are paused until it comes back")
                            self.mr.say("Fused Guard: no camera picture for %d s - AI checks paused, sensor checks still run" % (self.nocam * interval))
                    elif self.nocam:
                        if self.nocam >= self.cfg.getint("nocam_frames", 5):
                            self.mr.say("Fused Guard: camera is back, AI checks running again")
                        self.nocam = 0
                    if fr is not None:
                        masks = self.geometry(fr, g, st); self._st = st
                        if self.pre is None and layer <= 1:
                            self.preflight(fr, jpeg, ccfg)
                        self.during(fr, jpeg, layer, ccfg, float(g.get("threshold", 0.6)), int(g.get("frames", 3)), masks)
                        self.mr.set_var("score", self.res["spaghetti"].get("score", 0.0))
                        if int(time.time()) % 10 < interval:   # a fresh frame for the dashboard's live overlay
                            self._save("guard_last.jpg", jpeg)
                elif not printing and g.get("state") not in ("alert", "idle"):
                    self.mr.set_var("state", "idle"); last_state = "idle"
                self.push()
            except Exception as e:
                log.error("%s", e)
                time.sleep(5)
            time.sleep(min(1.0, interval) if self.burst and was_printing else interval)


def main():
    p = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/printer_data/config/fused/guard.conf")
    cp = configparser.ConfigParser()
    cp.read(p)
    cfg = cp["guard"] if cp.has_section("guard") else cp["DEFAULT"]
    logging.basicConfig(level=cfg.get("log_level", "INFO"), format="%(asctime)s %(name)s %(message)s")
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    sys.path.append(os.path.join(here, "vendor"))   # bundled pure-Python websockets/segno: used only when not installed
    log.info("Fused Guard v3 starting")
    try:   # new packages arrive with Fused OS updates: install anything missing before the services load
        import fused_deps
        r = fused_deps.ensure(cfg)
        if r["failed"]:
            log.error("Python packages that could not be installed: %s", ", ".join(r["failed"]))
    except Exception as e:
        log.error("dependency check failed: %s", e)
    try:
        g = Guard(cfg)
    except Exception as e:                     # numpy/Pillow missing (small printer boards): run everything else
        log.error("camera AI is off on this board (%s). Fused Cloud, Revive, print-from-layer, tools and "
                  "maintenance still run. For AI Guard use a helper device: scripts/install_helper.sh", e)
        g = Lite(cfg)
    g.run()


class Lite(Guard):
    """Fused Guard without the camera AI, for boards where numpy or Pillow can't be installed."""
    def __init__(self, cfg):                    # pylint: disable=super-init-not-called
        self.cfg = cfg
        self.mr = Moonraker(cfg.get("moonraker", "http://127.0.0.1:7125"))
        self.dir = os.path.expanduser(cfg.get("data_dir", "~/printer_data/config/fused"))
        self.objs = []

    def run(self):
        self.start_services()
        told = False
        while True:
            try:
                if not told:
                    self.mr.set_var("state", "off")
                    self.mr.say("Fused Guard: camera AI is off on this board; Fused Cloud and the other services run. "
                                "For AI Guard add a helper device (README).")
                    told = True
            except Exception:
                pass
            time.sleep(60)


if __name__ == "__main__":
    main()
