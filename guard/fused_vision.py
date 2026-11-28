"""Fused Guard vision v4 - camera checks with fewer false alarms.

What changed against the v3 edge detector (one number: edge density in the bed area vs. the
first frames of the print):

  1. Frame quality first. Every frame is graded (brightness, contrast, sharpness against the
     camera's own normal, frozen stream, sudden light change). Frames that can't be trusted are
     not scored, and the dashboard says "camera can't see" instead of guessing.
  2. A grid instead of one number. The image is split into 16 x 12 cells. Each cell learns its
     own normal edge density (median and MAD of the first frames, then a slow update while it
     stays normal), so a textured plate, a logo or a bright corner can't raise the score.
  3. Motion is ignored. Cells that change a lot from one frame to the next are the moving
     toolhead or a hand, not a failure; they don't count in that frame. With bed corners set,
     the toolhead area is also masked from its live position.
  4. Persistence. A cell only counts when it is abnormal in 3 of the last 5 usable frames.
     Abnormal cells are joined into blobs; only the biggest blob is scored.
  5. Shape. Spaghetti and blobs have edges in every direction; printed walls are straight.
     The orientation entropy of the edges inside the blob separates them.
  6. Growth. A failure grows from frame to frame; a reflection does not.

  score = sigmoid(-5 + 3.5 strength + 3 size + 2.5 tangle + 1.5 growth)   (all 0..1)

The detector reports where it looked (the grid of abnormal cells) and the blob's box, so the
alert shows exactly what triggered it. Weights and limits are in guard.conf.
"""
import math
from collections import deque

import numpy as np


def _cfg(cfg, k, d, kind=float):
    try:
        v = cfg.get(k, None) if hasattr(cfg, "get") else None
        return kind(v) if v not in (None, "") else d
    except Exception:
        return d


def normalise(a):
    return (a - a.mean()) / (a.std() + 1e-6) * 48 + 128


def gradients(a):
    gx = np.zeros_like(a); gy = np.zeros_like(a)
    gx[:, 1:-1] = a[:, 2:] - a[:, :-2]
    gy[1:-1, :] = a[2:, :] - a[:-2, :]
    return gx, gy


def cells(a, gy_n, gx_n):
    """Mean of each grid cell (array cropped to a multiple of the grid)."""
    h, w = a.shape
    ch, cw = h // gy_n, w // gx_n
    return a[:ch * gy_n, :cw * gx_n].reshape(gy_n, ch, gx_n, cw).mean(axis=(1, 3))


class Quality:
    """Can this frame be trusted? Learns the camera's own normal sharpness."""

    def __init__(self, cfg=None):
        self.cfg = cfg or {}
        self.reset()

    def reset(self):
        self.sharp_hist, self.prev, self.prev_mean, self.frozen = [], None, None, 0

    def check(self, g):
        mean, contrast = float(g.mean()), float(g.std())
        lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
        sharp = float(lap.var())
        sig = g[::6, ::6]
        if self.prev is not None and self.prev.shape == sig.shape and float(np.abs(sig - self.prev).mean()) < 0.05:
            self.frozen += 1           # a live camera always has some sensor noise
        else:
            self.frozen = 0
        self.prev = sig.copy()
        jump = self.prev_mean is not None and abs(mean - self.prev_mean) > _cfg(self.cfg, "light_jump", 22.0)
        self.prev_mean = mean
        if len(self.sharp_hist) < 40:
            self.sharp_hist.append(sharp)
        normal = float(np.median(self.sharp_hist)) if len(self.sharp_hist) >= 8 else None
        issues = []
        if mean < _cfg(self.cfg, "dark_level", 22.0):
            issues.append("too dark: turn the chamber light on")
        elif mean > 238:
            issues.append("over-exposed")
        if contrast < 7:
            issues.append("no detail: lens covered, fogged or pointing at a wall")
        if normal and sharp < max(4.0, normal * _cfg(self.cfg, "blur_ratio", 0.3)):
            issues.append("blurry: lens dirty or out of focus")
        if self.frozen >= _cfg(self.cfg, "frozen_frames", 6, int):
            issues.append("camera image is frozen")
        usable = not any(i.startswith(("too dark", "over", "no detail", "camera image")) for i in issues)
        return {"usable": usable and not jump, "ok": not issues, "issues": issues, "light_jump": bool(jump),
                "brightness": round(mean), "contrast": round(contrast, 1), "sharpness": round(sharp, 1),
                "sharp_normal": round(normal, 1) if normal else None}


class SpaghettiV4:
    GX, GY = 16, 12

    def __init__(self, cfg=None):
        cfg = cfg or {}
        self.learn = _cfg(cfg, "baseline_frames", 15, int)
        self.z_cell = _cfg(cfg, "cell_z", 3.5)
        self.z_int = _cfg(cfg, "cell_z_light", 4.0)
        self.edge_thr = _cfg(cfg, "edge_thr", 60.0)
        self.motion_thr = _cfg(cfg, "motion_thr", 22.0)
        self.adapt = _cfg(cfg, "baseline_adapt", 0.01)
        self.need = _cfg(cfg, "persist_need", 3, int)
        self.tangle_min = _cfg(cfg, "tangle_min", 0.8)
        self.win = _cfg(cfg, "persist_window", 5, int)
        self.w = [_cfg(cfg, "w_bias", -5.0), _cfg(cfg, "w_strength", 3.5), _cfg(cfg, "w_size", 3.0),
                  _cfg(cfg, "w_tangle", 2.5), _cfg(cfg, "w_growth", 1.5)]
        r = str(_cfg(cfg, "roi", "0.15,0.45,0.85,0.95", str)).split(",")
        self.roi = [float(v) for v in r]
        self.reset()

    def reset(self):
        self.base, self.med, self.mad = [], None, None
        self.ibase, self.imed, self.imad = [], None, None
        self.hist = deque(maxlen=self.win)
        self.areas = deque(maxlen=8)
        self.prev = None
        self.last = {"learning": True}

    def _valid(self, shape, mask, tool):
        gy, gx = self.GY, self.GX
        if mask is not None and mask.any():
            v = cells(mask.astype(np.float32), gy, gx) > 0.5
        else:
            v = np.zeros((gy, gx), bool)
            x1, y1, x2, y2 = self.roi
            v[int(y1 * gy):max(int(y1 * gy) + 1, int(math.ceil(y2 * gy))), int(x1 * gx):max(int(x1 * gx) + 1, int(math.ceil(x2 * gx)))] = True
        if tool is not None and tool.any():
            v &= ~(cells(tool.astype(np.float32), gy, gx) > 0.2)
        return v

    def score(self, g, mask=None, tool=None):
        gy, gx = self.GY, self.GX
        n = normalise(g)
        dx, dy = gradients(n)
        mag = np.hypot(dx, dy)
        e = mag > self.edge_thr
        dens = cells(e.astype(np.float32), gy, gx)
        mu = cells(n, gy, gx)                 # brightness per cell after lighting normalisation (blobs have few edges)
        valid = self._valid(g.shape, mask, tool)
        moving = np.zeros((gy, gx), bool)
        if self.prev is not None and self.prev.shape == n.shape:
            moving = cells(np.abs(n - self.prev), gy, gx) > self.motion_thr
        self.prev = n
        if self.med is None:
            still = (float(moving[valid].mean()) <= .3) if valid.any() else True
            if still:                  # learn from frames where the toolhead isn't sweeping the view
                self.base.append(dens); self.ibase.append(mu)
            if len(self.base) >= self.learn:
                b = np.array(self.base)
                self.med = np.median(b, axis=0)
                self.mad = np.median(np.abs(b - self.med), axis=0)
                b = np.array(self.ibase)
                self.imed = np.median(b, axis=0)
                self.imad = np.median(np.abs(b - self.imed), axis=0)
            self.last = {"learning": True, "learned": len(self.base), "of": self.learn}
            return 0.0
        z = (dens - self.med) / (1.4826 * self.mad + 0.01 + 0.15 * self.med)
        zi = np.abs(mu - self.imed) / (1.4826 * self.imad + 3.0)
        z = np.maximum(z, zi * self.z_cell / self.z_int)       # either cue can make a cell abnormal
        anom = (z > self.z_cell) & valid & ~moving
        upd = valid & ~anom & ~moving
        a = self.adapt
        self.mad[upd] = (1 - a) * self.mad[upd] + a * np.abs(dens[upd] - self.med[upd])
        self.med[upd] = (1 - a) * self.med[upd] + a * dens[upd]
        self.imad[upd] = (1 - a) * self.imad[upd] + a * np.abs(mu[upd] - self.imed[upd])
        self.imed[upd] = (1 - a) * self.imed[upd] + a * mu[upd]
        self.hist.append(anom)
        if len(self.hist) < self.need:
            self.last = {"learning": False, "cells": 0, "score": 0.0}
            return 0.0
        persist = np.sum(np.array(self.hist), axis=0) >= self.need
        blob = self._largest(persist)
        if not blob:
            self.areas.append(0)
            self.last = {"learning": False, "cells": 0, "score": 0.0, "grid": self._bits(persist)}
            return 0.0
        ys = np.array([b[0] for b in blob]); xs = np.array([b[1] for b in blob])
        zb = float(np.clip(z[ys, xs], 0, 50).mean())
        f1 = min(max((zb - self.z_cell) / 6.0, 0.0), 1.0)
        f2 = min(len(blob) / 6.0, 1.0)
        H = self._entropy(e, dx, dy, mag, blob)
        f3 = min(max((H - 0.55) / 0.4, 0.0), 1.0)
        self.areas.append(len(blob))
        f4 = min(max((self.areas[-1] - self.areas[-4]) / 4.0, 0.0), 1.0) if len(self.areas) >= 4 else 0.0
        w = self.w
        s = 1.0 / (1.0 + math.exp(-(w[0] + w[1] * f1 + w[2] * f2 + w[3] * f3 + w[4] * f4)))
        # gates: printed walls are straight (low tangle) and a single cell is too little evidence
        s *= min(max((H - self.tangle_min) / 0.08, 0.0), 1.0) * (1.0 if len(blob) >= 2 else 0.5)
        box = [round(float(xs.min()) / gx, 3), round(float(ys.min()) / gy, 3), round(float(xs.max() + 1) / gx, 3), round(float(ys.max() + 1) / gy, 3)]
        self.last = {"learning": False, "score": round(s, 3), "cells": len(blob), "strength": round(f1, 2), "size": round(f2, 2),
                     "tangle": round(f3, 2), "entropy": round(H, 2), "growth": round(f4, 2), "box": box, "grid": self._bits(persist)}
        return s

    @staticmethod
    def _largest(m):
        seen, best = set(), []
        H, W = m.shape
        for y in range(H):
            for x in range(W):
                if m[y, x] and (y, x) not in seen:
                    comp, st = [], [(y, x)]
                    seen.add((y, x))
                    while st:
                        cy, cx = st.pop(); comp.append((cy, cx))
                        for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1), (cy + 1, cx + 1), (cy - 1, cx - 1), (cy + 1, cx - 1), (cy - 1, cx + 1)):
                            if 0 <= ny < H and 0 <= nx < W and m[ny, nx] and (ny, nx) not in seen:
                                seen.add((ny, nx)); st.append((ny, nx))
                    if len(comp) > len(best):
                        best = comp
        return best

    def _entropy(self, e, dx, dy, mag, blob):
        h, w = e.shape
        ch, cw = h // self.GY, w // self.GX
        sel = np.zeros_like(e)
        for y, x in blob:
            sel[y * ch:(y + 1) * ch, x * cw:(x + 1) * cw] = True
        sel &= e
        if sel.sum() < 20:
            return 0.0
        ang = np.mod(np.arctan2(dy[sel], dx[sel]), np.pi)
        hist, _ = np.histogram(ang, bins=8, range=(0, np.pi), weights=mag[sel])
        p = hist / max(hist.sum(), 1e-9)
        p = p[p > 0]
        return float(-(p * np.log(p)).sum() / math.log(8))

    def _bits(self, m):
        """Abnormal cells as one hex string per row (16 bits), for the dashboard overlay."""
        return ["%04x" % int("".join("1" if v else "0" for v in row), 2) for row in m]


def toolhead_mask(shape, H, pos, size_px=(70, 110)):
    """Image area hidden by the toolhead: a box above the nozzle's point on the bed."""
    if H is None or not pos:
        return None
    v = H @ np.array([pos[0], pos[1], 1.0])
    if abs(v[2]) < 1e-9:
        return None
    u, w_ = v[0] / v[2], v[1] / v[2]
    h, w = shape
    sx, sy = w / 320.0, h / 240.0
    bw, bh = size_px[0] * sx, size_px[1] * sy
    m = np.zeros(shape, bool)
    x1, x2 = int(max(0, u - bw / 2)), int(min(w, u + bw / 2))
    y1, y2 = int(max(0, w_ - bh)), int(min(h, w_ + 12 * sy))
    if x2 > x1 and y2 > y1:
        m[y1:y2, x1:x2] = True
    return m


def annotate(jpeg, box, label, ok=False):
    """Draw the detection box and a label on the snapshot (for the alert window)."""
    try:
        import io
        from PIL import Image, ImageDraw
        im = Image.open(io.BytesIO(jpeg)).convert("RGB")
        d = ImageDraw.Draw(im)
        W, H = im.size
        col = (76, 175, 80) if ok else (239, 83, 80)
        if box:
            x1, y1, x2, y2 = box[0] * W, box[1] * H, box[2] * W, box[3] * H
            for k in range(3):
                d.rectangle([x1 - k, y1 - k, x2 + k, y2 + k], outline=col)
            ty = max(0, y1 - 18)
        else:
            ty = 6
        tw = 7 * len(label) + 10
        d.rectangle([box[0] * W if box else 6, ty, (box[0] * W if box else 6) + tw, ty + 16], fill=col)
        d.text(((box[0] * W if box else 6) + 5, ty + 2), label, fill=(255, 255, 255))
        out = io.BytesIO(); im.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return jpeg
