#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
"The Cat Clearly Did Not Knock Over That Mug"

A pure-standard-library vector illustration rendered to a 1024x1024 PNG.

Pipeline
--------
1. A small rasterizer (scanline polygons, analytic ellipses, rounded rects,
   round-dab strokes, thin lines, soft multi-layer glows, vertical gradients)
   paints into three byte planes (R, G, B) at 2048x2048 -- 2x supersampling.
   Flat spans are written with C-speed bytearray slice assignment; alpha
   blending uses bytes.translate() with cached 256-entry blend tables.
2. The internal buffer is box-downsampled to 1024x1024, with a smooth
   vignette + warm window-light grade applied in the composite pass.
3. The PNG is hand-encoded with zlib + struct.

Only the Python standard library is used.
"""

import math
import os
import struct
import time
import zlib

# ---------------------------------------------------------------- configuration

SS = 2                      # supersampling factor (2 -> 2048x2048 internal)
OUT_SIZE = 1024
W = OUT_SIZE * SS
H = OUT_SIZE * SS

TAU = math.pi * 2.0


# ---------------------------------------------------------------- colour helpers

def hx(s):
    """'#rrggbb' -> (r, g, b)."""
    s = s.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def mix(c1, c2, t):
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (int(c1[0] + (c2[0] - c1[0]) * t + 0.5),
            int(c1[1] + (c2[1] - c1[1]) * t + 0.5),
            int(c1[2] + (c2[2] - c1[2]) * t + 0.5))


def darken(c, f):
    return (max(0, int(c[0] * f)), max(0, int(c[1] * f)), max(0, int(c[2] * f)))


def lighten(c, f):
    return mix(c, (255, 255, 255), f)


# ---------------------------------------------------------------- geometry helpers

def rot_pts(pts, cx, cy, ang):
    """Rotate a point list about (cx, cy)."""
    ca = math.cos(ang)
    sa = math.sin(ang)
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca) for (x, y) in pts]


def ellipse_pts(cx, cy, rx, ry, ang=0.0, seg=64, a0=0.0, a1=TAU):
    """Sample an (optionally rotated) ellipse into a closed polygon."""
    ca = math.cos(ang)
    sa = math.sin(ang)
    out = []
    full = abs((a1 - a0) - TAU) < 1e-9
    n = seg if full else seg + 1
    for i in range(n):
        a = a0 + (a1 - a0) * i / seg
        x = math.cos(a) * rx
        y = math.sin(a) * ry
        out.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
    return out


def rr_pts(x0, y0, x1, y1, r, seg=10):
    """Rounded-rectangle outline as a polygon (y-down coordinates)."""
    r = min(r, (x1 - x0) * 0.5, (y1 - y0) * 0.5)
    pts = []
    corners = (
        (x1 - r, y0 + r, -math.pi * 0.5, 0.0),
        (x1 - r, y1 - r, 0.0, math.pi * 0.5),
        (x0 + r, y1 - r, math.pi * 0.5, math.pi),
        (x0 + r, y0 + r, math.pi, math.pi * 1.5),
    )
    for (ccx, ccy, a0, a1) in corners:
        for i in range(seg + 1):
            a = a0 + (a1 - a0) * i / seg
            pts.append((ccx + r * math.cos(a), ccy + r * math.sin(a)))
    return pts


def heart_pts(cx, cy, size):
    """Classic parametric heart, point down, roughly `size` units tall."""
    pts = []
    n = 48
    for i in range(n):
        t = TAU * i / n
        x = 16.0 * (math.sin(t) ** 3)
        y = 13.0 * math.cos(t) - 5.0 * math.cos(2 * t) \
            - 2.0 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((cx + x * size / 16.0, cy - y * size / 16.0))
    return pts


def arc_band_pts(cx, cy, rx, ry, a0, a1, thick, seg=18):
    """Crescent / arc-band polygon: outer arc followed by the inner arc reversed."""
    outer = []
    inner = []
    k = 1.0 - thick / max(rx, 1e-6)
    for i in range(seg + 1):
        a = a0 + (a1 - a0) * i / seg
        ca = math.cos(a)
        sa = math.sin(a)
        outer.append((cx + ca * rx, cy + sa * ry))
        inner.append((cx + ca * rx * k, cy + sa * ry * k))
    inner.reverse()
    return outer + inner


def quad_pts(cx, cy, ux, uy, half_u, half_v):
    """A rotated rectangle: half extent `half_u` along (ux, uy), `half_v` across."""
    vx, vy = -uy, ux
    return [(cx + ux * half_u + vx * half_v, cy + uy * half_u + vy * half_v),
            (cx + ux * half_u - vx * half_v, cy + uy * half_u - vy * half_v),
            (cx - ux * half_u - vx * half_v, cy - uy * half_u - vy * half_v),
            (cx - ux * half_u + vx * half_v, cy - uy * half_u + vy * half_v)]


def path_length(pts):
    return sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
               for i in range(len(pts) - 1))


def path_point(pts, s):
    """Point + unit tangent at arc length `s` along a polyline."""
    acc = 0.0
    last = len(pts) - 2
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        d = math.hypot(x1 - x0, y1 - y0)
        if acc + d >= s or i == last:
            t = (s - acc) / d if d > 1e-9 else 0.0
            t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
            if d > 1e-9:
                return (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t,
                        (x1 - x0) / d, (y1 - y0) / d)
            return (x0, y0, 1.0, 0.0)
        acc += d
    return (pts[-1][0], pts[-1][1], 1.0, 0.0)


# ---------------------------------------------------------------- rasterizer

class Canvas(object):
    """Three byte planes (R/G/B) with fast spans and alpha blending."""

    __slots__ = ("w", "h", "R", "G", "B", "_luts", "_fills")

    def __init__(self, w, h, bg=(255, 255, 255)):
        self.w = w
        self.h = h
        n = w * h
        self.R = bytearray([bg[0]]) * n
        self.G = bytearray([bg[1]]) * n
        self.B = bytearray([bg[2]]) * n
        self._luts = {}
        self._fills = {}

    # -- low level ---------------------------------------------------------

    def _fillbytes(self, c):
        f = self._fills.get(c)
        if f is None:
            f = bytes([c]) * self.w
            self._fills[c] = f
        return f

    def _lut(self, c, a):
        key = (c, a)
        t = self._luts.get(key)
        if t is None:
            af = a / 255.0
            inv = 1.0 - af
            base = c * af
            t = bytes(min(255, int(d * inv + base + 0.5)) for d in range(256))
            self._luts[key] = t
        return t

    def _span(self, y, xa, xb, color, alpha=255):
        """Blend one horizontal span (internal pixel coordinates)."""
        if xa < 0:
            xa = 0
        if xb > self.w:
            xb = self.w
        if xb <= xa:
            return
        i0 = y * self.w + xa
        i1 = y * self.w + xb
        ln = xb - xa
        r, g, b = color
        if alpha >= 255:
            self.R[i0:i1] = self._fillbytes(r)[:ln]
            self.G[i0:i1] = self._fillbytes(g)[:ln]
            self.B[i0:i1] = self._fillbytes(b)[:ln]
        elif alpha > 0:
            self.R[i0:i1] = self.R[i0:i1].translate(self._lut(r, alpha))
            self.G[i0:i1] = self.G[i0:i1].translate(self._lut(g, alpha))
            self.B[i0:i1] = self.B[i0:i1].translate(self._lut(b, alpha))

    def _vspan(self, x, ya, yb, color, alpha=255):
        """Blend one vertical span (internal pixel coordinates)."""
        if ya < 0:
            ya = 0
        if yb > self.h:
            yb = self.h
        if yb <= ya:
            return
        r, g, b = color
        w = self.w
        R = self.R
        G = self.G
        B = self.B
        if alpha >= 255:
            for y in range(ya, yb):
                i = y * w + x
                R[i] = r
                G[i] = g
                B[i] = b
        elif alpha > 0:
            tr = self._lut(r, alpha)
            tg = self._lut(g, alpha)
            tb = self._lut(b, alpha)
            for y in range(ya, yb):
                i = y * w + x
                R[i] = tr[R[i]]
                G[i] = tg[G[i]]
                B[i] = tb[B[i]]

    # -- primitives (all take DESIGN-space coordinates, 0..1024) -----------

    def rect(self, x0, y0, x1, y1, color, alpha=255):
        if x1 <= x0 or y1 <= y0:
            return
        ix0 = max(0, int(round(x0 * SS)))
        ix1 = min(self.w, int(round(x1 * SS)))
        iy0 = max(0, int(round(y0 * SS)))
        iy1 = min(self.h, int(round(y1 * SS)))
        for y in range(iy0, iy1):
            self._span(y, ix0, ix1, color, alpha)

    def vgrad(self, x0, y0, x1, y1, c_top, c_bot, alpha=255):
        """Vertical linear gradient over a rectangle."""
        ix0 = max(0, int(round(x0 * SS)))
        ix1 = min(self.w, int(round(x1 * SS)))
        iy0 = max(0, int(round(y0 * SS)))
        iy1 = min(self.h, int(round(y1 * SS)))
        span = max(1, iy1 - iy0 - 1)
        for y in range(iy0, iy1):
            t = (y - iy0) / float(span)
            self._span(y, ix0, ix1, mix(c_top, c_bot, t), alpha)

    def poly(self, pts, color, alpha=255):
        """Even-odd scanline polygon fill."""
        n = len(pts)
        if n < 3:
            return
        xs = [p[0] * SS for p in pts]
        ys = [p[1] * SS for p in pts]
        ymin = int(math.floor(min(ys)))
        ymax = int(math.ceil(max(ys)))
        if ymin < 0:
            ymin = 0
        if ymax > self.h - 1:
            ymax = self.h - 1
        ex = []
        for i in range(n):
            j = i + 1
            if j == n:
                j = 0
            ax = xs[i]
            ay = ys[i]
            bx = xs[j]
            by = ys[j]
            if ay == by:
                continue
            if ay > by:
                ax, ay, bx, by = bx, by, ax, ay
            ex.append((ay, by, ax, (bx - ax) / (by - ay)))
        for y in range(ymin, ymax + 1):
            yc = y + 0.5
            xcs = []
            for (ay, by, ax, sl) in ex:
                if ay <= yc < by:
                    xcs.append(ax + (yc - ay) * sl)
            if len(xcs) < 2:
                continue
            xcs.sort()
            for k in range(0, len(xcs) - 1, 2):
                self._span(y, int(round(xcs[k])), int(round(xcs[k + 1])),
                           color, alpha)

    def ellipse(self, cx, cy, rx, ry, color, alpha=255):
        """Axis-aligned ellipse, analytic per scanline (very fast)."""
        if rx <= 0 or ry <= 0:
            return
        ecx = cx * SS
        ecy = cy * SS
        erx = rx * SS
        ery = ry * SS
        y0 = int(math.floor(ecy - ery))
        y1 = int(math.ceil(ecy + ery))
        if y0 < 0:
            y0 = 0
        if y1 > self.h - 1:
            y1 = self.h - 1
        for y in range(y0, y1 + 1):
            dy = (y + 0.5 - ecy) / ery
            if dy <= -1.0 or dy >= 1.0:
                continue
            hw = erx * math.sqrt(1.0 - dy * dy)
            self._span(y, int(round(ecx - hw)), int(round(ecx + hw)),
                       color, alpha)

    def rrect(self, x0, y0, x1, y1, r, color, alpha=255):
        """Axis-aligned rounded rectangle."""
        if x1 <= x0 or y1 <= y0:
            return
        ix0 = x0 * SS
        iy0 = y0 * SS
        ix1 = x1 * SS
        iy1 = y1 * SS
        ir = r * SS
        ir = min(ir, (ix1 - ix0) * 0.5, (iy1 - iy0) * 0.5)
        if ir < 0.6:
            self.rect(x0, y0, x1, y1, color, alpha)
            return
        yy0 = max(0, int(math.floor(iy0)))
        yy1 = min(self.h - 1, int(math.ceil(iy1)))
        rr = ir * ir
        for y in range(yy0, yy1 + 1):
            yc = y + 0.5
            if yc < iy0 or yc > iy1:
                continue
            if yc < iy0 + ir:
                dy = (iy0 + ir) - yc
                dx = math.sqrt(max(0.0, rr - dy * dy))
                left = ix0 + ir - dx
                right = ix1 - ir + dx
            elif yc > iy1 - ir:
                dy = yc - (iy1 - ir)
                dx = math.sqrt(max(0.0, rr - dy * dy))
                left = ix0 + ir - dx
                right = ix1 - ir + dx
            else:
                left = ix0
                right = ix1
            self._span(y, int(round(left)), int(round(right)), color, alpha)

    def glow(self, cx, cy, rx, ry, color, strength=70, layers=30):
        """Soft radial blob built from many nested ellipses (no visible rings)."""
        strength = max(1, min(254, int(strength)))
        layers = max(2, int(layers))
        a = 255.0 * (1.0 - (1.0 - strength / 255.0) ** (1.0 / layers))
        a = max(1, int(round(a)))
        last = layers - 1
        for i in range(layers):
            f = 1.0 - 0.82 * (i / float(last))
            self.ellipse(cx, cy, rx * f, ry * f, color, a)

    def stroke(self, pts, width, color, alpha=255, spacing=None):
        """Thick polyline drawn as overlapping round dabs (capsule chain)."""
        r = width * 0.5
        if r <= 0:
            return
        if spacing is None:
            spacing = max(0.8, r * 0.55)
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            d = math.hypot(x1 - x0, y1 - y0)
            n = max(1, int(d / spacing))
            for k in range(n):
                t = k / float(n)
                self.ellipse(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t,
                             r, r, color, alpha)
        self.ellipse(pts[-1][0], pts[-1][1], r, r, color, alpha)

    def taper(self, pts, w0, w1, color, alpha=255):
        """Stroke whose width tapers linearly from w0 to w1 along the path."""
        total = path_length(pts)
        if total <= 0.0:
            return
        r0 = w0 * 0.5
        r1 = w1 * 0.5
        s = 0.0
        while s < total:
            x, y, tx, ty = path_point(pts, s)
            r = r0 + (r1 - r0) * (s / total)
            self.ellipse(x, y, r, r, color, alpha)
            s += max(0.6, r * 0.5)
        self.ellipse(pts[-1][0], pts[-1][1], r1, r1, color, alpha)

    def thinline(self, pts, color, alpha=255, thick=1.4):
        """Thin polyline: iterates along the long axis of every segment."""
        hw = thick * 0.5
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            dx = x1 - x0
            dy = y1 - y0
            if abs(dx) >= abs(dy):
                if dx < 0:
                    x0, y0, x1, y1 = x1, y1, x0, y0
                    dx = -dx
                    dy = -dy
                xa = int(round(x0 * SS))
                xb = int(round(x1 * SS))
                if xb <= xa:
                    xb = xa + 1
                inv = dy / float(xb - xa)
                for x in range(xa, xb):
                    yy = y0 * SS + inv * (x - x0 * SS)
                    self._vspan(x, int(round(yy - hw * SS)),
                                int(round(yy + hw * SS)) + 1, color, alpha)
            else:
                if dy < 0:
                    x0, y0, x1, y1 = x1, y1, x0, y0
                    dx = -dx
                    dy = -dy
                ya = int(round(y0 * SS))
                yb = int(round(y1 * SS))
                if yb <= ya:
                    yb = ya + 1
                inv = dx / float(yb - ya)
                for y in range(ya, yb):
                    xx = x0 * SS + inv * (y - y0 * SS)
                    self._span(y, int(round(xx - hw * SS)),
                               int(round(xx + hw * SS)) + 1, color, alpha)


# ---------------------------------------------------------------- scene pieces

def draw_wall(cv, P):
    cv.vgrad(0, 0, 1024, 622, P["wall_top"], P["wall_bot"])
    # warm window light spilling in from the upper-left
    cv.glow(170, 40, 560, 420, (255, 249, 232), strength=135, layers=44)
    cv.glow(60, 240, 320, 440, (255, 247, 228), strength=60, layers=36)
    # faint diagonal shafts of window light falling in from the upper-left
    cv.poly([(30, -10), (830, 590), (1000, 590), (200, -10)], (255, 250, 234), 20)
    cv.poly([(300, -10), (1100, 590), (1160, 590), (360, -10)], (255, 250, 234), 15)


def draw_frame_picture(cv, P):
    """A tiny framed fish portrait on the wall (the cat's hero)."""
    fx0, fy0, fx1, fy1 = 692, 108, 848, 272
    # soft cast shadow on the wall
    cv.glow(fx1 - 4, fy1 - 2, 118, 108, P["shadow"], strength=42, layers=24)
    # outer frame + lip
    cv.rrect(fx0 - 6, fy0 - 6, fx1 + 6, fy1 + 6, 11, P["frame_dark"])
    cv.rrect(fx0, fy0, fx1, fy1, 8, P["frame"])
    cv.rrect(fx0 + 4, fy0 + 3, fx1 - 4, fy0 + 10, 3, P["frame_hi"], 130)
    cv.rrect(fx0 + 3, fy1 - 9, fx1 - 3, fy1 - 3, 3, P["frame_dark"], 120)
    # mat / paper
    cv.rrect(fx0 + 20, fy0 + 20, fx1 - 20, fy1 - 20, 4, P["paper"])
    # little sea tint inside the picture
    cv.rrect(fx0 + 32, fy0 + 44, fx1 - 32, fy1 - 36, 7, P["sea"], 60)
    # tiny waves
    for wy in (fy0 + 104, fy0 + 116):
        pts = [(fx0 + 40 + i * 8, wy + 3.2 * math.sin(i * 1.35)) for i in range(9)]
        cv.thinline(pts, P["sea"], 150, 2.0)

    cx = (fx0 + fx1) * 0.5 + 2
    cy = (fy0 + fy1) * 0.5 + 2
    # fish tail + dorsal fin
    cv.poly([(cx - 26, cy), (cx - 54, cy - 21), (cx - 45, cy),
             (cx - 54, cy + 21)], P["fish"])
    cv.poly([(cx - 6, cy - 18), (cx + 6, cy - 34), (cx + 16, cy - 16)], P["fish"])
    # fish body
    cv.ellipse(cx + 2, cy, 36, 22, P["fish"])
    cv.ellipse(cx + 10, cy + 6, 21, 9, P["fish_belly"], 155)
    # eye + smile
    cv.ellipse(cx + 20, cy - 5, 5.4, 5.4, P["paper"])
    cv.ellipse(cx + 21, cy - 5, 2.8, 2.8, P["ink"])
    cv.thinline([(cx + 14, cy + 5), (cx + 22, cy + 8), (cx + 29, cy + 5)], P["fish_dark"], 200, 2.0)
    # bubbles
    cv.ellipse(cx + 48, cy - 17, 4.4, 4.4, P["sea"], 190)
    cv.ellipse(cx + 58, cy - 32, 3.0, 3.0, P["sea"], 165)
    cv.ellipse(cx + 54, cy - 2, 2.4, 2.4, P["sea"], 140)
    # hanging nail + string
    nx = (fx0 + fx1) * 0.5
    cv.thinline([(nx, fy0 - 24), (nx, fy0 - 4)], P["ink"], 190, 2.0)
    cv.ellipse(nx, fy0 - 25, 5.4, 5.4, P["frame_dark"])
    cv.ellipse(nx - 1.5, fy0 - 26.5, 1.8, 1.8, P["frame_hi"], 170)


def draw_table(cv, P):
    cv.vgrad(0, 620, 1024, 1024, P["wood_back"], P["wood_front"])
    # contact shadow where the wall meets the table
    cv.glow(512, 621, 860, 46, P["shadow"], strength=80, layers=26)
    # warm light pool on the tabletop, left side
    cv.glow(240, 738, 430, 140, (255, 238, 206), strength=52, layers=34)

    # plank seams
    for sy in (716, 812, 902, 975):
        cv.rect(0, sy - 2.2, 1024, sy + 2.2, P["wood_seam"], 100)
        cv.rect(0, sy - 6.5, 1024, sy - 3.0, P["wood_hi"], 55)
        cv.rect(0, sy + 3.0, 1024, sy + 5.0, P["wood_seam"], 28)

    # grain: long, lazy, slightly wavy strokes per plank
    grain_specs = [
        (652, 3.5, 0.90, P["wood_seam"], 42, 3.0),
        (678, 2.0, 1.40, P["wood_hi"], 46, 2.0),
        (744, 4.0, 0.80, P["wood_seam"], 38, 3.0),
        (778, 2.5, 1.25, P["wood_hi"], 42, 2.0),
        (840, 3.0, 0.95, P["wood_seam"], 40, 3.0),
        (866, 2.0, 1.55, P["wood_hi"], 38, 2.0),
        (936, 3.2, 0.85, P["wood_seam"], 38, 3.0),
        (952, 2.0, 1.30, P["wood_hi"], 36, 2.0),
        (1002, 2.5, 1.05, P["wood_seam"], 40, 3.0),
    ]
    for (gy, amp, freq, col, al, th) in grain_specs:
        pts = []
        x = -30.0
        while x <= 1054.0:
            ph = freq * (x / 120.0) + gy * 0.07
            pts.append((x, gy + amp * math.sin(ph)
                        + amp * 0.45 * math.sin(ph * 2.7 + 1.0)))
            x += 26.0
        cv.thinline(pts, col, al, th)

    # a few knots
    for (kx, ky, kr) in ((128, 752, 15), (874, 852, 12), (610, 1002, 10)):
        cv.ellipse(kx, ky, kr, kr * 0.52, P["wood_seam"], 50)
        cv.ellipse(kx, ky, kr * 0.62, kr * 0.32, P["wood_seam"], 55)
        cv.ellipse(kx, ky, kr * 0.26, kr * 0.14, P["wood_seam"], 65)

    # near edge of the table falls into shadow
    for i in range(10):
        y0 = 1000 + i * 2.4
        cv.rect(0, y0, 1024, 1024, P["shadow"], 7 + i * 3)


def draw_plant(cv, P):
    """Small potted plant at the right edge of the table."""
    bx, by = 942, 648          # base centre of the pot
    cv.glow(bx + 6, by + 3, 76, 22, P["shadow"], strength=110, layers=20)
    leaves = [
        ((bx - 42, by - 120), 27, 66, -0.72, P["leaf_dark"]),
        ((bx + 44, by - 118), 25, 64, 0.70, P["leaf"]),
        ((bx - 4, by - 144), 26, 78, -0.06, P["leaf"]),
        ((bx - 62, by - 80), 22, 52, -1.08, P["leaf"]),
        ((bx + 64, by - 82), 22, 52, 1.06, P["leaf_dark"]),
        ((bx - 24, by - 94), 22, 56, -0.38, P["leaf"]),
        ((bx + 26, by - 96), 22, 56, 0.36, P["leaf"]),
    ]
    for (c, rx, ry, ang, col) in leaves:
        cv.poly(ellipse_pts(c[0], c[1], rx, ry, ang, 44), darken(col, 0.78))
        cv.poly(ellipse_pts(c[0], c[1], rx - 2.4, ry - 2.4, ang, 44), col)
        ca = math.cos(ang)
        sa = math.sin(ang)
        cv.thinline([(c[0] - ca * ry * 0.70, c[1] - sa * ry * 0.70),
                     (c[0] + ca * ry * 0.72, c[1] + sa * ry * 0.72)],
                    darken(col, 0.72), 120, 2.2)
        # soft highlight on the lit side of the leaf
        hc = (c[0] - sa * rx * 0.34, c[1] + ca * rx * 0.34)
        cv.poly(ellipse_pts(hc[0], hc[1], rx * 0.34, ry * 0.62, ang, 28),
                lighten(col, 0.28), 70)
    # stems
    for (tx, ty) in ((bx - 30, by - 64), (bx + 30, by - 66), (bx, by - 72)):
        cv.thinline([(bx + (tx - bx) * 0.2, by - 56), (tx, ty)], P["stem"], 255, 5.0)
    # pot (tapered) with outline
    pot = [(bx - 52, by - 64), (bx + 52, by - 64), (bx + 38, by), (bx - 38, by)]
    pot_big = [(bx - 56, by - 67), (bx + 56, by - 67), (bx + 42, by + 3), (bx - 42, by + 3)]
    cv.poly(pot_big, P["pot_dark"])
    cv.poly(pot, P["pot"])
    cv.poly([(bx - 52, by - 64), (bx - 30, by - 64), (bx - 22, by), (bx - 38, by)],
            P["pot_hi"], 110)
    cv.poly([(bx + 24, by - 64), (bx + 52, by - 64), (bx + 38, by), (bx + 16, by)],
            P["pot_dark"], 70)
    # rim
    cv.rrect(bx - 58, by - 77, bx + 58, by - 58, 6, P["pot_dark"])
    cv.rrect(bx - 56, by - 75, bx + 56, by - 60, 5, P["pot_rim"])
    cv.rrect(bx - 48, by - 73, bx + 20, by - 68, 2, P["pot_hi"], 130)


def _blob_pts(cx, cy, rx, ry, seed=0.0, n=64, wob=0.17):
    pts = []
    for i in range(n):
        a = TAU * i / n
        r = (1.0
             + wob * 0.62 * math.sin(3.0 * a + 0.7 + seed)
             + wob * 0.34 * math.sin(5.0 * a + 2.1 + seed * 1.7)
             + wob * 0.20 * math.sin(8.0 * a + 4.0 + seed * 2.3))
        pts.append((cx + math.cos(a) * rx * r, cy + math.sin(a) * ry * r))
    return pts


def _paw_print(cv, x, y, s, ang, color, alpha):
    """A tiny paw print (one pad + four toes)."""
    ca = math.cos(ang)
    sa = math.sin(ang)

    def T(px, py):
        return (x + px * ca - py * sa, y + px * sa + py * ca)

    pad = []
    for i in range(32):
        a = TAU * i / 32
        pad.append(T(math.cos(a) * 15.0 * s, math.sin(a) * 11.0 * s + 5.0 * s))
    cv.poly(pad, color, alpha)
    for (tx, ty, trx, try_) in ((-16, -6, 5.2, 6.4), (-6, -15, 5.4, 7.0),
                                (6, -15, 5.4, 7.0), (16, -6, 5.2, 6.4)):
        c = T(tx * s, ty * s)
        cv.ellipse(c[0], c[1], trx * s, try_ * s, color, alpha)


def draw_coffee(cv, P):
    """The evidence: puddle, rivulets, droplets, paw print."""
    C = P["coffee"]
    CX, CY, RX, RY = 604.0, 808.0, 136.0, 66.0

    # soft dark halo under the puddle (wet rim / contact shadow)
    cv.glow(CX + 4, CY + 6, RX * 1.18, RY * 1.5, P["shadow"], strength=150, layers=22)
    # dark outline blob, then coffee body
    cv.poly(_blob_pts(CX, CY, RX * 1.04, RY * 1.06, 0.0), P["coffee_dark"])
    cv.poly(_blob_pts(CX - 1, CY - 1, RX, RY, 0.0), C)
    # depth inside the puddle: deeper in the middle, warmer where it thins out
    cv.glow(CX + 6, CY - 4, RX * 0.78, RY * 0.74, P["coffee_dark"], strength=120, layers=16)
    cv.poly(_blob_pts(CX - 22, CY + 12, RX * 0.60, RY * 0.50, 1.1), P["coffee_warm"], 150)
    cv.poly(_blob_pts(CX - 34, CY + 18, RX * 0.40, RY * 0.32, 2.0), P["coffee_light"], 95)
    # thin lighter meniscus line along the near edge
    men = [(CX + math.cos(a) * RX * 0.90, CY + math.sin(a) * RY * 0.86)
           for a in [0.18 + i * 0.10 for i in range(26)]]
    cv.thinline(men, P["coffee_light"], 80, 3.2)

    # tongue of coffee running from the mug mouth down into the puddle
    cv.stroke([(612, 792), (624, 772), (637, 754)], 54, P["coffee_dark"])
    cv.stroke([(612, 792), (624, 772), (637, 754)], 46, C)
    cv.stroke([(626, 780), (634, 764)], 10, P["coffee_light"], 120, spacing=4.0)

    # rivulet 1: sneaking toward the cat's paws (guilt!)
    riv1 = [(514, 820), (494, 833), (474, 845), (458, 858), (448, 870)]
    cv.taper(riv1, 21, 7, P["coffee_dark"])
    cv.taper([(p[0] - 1.5, p[1] - 1.0) for p in riv1], 15, 4, C)
    # a little droplet that has just separated from the rivulet's tip
    cv.ellipse(437, 880, 9.0, 6.2, P["coffee_dark"])
    cv.ellipse(436.4, 879.2, 7.2, 4.8, C)
    cv.ellipse(433.6, 877.4, 2.6, 1.6, P["coffee_gloss"], 150)

    # rivulet 2: running toward the near table edge (and off the frame)
    riv2 = [(682, 848), (702, 890), (716, 932), (723, 974), (719, 1010), (714, 1040)]
    cv.taper(riv2, 27, 22, P["coffee_dark"])
    cv.taper([(p[0] - 1.6, p[1] - 0.6) for p in riv2], 20, 16, C)
    cv.thinline([(690, 868), (705, 898), (716, 930)], P["coffee_light"], 100, 4.0)
    cv.thinline([(700, 905), (712, 940), (718, 975)], P["coffee_gloss"], 95, 4.0)
    # the pool where the rivulet leaves the frame at the bottom edge
    cv.ellipse(716, 1022, 33, 18, P["coffee_dark"])
    cv.ellipse(715, 1021, 28, 14.5, C)
    cv.ellipse(703, 1014, 11, 4.0, P["coffee_gloss"], 110)

    # side splashes / droplets resting on the table
    for (dx, dy, drx, dry) in ((828, 772, 15, 8), (858, 742, 9, 5),
                               (806, 738, 6, 4), (872, 790, 7, 4.2)):
        cv.ellipse(dx + 1.5, dy + 2.5, drx * 1.15, dry * 1.25, P["shadow"], 70)
        cv.ellipse(dx, dy, drx, dry, P["coffee_dark"])
        cv.ellipse(dx - 1, dy - 0.6, drx * 0.84, dry * 0.82, C)
        cv.ellipse(dx - drx * 0.28, dy - dry * 0.32, drx * 0.34, dry * 0.28,
                   P["coffee_gloss"], 160)

    # glossy highlights on the puddle
    for (gx, gy, grx, gry, ga) in ((566, 786, 36, 7.5, 135), (622, 806, 56, 9, 95),
                                   (556, 812, 20, 4.5, 95), (664, 780, 24, 5.5, 80),
                                   (600, 842, 34, 6, 75), (648, 838, 16, 4, 70)):
        cv.ellipse(gx, gy, grx, gry, P["coffee_gloss"], ga)

    # a paw print in the coffee, leading away to the left
    _paw_print(cv, 336, 872, 1.05, -0.32, P["coffee"], 160)
    _paw_print(cv, 258, 906, 1.0, -0.40, P["coffee"], 95)

    # droplets still in the air, kicked up by the spill (it JUST happened)
    for (dx, dy, r) in ((676, 646, 8.5), (708, 610, 6.0), (652, 604, 4.6),
                        (724, 636, 4.2)):
        cv.ellipse(dx, dy, r, r * 1.12, P["coffee_dark"])
        cv.ellipse(dx - 0.6, dy - 0.6, r * 0.82, r * 0.92, C)
        cv.ellipse(dx - r * 0.30, dy - r * 0.38, r * 0.32, r * 0.32,
                   P["coffee_gloss"], 215)


def draw_mug(cv, P, T):
    """Tipped cream mug with terracotta band, heart, handle and dark coffee."""
    body = P["mug"]
    body_d = P["mug_dark"]
    band = P["mug_band"]
    band_d = P["mug_band_dark"]

    # contact shadow on the table (drawn before the mug)
    cv.glow(724, 754, 152, 40, P["shadow"], strength=130, layers=22)
    cv.glow(660, 752, 84, 26, P["shadow"], strength=85, layers=18)

    # handle: a fat loop on the upper side of the lying mug
    arc = [(48 + 40 * math.cos(math.pi + (i / 24.0) * math.pi),
            -56 + 40 * math.sin(math.pi + (i / 24.0) * math.pi)) for i in range(25)]
    arc_w = T(arc)
    cv.stroke(arc_w, 34, darken(body, 0.72))
    cv.stroke(arc_w, 26, body)
    arc_hi = [(48 + 34 * math.cos(math.pi + (i / 16.0) * math.pi),
               -56 + 34 * math.sin(math.pi + (i / 16.0) * math.pi)) for i in range(17)]
    cv.stroke(T(arc_hi), 5, (255, 252, 244), 150)

    # body silhouette: outlined rounded rect in mug-local space
    cv.poly(T(rr_pts(-92, -66, 87, 66, 30, 14)), body_d)
    cv.poly(T(rr_pts(-88, -62, 83, 62, 27, 14)), body)

    # roundness shading on the body (soft glows)
    c1 = T([(18, 38)])[0]
    cv.glow(c1[0], c1[1], 96, 34, body_d, strength=100, layers=18)
    c2 = T([(8, -36)])[0]
    cv.glow(c2[0], c2[1], 104, 26, (255, 253, 246), strength=155, layers=16)

    # terracotta band + pinstripes near the base
    cv.poly(T(rr_pts(46, -66, 68, 66, 8, 6)), band_d)
    cv.poly(T(rr_pts(49, -62, 65, 62, 6, 6)), band)
    cv.poly(T([(36, -62), (40.5, -62), (40.5, 62), (36, 62)]), band, 150)
    cv.poly(T([(74, -60), (78.5, -60), (78.5, 60), (74, 60)]), band, 120)
    # soft sheen down the middle of the band
    cv.poly(T([(52, -58), (58, -58), (58, -14), (52, -12)]), (255, 214, 196), 70)

    # heart motif
    cv.poly(T(heart_pts(8, -2, 29)), band_d, 110)
    cv.poly(T(heart_pts(7, -4, 24)), band)
    hc = T([(0, -11)])[0]
    cv.ellipse(hc[0], hc[1], 4.6, 3.2, (255, 232, 216), 135)

    # rim + dark coffee at the open mouth (left end, tipped low)
    cv.poly(T(ellipse_pts(-89, 0, 23, 69, 0.0, 64)), body_d)
    cv.poly(T(ellipse_pts(-89, 0, 19.5, 65, 0.0, 64)), P["mug_rim"])
    cv.poly(T(ellipse_pts(-89, 0, 15, 58, 0.0, 64)), P["coffee_dark"])
    cv.poly(T(ellipse_pts(-88, 2, 13, 55, 0.0, 64)), P["coffee"])
    # coffee surface highlights inside the rim
    cv.poly(T(ellipse_pts(-86, 14, 5.5, 30, 0.0, 30)), P["coffee_gloss"], 95)
    cv.poly(T(ellipse_pts(-90, -20, 4.0, 15, 0.0, 24)), (255, 250, 242), 75)

    # rim lip highlight (upper arc)
    lip = [(math.cos(a) * 21.5 - 89, math.sin(a) * 67) for a in
           [math.pi * (1.06 + 0.46 * i / 12.0) for i in range(13)]]
    cv.stroke(T(lip), 4.5, (255, 253, 246), 160)

    # specular streaks on the mug body
    cv.thinline(T([(-58, -42), (-20, -50), (26, -48)]), (255, 255, 250), 155, 6.0)
    cv.thinline(T([(-52, -37), (-26, -43)]), (255, 255, 250), 110, 3.0)
    # faint reflected light along the bottom
    b1 = T([(10, 52)])[0]
    cv.glow(b1[0], b1[1], 84, 18, P["wood_back"], strength=80, layers=12)


def draw_steam(cv, P):
    """Faint steam wisps curling up from the spill (over table & mug)."""
    wisps = [
        (520, 760, 150, 0.85, 0.0),
        (574, 772, 200, 1.10, 1.3),
        (652, 768, 150, 0.95, 2.5),
    ]
    col = (255, 250, 240)
    for (x, y, h, amp, ph) in wisps:
        pts = []
        for i in range(16):
            t = i / 15.0
            pts.append((x + amp * 17.0 * math.sin(t * 5.4 + ph) * (0.30 + t),
                        y - h * t))
        cv.thinline(pts, col, 22, 13.0)
        cv.thinline(pts[3:], col, 26, 5.0)


def draw_cat_shadow(cv, P):
    """Soft contact shadow under the cat (ground layer, drawn before coffee/mug)."""
    cx = 398.0
    cv.glow(cx + 30, 792, 236, 48, P["shadow"], strength=170, layers=24)
    cv.glow(cx + 12, 788, 172, 30, P["shadow"], strength=95, layers=18)


def draw_cat(cv, P):
    """The (allegedly) innocent orange tabby."""
    C = P["cat"]
    CD = P["cat_dark"]
    CL = P["cat_light"]
    CREAM = P["cat_cream"]
    CREAM_D = P["cat_cream_dark"]
    CREAM_L = lighten(CREAM, 0.45)

    cx = 398.0
    stripe = darken(CD, 0.95)

    # ------------------------------------------------------------ tail (behind body base)
    tail = [(536, 676), (563, 710), (568, 744), (554, 776), (522, 795),
            (478, 802), (420, 803), (356, 797), (304, 784), (272, 760),
            (260, 730)]
    cv.stroke(tail, 42, CD, spacing=1.8)
    cv.stroke(tail, 35, C, spacing=1.8)
    # sun-kissed top edge of the tail
    cv.stroke([(p[0] - 1, p[1] - 9) for p in tail], 8, CL, 75, spacing=2.0)
    # tabby rings across the tail (clean quads, perpendicular to the path)
    tl = path_length(tail)
    for frac in (0.09, 0.20, 0.32, 0.45, 0.59, 0.73, 0.87):
        x, y, tx, ty = path_point(tail, tl * frac)
        cv.poly(quad_pts(x, y, tx, ty, 4.8, 15.5), stripe, 205)

    # ------------------------------------------------------------ body
    cv.ellipse(cx, 612, 158, 174, CD)                 # dark outline
    cv.ellipse(cx, 612, 152, 168, C)                  # body
    cv.ellipse(cx, 662, 170, 124, CD)                 # haunch outline
    cv.ellipse(cx, 660, 164, 118, C)                  # haunch fill
    cv.ellipse(cx, 646, 150, 110, C)

    # shading: right side in shade, left side sun-kissed
    cv.glow(cx + 100, 632, 98, 150, CD, strength=115, layers=22)
    cv.glow(cx + 64, 738, 112, 56, CD, strength=90, layers=18)
    cv.glow(cx - 88, 600, 86, 140, lighten(CL, 0.28), strength=115, layers=22)
    # warm bounce light from the tabletop on the lower-left
    cv.glow(cx - 90, 752, 70, 30, P["wood_hi"], strength=70, layers=14)

    # tabby stripes hugging both flanks (clean crescent bands, kept inside the fur)
    for (b0, b1, thick, rx_, ry_, al) in (
            (-0.52, -0.18, 12.0, 125.0, 135.0, 205),
            (-0.12, 0.22, 12.0, 125.0, 135.0, 200),
            (0.30, 0.56, 11.0, 122.0, 132.0, 185)):
        cv.poly(arc_band_pts(cx, 612, rx_, ry_, b0, b1, thick, 16), stripe, al)
        cv.poly(arc_band_pts(cx, 612, rx_, ry_, math.pi - b1, math.pi - b0,
                             thick, 16), stripe, al)

    # pale bib / chest
    cv.ellipse(cx, 580, 86, 102, CREAM_D)
    cv.ellipse(cx, 577, 80, 96, CREAM)
    cv.glow(cx - 22, 538, 46, 64, (255, 253, 245), strength=125, layers=16)

    # front legs, neatly together, coming down from the bib
    for sgn in (-1, 1):
        lx = cx + sgn * 26
        cv.stroke([(lx, 668), (lx, 744)], 58, CREAM_D, spacing=2.0)
        cv.stroke([(lx, 670), (lx, 744)], 52, CREAM, spacing=2.0)
        cv.glow(lx - 9, 704, 12, 26, (255, 253, 246), strength=110, layers=12)
    # soft crease between the two front legs, and a hint of shadow under the bib
    cv.thinline([(cx, 680), (cx, 744)], CREAM_D, 170, 3.2)
    cv.thinline([(cx - 32, 672), (cx, 679), (cx + 32, 672)], CREAM_D, 100, 4.0)

    # ------------------------------------------------------------ front paws
    for sgn in (-1, 1):
        px = cx + sgn * 26
        py = 752
        cv.ellipse(px, py, 34, 26, CREAM_D)
        cv.ellipse(px, py, 31, 23, CREAM_L)
        cv.glow(px - 8, py - 8, 20, 13, (255, 255, 250), strength=130, layers=12)
        # toe lines
        cv.thinline([(px - 9, py + 6), (px - 10, py + 19)], CREAM_D, 215, 2.8)
        cv.thinline([(px + 9, py + 6), (px + 10, py + 19)], CREAM_D, 215, 2.8)

    # the smoking gun: one tiny coffee drop on the right paw
    cv.ellipse(cx + 45, 741, 8.6, 10.0, P["coffee_dark"])
    cv.ellipse(cx + 44.3, 740.3, 6.9, 8.2, P["coffee"])
    cv.ellipse(cx + 41.4, 736.8, 2.6, 2.8, P["coffee_gloss"], 215)

    # ------------------------------------------------------------ ears (drooped back a touch)
    le_o = [(318, 284), (288, 190), (384, 232)]
    le_i = [(330, 268), (309, 210), (366, 240)]

    def mx(p):
        return (2 * cx - p[0], p[1])

    re_o = [mx(p) for p in le_o]
    re_i = [mx(p) for p in le_i]
    for ear_o, ear_i in ((le_o, le_i), (re_o, re_i)):
        cv.poly(ear_o, CD)
        cv.poly([(p[0], p[1] + 2.8) for p in ear_o], C)
        cv.poly(ear_i, P["pink_in"])
        cv.poly([(ear_i[0][0], ear_i[0][1]), (ear_i[1][0], ear_i[1][1]),
                 ((ear_i[1][0] + ear_i[2][0]) * 0.5,
                  (ear_i[1][1] + ear_i[2][1]) * 0.5 + 7)],
                P["pink_dark"], 120)
    # fur tufts at the ear bases
    cv.stroke([(302, 280), (324, 264), (346, 278)], 8, CREAM, 175, spacing=3.5)
    cv.stroke([mx((302, 280)), mx((324, 264)), mx((346, 278))], 8, CREAM, 155, spacing=3.5)

    # ------------------------------------------------------------ head
    hy = 354.0
    cv.ellipse(cx, hy, 127, 117, CD)                 # outline
    cv.ellipse(cx, hy, 121, 111, C)                  # head fill
    # wide soft cheeks (chubbier lower face)
    cv.ellipse(cx, hy + 22, 124, 90, C)
    # head shading
    cv.glow(cx + 82, hy + 30, 72, 84, CD, strength=78, layers=22)
    cv.glow(cx - 78, hy - 42, 70, 66, lighten(CL, 0.24), strength=105, layers=22)

    # forehead tabby "M"
    cv.stroke([(cx, 250), (cx, 287)], 11, stripe, 205, spacing=3.0)
    cv.stroke([(cx - 26, 254), (cx - 20, 289)], 10, stripe, 195, spacing=3.0)
    cv.stroke([(cx + 26, 254), (cx + 20, 289)], 10, stripe, 195, spacing=3.0)
    cv.stroke([(cx - 55, 262), (cx - 42, 287)], 8, stripe, 175, spacing=3.0)
    cv.stroke([(cx + 55, 262), (cx + 42, 287)], 8, stripe, 175, spacing=3.0)
    # cheek stripes
    for sgn in (-1, 1):
        cv.stroke([(cx + sgn * 106, 392), (cx + sgn * 84, 398)], 7, stripe, 150, spacing=3.0)
        cv.stroke([(cx + sgn * 108, 413), (cx + sgn * 86, 415)], 6, stripe, 125, spacing=3.0)

    # ------------------------------------------------------------ muzzle
    cv.ellipse(cx, hy + 56, 64, 44, CREAM)
    cv.ellipse(cx - 23, hy + 47, 33, 27, CREAM)
    cv.ellipse(cx + 23, hy + 47, 33, 27, CREAM)
    cv.ellipse(cx, hy + 44, 46, 27, lighten(CREAM, 0.40), 170)

    # ------------------------------------------------------------ eyes (HUGE, looking up)
    ex_off = 50.0
    ey = hy - 6.0
    for sgn in (-1, 1):
        ex = cx + sgn * ex_off
        # soft socket
        cv.ellipse(ex, ey + 2, 43, 48, darken(CD, 0.90), 92)
        # cream sclera
        cv.ellipse(ex, ey, 40, 46, P["eye_white"])
        # amber iris, then dark pupil pushed UP -> white crescent below = looking up
        py = ey - 7.5
        cv.ellipse(ex, py, 34.5, 39.5, P["iris"])
        cv.ellipse(ex, py, 31.5, 36.5, P["iris_hi"], 150)
        cv.ellipse(ex, py + 1, 27.0, 32.0, P["eye_core"])
        # deep centre of the pupil
        cv.ellipse(ex, py + 3, 22.5, 27.0, P["eye_deep"])
        # big glossy highlights
        cv.ellipse(ex - 11, py - 13, 12.0, 13.0, (255, 255, 255))
        cv.ellipse(ex + 11.5, py + 14, 5.4, 5.8, (255, 255, 255), 235)
        cv.ellipse(ex + 15, py - 12, 3.0, 3.0, (255, 255, 255), 185)
        # upper eyelid arc
        lid = []
        for i in range(11):
            a = math.pi * (1.05 + 0.90 * i / 10.0)
            lid.append((ex + math.cos(a) * 41.8, ey + math.sin(a) * 48.0))
        cv.thinline(lid, CD, 240, 4.6)

    # tiny raised brows -> "who, me?"
    for sgn in (-1, 1):
        bx = cx + sgn * 52
        pts = [(bx - sgn * 19, ey - 63), (bx, ey - 70), (bx + sgn * 19, ey - 65)]
        cv.thinline(pts, CD, 205, 6.0)
        cv.thinline([(p[0], p[1] - 1.3) for p in pts], lighten(CL, 0.2), 125, 2.2)

    # ------------------------------------------------------------ nose + mouth
    ny = hy + 33
    cv.poly([(cx - 17, ny - 8), (cx + 17, ny - 8), (cx, ny + 14)], P["nose_dark"])
    cv.poly([(cx - 13.5, ny - 5.5), (cx + 13.5, ny - 5.5), (cx, ny + 10)], P["nose"])
    cv.ellipse(cx - 4.5, ny - 2.6, 4.6, 2.6, (255, 232, 228), 190)
    # philtrum
    cv.thinline([(cx, ny + 11), (cx, ny + 19)], P["mouth"], 255, 3.2)
    # little "w" mouth
    for sgn in (-1, 1):
        pts = []
        for i in range(11):
            t = i / 10.0
            pts.append((cx + sgn * (2 + 21 * t),
                        ny + 19 + 9.5 * math.sin(t * math.pi * 0.5 * 1.15)))
        cv.thinline(pts, P["mouth"], 255, 3.4)

    # ------------------------------------------------------------ whiskers
    wcol = P["whisker"]
    for sgn in (-1, 1):
        base_x = cx + sgn * 36
        base_y = hy + 54
        for (dy, spread, curve) in ((-17, 136, -15), (-2, 146, -2), (15, 130, 13)):
            pts = []
            for i in range(10):
                t = i / 9.0
                pts.append((base_x + sgn * spread * t,
                            base_y + dy * t + curve * t * t
                            - 4.0 * math.sin(t * 3.1)))
            cv.thinline(pts, wcol, 228, 2.6)

    # ------------------------------------------------------------ cheek blush
    cv.glow(cx - 90, hy + 42, 30, 22, P["blush"], strength=95, layers=14)
    cv.glow(cx + 90, hy + 42, 30, 22, P["blush"], strength=95, layers=14)


def draw_finish(cv, P):
    """Only a gentle sun wash here; vignette + grade are applied in post."""
    cv.glow(110, 40, 560, 420, (255, 247, 228), strength=26, layers=30)


# ---------------------------------------------------------------- scene assembly

def make_palette():
    P = {}
    P["wall_top"] = hx("#FBF1E1")
    P["wall_bot"] = hx("#EFDAC0")

    P["wood_back"] = hx("#C18A52")
    P["wood_front"] = hx("#8F5B32")
    P["wood_seam"] = hx("#6E4424")
    P["wood_hi"] = hx("#DBA76E")

    P["shadow"] = hx("#573823")

    P["frame"] = hx("#B07C4C")
    P["frame_dark"] = hx("#7E5330")
    P["frame_hi"] = hx("#DAA974")
    P["paper"] = hx("#FBF4E6")
    P["sea"] = hx("#7FA6A8")
    P["fish"] = hx("#5F8E96")
    P["fish_belly"] = hx("#BFD8D4")
    P["fish_dark"] = hx("#3E6A74")
    P["ink"] = hx("#3D3A46")

    P["leaf"] = hx("#7E9B63")
    P["leaf_dark"] = hx("#5F7D4C")
    P["stem"] = hx("#6B8A54")
    P["pot"] = hx("#C4714A")
    P["pot_dark"] = hx("#8E4B2E")
    P["pot_hi"] = hx("#E09A6E")
    P["pot_rim"] = hx("#D9845A")

    P["coffee"] = hx("#5C3620")
    P["coffee_dark"] = hx("#33200F")
    P["coffee_warm"] = hx("#7A4A2A")
    P["coffee_light"] = hx("#8A5A36")
    P["coffee_gloss"] = hx("#DDBE9C")

    P["mug"] = hx("#F7ECD9")
    P["mug_dark"] = hx("#A98B6B")
    P["mug_rim"] = hx("#FDF7EC")
    P["mug_band"] = hx("#C4553A")
    P["mug_band_dark"] = hx("#8F3A27")

    P["cat"] = hx("#E8974A")
    P["cat_dark"] = hx("#B9631F")
    P["cat_light"] = hx("#F4B46C")
    P["cat_cream"] = hx("#F9E6C9")
    P["cat_cream_dark"] = hx("#D5A06C")
    P["pink_in"] = hx("#EFA6A0")
    P["pink_dark"] = hx("#D07F7C")
    P["nose"] = hx("#E58F8B")
    P["nose_dark"] = hx("#B55F5C")
    P["mouth"] = hx("#6E3B24")
    P["whisker"] = hx("#FCF2E0")
    P["blush"] = hx("#F08A7A")

    P["eye_white"] = hx("#FFFBF2")
    P["eye_dark"] = hx("#2A1A10")
    P["eye_core"] = hx("#1B100A")
    P["eye_deep"] = hx("#120A06")
    P["iris"] = hx("#B8742E")
    P["iris_hi"] = hx("#D9A050")
    return P


def build_scene(cv):
    P = make_palette()

    mcx, mcy, mang = 722.0, 702.0, -0.34

    def mug_T(pts):
        return rot_pts(pts, mcx, mcy, mang)

    draw_wall(cv, P)
    draw_frame_picture(cv, P)
    draw_table(cv, P)
    draw_cat_shadow(cv, P)
    draw_plant(cv, P)
    draw_coffee(cv, P)
    draw_mug(cv, P, mug_T)
    draw_cat(cv, P)
    draw_steam(cv, P)
    draw_finish(cv, P)


# ---------------------------------------------------------------- composite + PNG

def _smoothstep(e0, e1, x):
    t = (x - e0) / (e1 - e0)
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)


def downsample_rgb(cv, out_size):
    """Box-downsample the supersampled planes, then apply vignette + light."""
    w_ = cv.w
    h_ = cv.h
    step = max(1, w_ // out_size)
    hw = out_size

    # horizontal pass -> (out_size x h_) planes
    hR = bytearray(hw * h_)
    hG = bytearray(hw * h_)
    hB = bytearray(hw * h_)
    for ch, src in ((hR, cv.R), (hG, cv.G), (hB, cv.B)):
        for y in range(h_):
            row = src[y * w_:(y + 1) * w_]
            if step == 2:
                out = bytes((a + b) >> 1 for a, b in zip(row[0::2], row[1::2]))
            elif step == 1:
                out = bytes(row)
            else:
                out = bytes(sum(row[i::step]) // step for i in range(hw))
            o = y * hw
            ch[o:o + hw] = out

    # per-column squared distance from the vignette centre
    dx2 = [((ox - 512.0) / 700.0) ** 2 for ox in range(hw)]

    # vertical pass + grade + interleave
    raw = bytearray()
    for oy in range(out_size):
        y0 = oy * step
        rows = []
        for ch in (hR, hG, hB):
            if step == 1:
                acc = ch[y0 * hw:(y0 + 1) * hw]
            elif step == 2:
                r1 = ch[y0 * hw:(y0 + 1) * hw]
                r2 = ch[(y0 + 1) * hw:(y0 + 2) * hw]
                acc = bytes((a + b) >> 1 for a, b in zip(r1, r2))
            else:
                base = [0] * hw
                for k in range(step):
                    rk = ch[(y0 + k) * hw:(y0 + k + 1) * hw]
                    for i in range(hw):
                        base[i] += rk[i]
                acc = bytes(v // step for v in base)
            rows.append(acc)

        r0, g0, b0 = rows
        dyv = (oy - 505.0) / 700.0
        dy2 = dyv * dyv
        oy_l = 0.72 * oy
        rr = bytearray(hw)
        gg = bytearray(hw)
        bb = bytearray(hw)
        for ox in range(hw):
            # smooth elliptical vignette
            d = math.sqrt(dx2[ox] + dy2)
            v = _smoothstep(0.66, 1.22, d)
            f = 1.0 - 0.30 * v
            # warm window light from the upper-left
            l = 1.0 - (0.62 * ox + oy_l) / 1180.0
            if l < 0.0:
                l = 0.0
            sr = f * (1.0 + 0.085 * l)
            sg = f * (1.0 + 0.050 * l)
            sb = f * (1.0 + 0.005 * l)
            vr = int(r0[ox] * sr + 0.5)
            vg = int(g0[ox] * sg + 0.5)
            vb = int(b0[ox] * sb + 0.5)
            rr[ox] = 255 if vr > 255 else vr
            gg[ox] = 255 if vg > 255 else vg
            bb[ox] = 255 if vb > 255 else vb

        line = bytearray(hw * 3)
        line[0::3] = rr
        line[1::3] = gg
        line[2::3] = bb
        raw.append(0)              # PNG filter type 0 (None)
        raw += line
    return bytes(raw)


def write_png(path, width, height, raw_scanlines):
    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_scanlines, 9)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", idat)
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ---------------------------------------------------------------- main

def main():
    t0 = time.time()
    out_dir = (os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output").strip()
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "entry.png")

    cv = Canvas(W, H)
    build_scene(cv)
    t1 = time.time()

    raw = downsample_rgb(cv, OUT_SIZE)
    t2 = time.time()

    size = write_png(out_path, OUT_SIZE, OUT_SIZE, raw)
    t3 = time.time()

    print("render  : %.2fs" % (t1 - t0))
    print("compose : %.2fs" % (t2 - t1))
    print("encode  : %.2fs" % (t3 - t2))
    print("total   : %.2fs" % (t3 - t0))
    print("wrote   : %s" % out_path)
    print("size    : %d bytes (%.1f KiB)" % (size, size / 1024.0))
    if size > 1024 * 1024:
        raise SystemExit("ERROR: PNG exceeds 1 MiB")


if __name__ == "__main__":
    main()
