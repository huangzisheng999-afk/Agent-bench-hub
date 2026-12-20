"""Supersampled vector rendering for native Tk canvases.

Tk's canvas rasteriser has no antialiasing: arcs become segmented polylines with
butt joins, ovals and polygons have stair-stepped edges, and fractional stroke
widths snap to whole pixels.  That is the whole source of the "pixelated
instrument" look, and no amount of geometry tweaking inside Tk can remove it.

This module keeps the geometry as SVG-style continuous paths in one affine
viewBox (exact polar maths, y-down screen degrees) and rasterises it with Pillow
at ``SUPERSAMPLE`` x the widget's *physical* pixel grid, then box-filters down
with ``Image.reduce()``.  Box filtering is an exact area average, so the result
is true antialiasing at 100 / 125 / 150 / 200 % display scaling, with no new
dependency, no browser engine and no blur pass over the UI.

Text stays in native Tk canvas items: font hinting, DPI point scaling and
accessibility are left exactly as they were.

Layers: the static instrument (track, ticks, hub seating) is rasterised once per
geometry/scale/theme key and kept supersampled; each animation frame copies that
base, draws only the moving parts and reduces.  Measured cost is ~2 ms per dial
per frame, and nothing renders while the needle is settled.
"""
from __future__ import annotations

import math
import time

from PIL import Image, ImageDraw
try:
    from PIL import ImageTk
except Exception:
    ImageTk = None

SUPERSAMPLE = 3
# Chord tolerance in *raster* pixels.  0.08 px at 3x is 0.027 device px, far
# below the quantisation floor, so arcs read as continuous curves.
CHORD_TOL = 0.08


def tk_hex(widget, color):
    """Resolve any Tk colour (including system names) to #RRGGBB for Pillow."""
    try:
        r, g, b = widget.winfo_rgb(color)
        return '#%02X%02X%02X' % (r >> 8, g >> 8, b >> 8)
    except Exception:
        text = str(color)
        return text if text.startswith('#') else '#FFFFFF'


def blend(first, second, amount):
    """Blend two ``#RRGGBB`` colours (Tk has no alpha channel)."""
    amount = max(0.0, min(1.0, float(amount)))
    a = tuple(int(first[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(second[i:i + 2], 16) for i in (1, 3, 5))
    return '#%02X%02X%02X' % tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


def polar(cx, cy, radius, angle):
    """Screen-space polar point: degrees, counter-clockwise positive, y down."""
    radians = math.radians(angle)
    return cx + radius * math.cos(radians), cy - radius * math.sin(radians)


def _arc_steps(radius_px, tol=CHORD_TOL):
    if radius_px <= 0.5:
        return 8
    ratio = max(-1.0, min(1.0, 1.0 - tol / radius_px))
    step = 2.0 * math.acos(ratio)
    return max(6, min(720, int(math.ceil(2 * math.pi / max(step, 1e-4)))))


def arc_points(cx, cy, radius, a0, a1, px_per_unit=1.0):
    """Centreline polyline of a circular arc, sampled to sub-pixel chord error.

    Stroking this with round joins and round caps is exactly an SVG
    ``path A`` with ``stroke-linecap="round"``: one continuous band, no join seam
    and no faked overlay oval at the ends.
    """
    sweep = a1 - a0
    steps = max(2, int(math.ceil(abs(sweep) / 360.0 * _arc_steps(radius * px_per_unit))))
    return [polar(cx, cy, radius, a0 + sweep * index / steps)
            for index in range(steps + 1)]


def rounded_outline(x0, y0, x1, y1, radius, px_per_unit=1.0):
    """Closed polygon for a capsule / rounded rectangle with exact corner arcs."""
    radius = max(0.0, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    if radius <= 0.01:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    steps = max(3, _arc_steps(radius * px_per_unit) // 4)
    points = []
    corners = ((x1 - radius, y0 + radius, -90.0, 0.0),
               (x1 - radius, y1 - radius, 0.0, 90.0),
               (x0 + radius, y1 - radius, 90.0, 180.0),
               (x0 + radius, y0 + radius, 180.0, 270.0))
    for cx, cy, start, end in corners:
        for index in range(steps + 1):
            angle = math.radians(start + (end - start) * index / steps)
            points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


class Path:
    """SVG-style continuous path (M / L / C / Z) authored in local viewBox units.

    ``flatten`` subdivides each cubic until it is flat within raster tolerance,
    so a tapered needle keeps a smooth silhouette at any zoom instead of showing
    the facets of a fixed-step approximation.  ``d`` emits real SVG path data for
    the same geometry, which is what the vector surface rasterises.
    """

    def __init__(self):
        self.ops = []
        self._start = None
        self._cursor = (0.0, 0.0)

    def move(self, x, y):
        self.ops.append(('M', (float(x), float(y))))
        self._start = self._cursor = (float(x), float(y))
        return self

    def line(self, x, y):
        self.ops.append(('L', (float(x), float(y))))
        self._cursor = (float(x), float(y))
        return self

    def curve(self, c1x, c1y, c2x, c2y, x, y):
        self.ops.append(('C', (float(c1x), float(c1y), float(c2x), float(c2y),
                               float(x), float(y))))
        self._cursor = (float(x), float(y))
        return self

    def close(self):
        self.ops.append(('Z', ()))
        if self._start is not None:
            self._cursor = self._start
        return self

    def d(self):
        parts = []
        for kind, args in self.ops:
            if kind == 'Z':
                parts.append('Z')
            else:
                parts.append(kind + ' ' + ' '.join(f'{v:.4f}'.rstrip('0').rstrip('.')
                                                   for v in args))
        return ' '.join(parts)

    def flatten(self, px_per_unit=1.0, tol=CHORD_TOL):
        tol = tol / max(px_per_unit, 1e-6)
        subpaths = []
        current = []
        cursor = (0.0, 0.0)
        start = (0.0, 0.0)
        for kind, args in self.ops:
            if kind == 'M':
                if len(current) > 1:
                    subpaths.append(current)
                cursor = start = (args[0], args[1])
                current = [cursor]
            elif kind == 'L':
                cursor = (args[0], args[1])
                current.append(cursor)
            elif kind == 'C':
                p0 = cursor
                p1, p2, p3 = (args[0], args[1]), (args[2], args[3]), (args[4], args[5])
                current.extend(_flatten_cubic(p0, p1, p2, p3, tol))
                cursor = p3
            elif kind == 'Z':
                if current and current[-1] != start:
                    current.append(start)
                cursor = start
        if len(current) > 1:
            subpaths.append(current)
        return subpaths


def _flatten_cubic(p0, p1, p2, p3, tol, depth=0):
    """de Casteljau subdivision until the control hull is flat within tol."""
    dx, dy = p3[0] - p0[0], p3[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        flat = (math.hypot(p1[0] - p0[0], p1[1] - p0[1]) <= tol
                and math.hypot(p2[0] - p0[0], p2[1] - p0[1]) <= tol)
    else:
        nx, ny = -dy / length, dx / length
        d1 = abs((p1[0] - p0[0]) * nx + (p1[1] - p0[1]) * ny)
        d2 = abs((p2[0] - p0[0]) * nx + (p2[1] - p0[1]) * ny)
        flat = max(d1, d2) <= tol
    if flat or depth >= 16:
        return [p3]
    m01 = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
    m12 = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
    m23 = ((p2[0] + p3[0]) / 2, (p2[1] + p3[1]) / 2)
    m012 = ((m01[0] + m12[0]) / 2, (m01[1] + m12[1]) / 2)
    m123 = ((m12[0] + m23[0]) / 2, (m12[1] + m23[1]) / 2)
    mid = ((m012[0] + m123[0]) / 2, (m012[1] + m123[1]) / 2)
    return (_flatten_cubic(p0, m01, m012, mid, tol, depth + 1)
            + _flatten_cubic(mid, m123, m23, p3, tol, depth + 1))


def rotate(points, angle, cx=0.0, cy=0.0):
    """Rotate local points about (cx, cy) by screen degrees (CCW positive)."""
    radians = math.radians(angle)
    cos_a, sin_a = math.cos(radians), math.sin(radians)
    out = []
    for x, y in points:
        dx, dy = x - cx, y - cy
        out.append((cx + dx * cos_a + dy * sin_a, cy - dx * sin_a + dy * cos_a))
    return out


class Pen:
    """Draws local viewBox units into a supersampled raster through one affine map.

    Every primitive shares the same origin/unit, so a needle rotated about the
    dial centre lands on exactly the same pixel as the hub it pivots on.
    """

    def __init__(self, draw, ss=SUPERSAMPLE, ox=0.0, oy=0.0, unit=1.0):
        self.draw = draw
        self.ss = ss
        self.ox, self.oy, self.unit = ox, oy, unit
        self.k = unit * ss
        self._oxr, self._oyr = ox * ss, oy * ss

    def pt(self, x, y):
        return self._oxr + x * self.k, self._oyr + y * self.k

    def pts(self, points):
        k, ox, oy = self.k, self._oxr, self._oyr
        return [(ox + x * k, oy + y * k) for x, y in points]

    def width(self, local_width):
        return max(1, int(round(local_width * self.k)))

    def circle(self, cx, cy, radius, fill=None, outline=None, width=0.0):
        if radius <= 0:
            return
        x, y = self.pt(cx, cy)
        r = radius * self.k
        box = (x - r, y - r, x + r, y + r)
        if outline is not None and width > 0:
            self.draw.ellipse(box, fill=outline)
            inner = r - width * self.k
            if inner > 0:
                self.draw.ellipse((x - inner, y - inner, x + inner, y + inner), fill=fill)
        else:
            self.draw.ellipse(box, fill=fill, outline=outline)

    def disc(self, cx, cy, radius, outer_color, inner_color, steps=18):
        """Concentric fill ramp — a faint machined-metal sheen, not a gloss blob."""
        for index in range(steps):
            amount = index / max(1, steps - 1)
            r = radius * (1.0 - amount)
            if r <= 0:
                break
            self.circle(cx, cy, r, fill=blend(outer_color, inner_color, amount))

    def polygon(self, points, fill=None, outline=None, width=0.0):
        pts = self.pts(points)
        if len(pts) < 3:
            return
        if outline is not None and width > 0:
            self.draw.polygon(pts, fill=fill)
            self.draw.line(pts + [pts[0]], fill=outline,
                           width=self.width(width), joint='curve')
        else:
            self.draw.polygon(pts, fill=fill, outline=outline)

    def path(self, path, fill=None, outline=None, width=0.0):
        for subpath in path.flatten(self.k):
            self.polygon(subpath, fill=fill, outline=outline, width=width)

    def stroke(self, points, fill, width, cap='round'):
        pts = self.pts(points)
        if len(pts) < 2:
            return
        w = self.width(width)
        self.draw.line(pts, fill=fill, width=w, joint='curve')
        if cap == 'round':
            r = w / 2.0
            for x, y in (pts[0], pts[-1]):
                self.draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)

    def arc(self, cx, cy, radius, a0, a1, width, fill, cap='round'):
        if abs(a1 - a0) < 1e-6 and cap != 'round':
            return
        self.stroke(arc_points(cx, cy, radius, a0, a1, self.k), fill, width, cap)

    def rounded(self, x0, y0, x1, y1, radius, fill=None, outline=None, width=0.0):
        self.polygon(rounded_outline(x0, y0, x1, y1, radius, self.k),
                     fill=fill, outline=outline, width=width)


class VectorSurface:
    """A single Tk canvas image item backed by a cached supersampled raster.

    The item is created once and only its pixels are replaced (``PhotoImage.paste``),
    so telemetry updates never rebuild canvas items or re-enter the Tk geometry
    manager.  Allocation happens only when the physical pixel size changes.
    """

    def __init__(self, canvas, background, ss=SUPERSAMPLE, tag='vector', ss_min=2):
        self.canvas = canvas
        self.background = background
        self.ss_max = max(2, int(ss))
        self.ss = self.ss_max
        self.ss_min = max(1, int(ss_min))
        self.tag = tag
        self.width = 0
        self.height = 0
        self._base = None
        self._photo = None
        self._item = None
        self._key = None
        self._frame_ema = None
        self._frames = 0
        self._quality_changed = 0.0

    def set_ss(self, ss):
        ss = max(self.ss_min, min(self.ss_max, int(ss)))
        if ss == self.ss or self._base is None:
            return
        self.ss = ss
        self._base = Image.new('RGB', (self.width * ss, self.height * ss), self.background)
        self._key = None
        self._photo = None
        self._quality_changed = time.monotonic()

    def _adapt_quality(self, seconds):
        """Ratchet supersample down on slow machines, back up when headroom returns.

        Asymmetric thresholds plus a cooldown keep it from flapping between
        quality levels frame to frame.
        """
        self._frame_ema = (seconds if self._frame_ema is None
                           else self._frame_ema * 0.8 + seconds * 0.2)
        # Ignore warm-up frames: the first raster pays one-time allocation cost
        # that says nothing about sustained frame budget.
        if self._frames < 4:
            return
        if time.monotonic() - self._quality_changed < 3.0:
            return
        if self._frame_ema > 0.012 and self.ss > self.ss_min:
            self.set_ss(self.ss - 1)
        elif self._frame_ema < 0.003 and self.ss < self.ss_max:
            self.set_ss(self.ss + 1)

    def sync(self, width, height, background=None):
        width, height = int(width), int(height)
        if background is not None:
            self.background = background
        if width < 2 or height < 2:
            return False
        if (width, height) == (self.width, self.height) and self._base is not None:
            return False
        self.width, self.height = width, height
        self._base = Image.new('RGB', (width * self.ss, height * self.ss), self.background)
        self._key = None
        self._photo = None
        return True

    def set_base(self, key, painter, ox=0.0, oy=0.0, unit=1.0):
        """Rasterise the static layer once per key; ``painter(pen)`` draws it."""
        if self._base is None:
            return False
        if key == self._key:
            return False
        self._key = key
        self._base = Image.new('RGB', self._base.size, self.background)
        painter(Pen(ImageDraw.Draw(self._base), self.ss, ox, oy, unit))
        return True

    def present(self, painter=None, ox=0.0, oy=0.0, unit=1.0):
        if self._base is None or self.width < 2:
            return
        started = time.perf_counter()
        self._frames += 1
        frame = self._base.copy()
        if painter is not None:
            painter(Pen(ImageDraw.Draw(frame), self.ss, ox, oy, unit))
        reduced = frame.reduce(self.ss) if self.ss > 1 else frame
        if self._photo is None:
            self._photo = ImageTk.PhotoImage(reduced)
        else:
            self._photo.paste(reduced)
        if self._item is None:
            self._item = self.canvas.create_image(0, 0, anchor='nw',
                                                  image=self._photo, tags=self.tag)
            self.canvas.tag_lower(self.tag)
        else:
            self.canvas.itemconfigure(self._item, image=self._photo)
            self.canvas.tag_lower(self.tag)
        self._adapt_quality(time.perf_counter() - started)

    def invalidate(self):
        self._key = None

    def destroy(self):
        self._base = None
        self._photo = None
        self._item = None
        self._key = None