#!/usr/bin/env python3
"""Synthetic benchmark for the Fused Guard spaghetti detectors.

Renders 320x240 camera frames of a print: a textured plate with uneven light and sensor noise,
a part growing layer by layer (straight walls), a toolhead moving over it, plus the things
that cause false alarms (light switched on/off, a hand reaching in, the part's shadow, a
bright reflection). Failure prints add spaghetti (tangled lines) or a growing blob.

It is a synthetic test: real-camera accuracy depends on the camera, light and angle. It is used
to compare detectors and settings, not to promise a number.
    python3 tests/guard_eval.py            # 40 normal + 40 failure prints per detector
"""
import math, os, random, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "guard"))
from fused_vision import SpaghettiV4, Quality, normalise, gradients

W, H = 320, 240


def line(img, x0, y0, x1, y1, v, t=1):
    n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
    for i in range(n):
        x = int(x0 + (x1 - x0) * i / n); y = int(y0 + (y1 - y0) * i / n)
        img[max(0, y - t):y + t, max(0, x - t):x + t] = v


class Scene:
    def __init__(self, rng, fail=None):
        self.r = rng
        yy, xx = np.mgrid[0:H, 0:W]
        self.plate = 90 + 25 * (xx / W) + 15 * (yy / H) + rng.normal(0, 6, (H, W))     # textured PEI, uneven light
        if rng.random() < .5:                                                                 # logo / pattern on the plate
            for k in range(6):
                line(self.plate, rng.integers(60, 260), rng.integers(140, 220), rng.integers(60, 260), rng.integers(140, 220), 140, 1)
        self.part = (rng.integers(110, 170), rng.integers(150, 180), rng.integers(40, 80), rng.integers(30, 50))   # x, y, w, depth
        self.fail, self.onset = fail, rng.integers(30, 70) if fail else 10 ** 9
        self.events = {}
        for _ in range(rng.integers(1, 4)):
            self.events[int(rng.integers(20, 110))] = rng.choice(["light", "hand", "glare", "light_off"])
        self.lines, self.blob = [], None
        self.light = 0.0

    def frame(self, t):
        r = self.r
        img = self.plate.copy() + self.light
        x, y, w, d = self.part
        hgt = min(60, t * 0.6)                                       # the part grows upwards in the image
        top = int(y - hgt)
        img[top:y, x:x + w] = 150 + self.light
        img[top:top + 3, x:x + w] = 175 + self.light                  # top edge
        for k in range(top, y, 4):                                    # layer lines
            img[k, x:x + w] = 140 + self.light
        img[y:y + 6, x + 4:x + w + 10] -= 25                          # shadow
        ev = self.events.get(t)
        if ev == "light":
            self.light = 35.0
        elif ev == "light_off":
            self.light = -30.0
        if t >= self.onset:
            k = t - self.onset
            cx, cy = x + w // 2 + int(r.integers(-30, 30)), y - int(hgt / 2)
            if self.fail == "spaghetti":
                for _ in range(3):
                    px, py = (self.lines[-1][2], self.lines[-1][3]) if self.lines and r.random() < .7 else (cx, cy)
                    ang = r.uniform(0, 2 * math.pi); L = r.uniform(8, 22)
                    self.lines.append((px, py, px + L * math.cos(ang), py + L * math.sin(ang)))
            elif self.fail == "blob":
                self.blob = (cx, cy, min(30, 4 + k * .6))
        for (a, b, c, e) in self.lines:
            line(img, a, b, c, e, 200 + self.light, 1)
        if self.blob:
            bx, by, br = self.blob
            yy, xx = np.ogrid[0:H, 0:W]
            m = (xx - bx) ** 2 + ((yy - by) * 1.3) ** 2 < br ** 2
            if not hasattr(self, 'btex'):
                self.btex = r.normal(0, 18, (H, W))          # a blob's surface doesn't change between frames
            img[m] = 185 + self.light + self.btex[m]
        # toolhead: dark box above the nozzle, moving every frame
        tx = int(80 + 160 * (0.5 + 0.5 * math.sin(t * 0.9 + r.random())))
        ty = int(top - 10)
        img[max(0, ty - 70):ty, max(0, tx - 30):tx + 30] = 40 + self.light
        line(img, tx, ty, tx, ty + 8, 200, 1)
        if ev == "hand" or self.events.get(t - 1) == "hand":
            img[0:200, 0:110] = 120 + self.light + r.normal(0, 8, (200, 110))
        if ev == "glare":
            yy, xx = np.ogrid[0:H, 0:W]
            img[(xx - 250) ** 2 + (yy - 120) ** 2 < 400] = 250
        img += r.normal(0, 3, img.shape)                              # sensor noise
        return np.clip(img, 0, 255).astype(np.float32)


class EdgeV3:
    """The v3 detector, for comparison."""
    def __init__(self, roi=(0.15, 0.45, 0.85, 0.95), learn=15):
        self.r, self.learn, self.base = roi, learn, []

    def score(self, g, mask=None, tool=None):
        n = normalise(g); gx, gy = gradients(n); e = np.hypot(gx, gy) > 60
        h, w = e.shape; r = self.r
        dens = float(e[int(r[1] * h):int(r[3] * h), int(r[0] * w):int(r[2] * w)].mean())
        if len(self.base) < self.learn:
            self.base.append(dens); return 0.0
        m = sum(self.base) / len(self.base)
        return max(0.0, min(1.0, (dens - m) / max(m, .01) / 1.5))


def run(make, n=40, frames=120, thr=0.6, need=3, ema=0.5, quality=False):
    fa = det = 0; delays = []
    for kind in ("normal", "spaghetti", "blob"):
        for i in range(n if kind == "normal" else n // 2):
            rng = np.random.default_rng({"normal": 11, "spaghetti": 503, "blob": 907}[kind] * 1000 + i)
            sc = Scene(rng, None if kind == "normal" else kind)
            d = make(); q = Quality() if quality else None
            e = 0.0; run_ = 0; hit = None
            for t in range(frames):
                g = sc.frame(t)
                if q is not None and not q.check(g)["usable"]:
                    run_ = 0; continue
                s = d.score(g)
                e = ema * s + (1 - ema) * e
                run_ = run_ + 1 if e >= thr else 0
                if run_ >= need:
                    hit = t; break
            if kind == "normal":
                fa += hit is not None
            elif hit is not None and hit >= sc.onset:
                det += 1; delays.append(hit - sc.onset)
            elif hit is not None:
                fa += 0          # alarm before the failure started: counted as a miss for this print
    nf = n // 2 * 2
    return {"false_alarm_prints": "%d/%d" % (fa, n), "false_alarm_rate": round(fa / n, 3),
            "detected": "%d/%d" % (det, nf), "recall": round(det / nf, 3),
            "mean_delay_frames": round(sum(delays) / len(delays), 1) if delays else None}


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    print("v3 edges      ", run(lambda: EdgeV3(), n))
    print("v4 multi-cue  ", run(lambda: SpaghettiV4({}), n, ema=1.0, quality=True))
