"""Supersampled precision surfaces and instruments for Canvas scenes.

Tk's canvas rasteriser has no antialiasing, so ``create_arc`` ends are blunt,
``create_polygon(smooth=True)`` corners wobble, and a 2px needle snaps to whole
pixels.  Everything an instrument needs -- card material, capsule chips, dial
arcs, ticks, tapered needles and the hub -- is drawn here with Pillow at
``SS`` x the device pixel grid and box-filtered down, which is exact area
antialiasing at 100/125/150/200 % scaling.

Text stays a native Tk canvas item: hinting, point-to-pixel scaling and
accessibility remain Tk's job, so numerals stay crisp at every DPI.
"""
from __future__ import annotations

import math
import time

import tkinter as tk
from PIL import Image, ImageDraw, ImageTk

import ui_cloudy as cloudy
from ui_gauge_weather import (CLEAR_DAY, SUN_ACCENT, SUN_PERIOD,
                              SUN_PHASE_OFFSET_RING, SUN_STEPS,
                              paint_clear_day, shade_progress, transition_start)
import ui_rainy as rainy
import ui_snowy as snowy
import ui_demo_style as demo_style
from ui_theme import (GAUGE, GAUGE_MINOR_STEPS, GAUGE_RING_START,
                      GAUGE_RING_SWEEP, GAUGE_SPRING, GAUGE_START, GAUGE_SWEEP,
                      GAUGE_STROKE_RATIO, MONITOR, TYPE_AUX, TYPE_BODY,
                      TYPE_METRIC, TYPE_METRIC_EMPTY)
from ui_vector import blend, polar

SS = 3                 # supersample factor for instruments
SS_SURFACE = 4         # card/pill material: 4x box-filtered for crisp 1px borders
# No process-wide cache: callers own their PhotoImages for exactly as long as
# their canvas items exist.  A global dict keyed by pixel size would keep every
# intermediate width of a window drag alive.


def _rgba(color, alpha=255):
    text = str(color or '#000000').lstrip('#')
    if len(text) != 6:
        return (0, 0, 0, alpha)
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4)) + (alpha,)


def _aa_photo(width, height, painter, ss=4):
    """Rasterise transparent RGBA vector art at ``ss``x and box-filter down."""
    w = max(2, int(round(width)))
    h = max(2, int(round(height)))
    image = Image.new('RGBA', (w * ss, h * ss), (0, 0, 0, 0))
    painter(ImageDraw.Draw(image), w * ss, h * ss, ss)
    reduced = image.reduce(ss) if ss > 1 else image
    return ImageTk.PhotoImage(reduced)


def _stroke_aa(draw, pts, color, width, ss, closed=False):
    """Smooth polyline with round caps and joints on a supersampled RGBA canvas."""
    scaled = [(x * ss, y * ss) for x, y in pts]
    if closed and len(scaled) > 1 and scaled[0] != scaled[-1]:
        scaled.append(scaled[0])
    w = max(1, int(round(width * ss)))
    rgba = _rgba(color)
    draw.line(scaled, fill=rgba, width=w, joint='curve')
    r = w / 2.0
    for x, y in scaled:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=rgba)


# --------------------------------------------------------------------- surfaces
def surface_photo(width, height, radius, fill, border, background,
                  shadow=None, dy=2, ss=SS_SURFACE):
    """One antialiased rounded surface with a hairline border and soft lift.

    The result is a Tk image cached by geometry and colour, so a telemetry
    refresh re-uses the same pixels instead of re-rasterising twenty cards.
    """
    width = max(2, int(round(width)))
    height = max(2, int(round(height)))
    radius = max(0, min(float(radius), width / 2.0, height / 2.0))
    image = Image.new('RGB', (width * ss, height * ss), background)
    draw = ImageDraw.Draw(image)
    x0, y0 = 0, 0
    x1, y1 = width * ss - 1, height * ss - 1
    r = radius * ss
    if shadow:
        # Two offset plates: a wide, very faint lift and a tighter seat.  Both
        # are solid colours blended toward the background -- a real blur would
        # cost more than the card itself and read as haze at this scale.
        draw.rounded_rectangle(
            [x0 + ss, y0 + (dy + 1) * ss, x1 - ss, y1 + (dy + 1) * ss],
            radius=r, fill=blend(background, shadow, 0.35))
        draw.rounded_rectangle(
            [x0 + ss * 0.5, y0 + dy * ss, x1 - ss * 0.5, y1 + dy * ss],
            radius=r, fill=blend(background, shadow, 0.72))
    line = max(1, int(round(ss)))
    draw.rounded_rectangle([x0, y0, x1, y1], radius=r, fill=fill,
                           outline=border, width=line)
    reduced = image.reduce(ss) if ss > 1 else image
    return ImageTk.PhotoImage(reduced)


def card_photo(width, height, radius=12, fill=None, border=None,
               background=None, shadow=True):
    palette = MONITOR
    return surface_photo(width, height, radius,
                         fill or palette['panel'],
                         border or palette['border'],
                         background or palette['bg'],
                         palette['shadow'] if shadow else None, dy=2)


def pill_photo(width, height, fill, border=None, background=None):
    return surface_photo(width, height, height / 2.0, fill,
                         border or fill, background or MONITOR['panel'])


def capsule_photo(width, height, fill, ss=4):
    """Transparent-corner 4x supersampled capsule fill for progress bars."""
    w = max(2, int(round(width)))
    h = max(2, int(round(height)))

    def paint(draw, pw, ph, s):
        draw.rounded_rectangle([0, 0, pw - 1, ph - 1],
                               radius=ph / 2.0, fill=_rgba(fill))

    return _aa_photo(w, h, paint, ss=ss)


def dot_photo(diameter, fill, ring=None, ss=4):
    """Crisp circular status dot rendered at ``ss``x RGBA supersampling."""
    d = max(5.0, float(diameter))
    box = max(6, int(math.ceil(d)) + 2)

    def paint(draw, w, h, s):
        cx, cy = w / 2.0, h / 2.0
        r = (d / 2.0) * s
        if ring:
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_rgba(ring))
            r = max(1.0, r - 1.0 * s)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_rgba(fill))

    return _aa_photo(box, box, paint, ss=ss)


def spinner_photo(size, color, track_color=None, phase=0, steps=8, ss=4):
    """Crisp 4x supersampled spinner arc at discrete rotation ``phase``."""
    box = max(12, int(round(size)))
    steps = max(4, int(steps))
    start_deg = (int(phase) % steps) * (360.0 / steps)

    def paint(draw, w, h, s):
        cx, cy = w / 2.0 / s, h / 2.0 / s
        radius = max(3.5, box * 0.34)
        lw = max(1.3, box * 0.115)
        if track_color:
            track_pts = [polar(cx, cy, radius, i * 360.0 / 24.0) for i in range(25)]
            _stroke_aa(draw, track_pts, track_color, lw, s)
        arc_pts = [polar(cx, cy, radius, start_deg + 240.0 * i / 18.0) for i in range(19)]
        _stroke_aa(draw, arc_pts, color, lw, s)

    return _aa_photo(box, box, paint, ss=ss)


def outline_photo(width, height, radius, color, width_px=1.25, ss=4):
    """Transparent-interior 4x supersampled rounded border for crisp card hover."""
    w = max(4, int(round(width)))
    h = max(4, int(round(height)))
    r = max(0.0, min(float(radius), w / 2.0, h / 2.0))

    def paint(draw, pw, ph, s):
        inset = max(1, int(round(s * 0.5)))
        lw = max(1, int(round(width_px * s)))
        draw.rounded_rectangle(
            [inset, inset, pw - 1 - inset, ph - 1 - inset],
            radius=r * s, outline=_rgba(color), width=lw)

    return _aa_photo(w, h, paint, ss=ss)


def downsample_series(points, max_points=48):
    """Time-ordered bucket downsampling that preserves endpoints and local extrema."""
    clean = sorted(
        ((float(t), float(v)) for t, v in (points or [])
         if isinstance(t, (int, float)) and isinstance(v, (int, float))
         and math.isfinite(t) and math.isfinite(v)),
        key=lambda pair: pair[0],
    )
    n = len(clean)
    if n <= max_points or max_points < 4:
        return clean
    first, last = clean[0], clean[-1]
    inner = clean[1:-1]
    buckets = max(1, (max_points - 2) // 2)
    step = len(inner) / buckets
    out = [first]
    for b in range(buckets):
        lo_i = int(math.floor(b * step))
        hi_i = max(lo_i + 1, int(math.floor((b + 1) * step)))
        chunk = inner[lo_i:hi_i]
        if not chunk:
            continue
        mn = min(chunk, key=lambda p: p[1])
        mx = max(chunk, key=lambda p: p[1])
        if mn is mx:
            out.append(mn)
        elif mn[0] <= mx[0]:
            out.extend((mn, mx))
        else:
            out.extend((mx, mn))
    out.append(last)
    return out


def _catmull_rom(pts, samples=4):
    if len(pts) < 3:
        return list(pts)
    out = [pts[0]]
    for idx in range(len(pts) - 1):
        p0 = pts[idx - 1] if idx else pts[idx]
        p1, p2 = pts[idx], pts[idx + 1]
        p3 = pts[idx + 2] if idx + 2 < len(pts) else pts[idx + 1]
        for step in range(1, samples + 1):
            t = step / samples
            t2, t3 = t * t, t * t * t
            x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t
                       + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
            y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t
                       + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            out.append((x, y))
    return out


def sparkline_photo(width, height, points, line_color, fill_color=None, *,
                    ss=4, line_width=1.45, threshold=None, threshold_color=None,
                    show_dot=True, value_bounds=None):
    """4x supersampled RGBA area sparkline with optional threshold reference line."""
    w = max(8, int(round(width)))
    h = max(8, int(round(height)))
    if not points:
        return None
    times = [p[0] for p in points]
    values = [p[1] for p in points]
    t0, t1 = min(times), max(times)
    if value_bounds is not None:
        lo, hi = float(value_bounds[0]), float(value_bounds[1])
    else:
        lo, hi = min(values), max(values)
    if threshold is not None:
        lo = min(lo, float(threshold))
        hi = max(hi, float(threshold))
    span_t = max(1e-9, t1 - t0)
    flat = hi <= lo
    pad_x = 3.0
    pad_y = 3.0

    def map_pt(t, v):
        px = (w - pad_x if len(points) == 1
              else pad_x + (t - t0) / span_t * max(1.0, w - 2 * pad_x))
        py = (h / 2.0 if flat
              else pad_y + (hi - v) / (hi - lo) * max(1.0, h - 2 * pad_y))
        return (px, py)

    mapped = [map_pt(t, v) for t, v in points]

    def paint(draw, pw, ph, s):
        if threshold is not None and threshold_color and not flat:
            ty = (pad_y + (hi - float(threshold)) / (hi - lo) * max(1.0, h - 2 * pad_y)) * s
            dash_rgba = _rgba(threshold_color, 130)
            dash = max(3, int(round(3.5 * s)))
            gap = max(2, int(round(3.0 * s)))
            x_cur = int(round(pad_x * s))
            x_end = int(round((w - pad_x) * s))
            while x_cur < x_end:
                draw.line([(x_cur, ty), (min(x_end, x_cur + dash), ty)],
                          fill=dash_rgba, width=max(1, int(round(0.85 * s))))
                x_cur += dash + gap
        if len(mapped) >= 2:
            curve = [(min(w - 1.0, max(1.0, px)), min(h - 2.0, max(2.0, py)))
                     for px, py in _catmull_rom(mapped, samples=4)]
            if fill_color:
                poly = [(px * s, py * s) for px, py in curve] + [
                    (curve[-1][0] * s, (h - 1.0) * s),
                    (curve[0][0] * s, (h - 1.0) * s),
                ]
                draw.polygon(poly, fill=_rgba(fill_color, 155))
            _stroke_aa(draw, curve, line_color, line_width, s, closed=False)
        if show_dot:
            cx, cy = mapped[-1]
            r = max(1.8, line_width * 1.45) * s
            draw.ellipse((cx * s - r, cy * s - r, cx * s + r, cy * s + r),
                         fill=_rgba(line_color))

    return _aa_photo(w, h, paint, ss=ss)


def diamond_photo(size, fill='', outline=None, width=1.4, ss=4):
    """Crisp 45-degree diamond icon for the Auto source chip."""
    box = max(8, int(round(size)))

    def paint(draw, w, h, s):
        cx, cy = w / 2.0, h / 2.0
        r = max(2.0, (box * 0.40) * s)
        pts = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
        if fill:
            draw.polygon(pts, fill=_rgba(fill))
        if outline:
            _stroke_aa(draw, [(p[0] / s, p[1] / s) for p in pts],
                       outline, width, s, closed=True)

    return _aa_photo(box, box, paint, ss=ss)


def layers_icon_photo(size, color, ss=4):
    """Crisp three-layer stack icon for the Data Source bar."""
    box = max(12, int(round(size)))

    def paint(draw, _w, _h, s):
        k = box / 16.0
        w = max(1.25, 1.45 * k)
        _stroke_aa(draw, [(8 * k, 1.8 * k), (14.2 * k, 5.0 * k),
                          (8 * k, 8.2 * k), (1.8 * k, 5.0 * k)],
                   color, w, s, closed=True)
        for dy in (3.5, 7.0):
            _stroke_aa(draw, [(1.8 * k, (5.0 + dy) * k),
                              (8 * k, (8.2 + dy) * k),
                              (14.2 * k, (5.0 + dy) * k)],
                       color, w, s, closed=False)

    return _aa_photo(box, box, paint, ss=ss)


def chevron_photo(size, color, direction='down', ss=4):
    """Crisp rounded-cap chevron glyph."""
    box = max(8, int(round(size)))

    def paint(draw, _w, _h, s):
        k = box / 10.0
        w = max(1.25, 1.45 * k)
        pts = ([(1.8 * k, 3.2 * k), (5.0 * k, 6.8 * k), (8.2 * k, 3.2 * k)]
               if direction == 'down' else
               [(3.2 * k, 1.8 * k), (6.8 * k, 5.0 * k), (3.2 * k, 8.2 * k)])
        _stroke_aa(draw, pts, color, w, s, closed=False)

    return _aa_photo(box, box, paint, ss=ss)


def ui_icon_photo(name, size, color, ss=4):
    """Crisp 4x supersampled UI icon for sidebar navigation and overview cards."""
    box = max(12, int(round(size)))

    def paint(draw, _w, _h, s):
        u = box / 20.0
        lw = max(1.3, 1.55 * u)
        rgba = _rgba(color)

        def line(pts, closed=False):
            pairs = [(pts[i] * u, pts[i + 1] * u) for i in range(0, len(pts), 2)]
            _stroke_aa(draw, pairs, color, lw, s, closed=closed)

        def oval(x0, y0, x1, y1, filled=False):
            rect = (x0 * u * s, y0 * u * s, x1 * u * s, y1 * u * s)
            if filled:
                draw.ellipse(rect, fill=rgba)
            else:
                draw.ellipse(rect, outline=rgba, width=max(1, int(round(lw * s))))

        if name == 'gauge':
            pts = [polar(10 * u, 10.5 * u, 7.2 * u, 210 - 240 * i / 36.0)
                   for i in range(37)]
            _stroke_aa(draw, pts, color, lw, s)
            line((10, 10.5, 14.5, 5.5))
            oval(8.4, 8.9, 11.6, 12.1, filled=True)
        elif name == 'desktop':
            line((2.5, 4.5, 17.5, 4.5, 17.5, 14.5, 2.5, 14.5), closed=True)
            line((10, 14.5, 10, 17.5))
            line((6.5, 17.5, 13.5, 17.5))
            line((11.5, 7.5, 7.5, 9.5, 11.5, 11.5), closed=True)
        elif name == 'network':
            line((5.6, 7.6, 9.0, 13.4))
            line((14.4, 7.6, 11.0, 13.4))
            line((6.5, 5.8, 13.5, 5.8))
            for cx, cy in ((4.2, 5.8), (15.8, 5.8), (10.0, 15.2)):
                draw.ellipse(((cx - 2.4) * u * s, (cy - 2.4) * u * s,
                              (cx + 2.4) * u * s, (cy + 2.4) * u * s),
                             fill=_rgba('#000000', 0), outline=rgba,
                             width=max(1, int(round(lw * s))))
        elif name == 'chip':
            line((4.5, 4.5, 15.5, 4.5, 15.5, 15.5, 4.5, 15.5), closed=True)
            for offset in (7, 10, 13):
                line((2.0, offset, 4.5, offset))
                line((15.5, offset, 18.0, offset))
            line((8.0, 8.0, 12.0, 8.0, 12.0, 12.0, 8.0, 12.0), closed=True)
        elif name == 'time':
            oval(2.5, 2.5, 17.5, 17.5)
            line((10, 5.5, 10, 10, 13.2, 12))
        elif name == 'speed':
            line((2, 11, 6, 11, 9, 5, 12, 15, 15, 9, 18, 9))
        elif name == 'tools':
            line((6, 6, 14, 6, 14, 14, 6, 14), closed=True)
            for seg in ((8, 2, 8, 6), (12, 2, 12, 6), (8, 14, 8, 18),
                        (12, 14, 12, 18), (2, 8, 6, 8), (2, 12, 6, 12),
                        (14, 8, 18, 8), (14, 12, 18, 12)):
                line(seg)
        elif name == 'health':
            line((10, 2.2, 16.8, 5, 16.8, 9.5, 15.8, 13.2, 13, 16,
                  10, 17.8, 7, 16, 4.2, 13.2, 3.2, 9.5, 3.2, 5), closed=True)
            line((7.0, 10.2, 9.2, 12.4, 13.2, 8.0))
        elif name == 'tasks':
            line((7, 4, 3.5, 4, 3.5, 17.5, 16.5, 17.5, 16.5, 4, 13, 4))
            line((7, 2.2, 13, 2.2, 13, 5.8, 7, 5.8), closed=True)
            line((7, 10, 13, 10))
            line((7, 14, 11, 14))
        elif name == 'search':
            oval(3, 3, 13.5, 13.5)
            line((12.2, 12.2, 17.0, 17.0))
        elif name == 'refresh':
            pts = [polar(10 * u, 10 * u, 6.5 * u, 30 + 285 * i / 36.0)
                   for i in range(37)]
            _stroke_aa(draw, pts, color, lw, s)
            line((16.5, 9, 17, 4, 13, 6))
        elif name == 'palette':
            oval(2.4, 2.4, 17.6, 17.6)
            for cx, cy in ((7.0, 7.2), (10.5, 5.8), (13.6, 8.0)):
                oval(cx - 1.25, cy - 1.25, cx + 1.25, cy + 1.25, filled=True)
            oval(7.2, 11.4, 12.2, 14.8)
        elif name == 'sun':
            oval(6.2, 6.2, 13.8, 13.8)
            for deg in range(0, 360, 45):
                x0, y0 = polar(10.0, 10.0, 5.4, deg)
                x1, y1 = polar(10.0, 10.0, 7.8, deg)
                line((x0, y0, x1, y1))
        elif name == 'cloud':
            line((5.2, 14.6, 15.0, 14.6, 16.8, 13.2, 16.8, 11.2,
                  15.0, 9.8, 14.2, 7.2, 11.4, 6.0, 8.6, 7.0,
                  7.4, 9.2, 4.8, 9.6, 3.4, 11.4, 3.8, 13.6), closed=True)
        elif name == 'rain':
            line((5.4, 11.8, 14.8, 11.8, 16.4, 10.4, 16.2, 8.6,
                  14.4, 7.5, 13.4, 5.4, 10.6, 4.6, 8.0, 5.8,
                  6.8, 7.6, 4.6, 8.0, 3.8, 9.8), closed=True)
            for rx in (6.8, 10.2, 13.6):
                line((rx, 13.6, rx - 1.3, 16.8))
        elif name == 'snow':
            for deg in (0, 60, 120):
                x0, y0 = polar(10.0, 10.0, 7.2, deg)
                x1, y1 = polar(10.0, 10.0, 7.2, deg + 180)
                line((x0, y0, x1, y1))
            oval(8.2, 8.2, 11.8, 11.8)
        elif name == 'leaf':
            line((4.2, 15.8, 6.2, 9.2, 11.2, 5.2, 16.2, 4.2,
                  15.2, 9.4, 11.2, 14.2, 4.2, 15.8), closed=True)
            line((4.2, 15.8, 12.6, 7.8))
        elif name == 'pin':
            pts = [polar(10.0 * u, 8.2 * u, 4.6 * u, 215 - 250 * i / 20.0)
                   for i in range(21)]
            pts.append((10.0 * u, 17.4 * u))
            _stroke_aa(draw, pts, color, lw, s, closed=True)
            oval(8.2, 6.4, 11.8, 10.0, filled=True)

    return _aa_photo(box, box, paint, ss=ss)


# ---------------------------------------------------------------------- dials
class Dial:
    """A precision dial or capacity ring with one shared visual grammar.

    Both modes share a stroke weight, tick rail and readout hierarchy.
    The dial adds a tapered needle; the ring
    leaves the centre open for the percentage.  The static track and ticks
    are rasterised once per size and scale; each animation frame copies that
    base and paints the progress, needle and logo before pasting the
    reduced bitmap into one persistent PhotoImage.  The needle follows a
    critically damped spring, so samples glide into place while the readout
    always shows the real value.
    """

    START = GAUGE_START    # dial: lower-left, screen degrees (CCW positive)
    SWEEP = -GAUGE_SWEEP   # dial: clockwise to lower-right
    sun_beam_dense = False
    demo_side = None

    def __init__(self, canvas, font_for, palette=None, ss=SS, *,
                 reduced_motion=False, weather=None):
        self.canvas = canvas
        self.font_for = font_for
        self.palette = palette or MONITOR
        self.ss = ss
        self._reduced_motion = reduced_motion
        self.weather = weather
        self.cloud_variant = cloudy.DEFAULT_VARIANT
        self._cloud_phase = 0
        self._cloud_elapsed = 0.0
        self._cloud_last_frame = None
        self._rain_phase = 0
        self._rain_elapsed = 0.0
        self._rain_last_frame = None
        self._snow_seed = 0
        self._snow_state = None
        self._snow_last_frame = None
        self._snow_phase = 0.0
        self._sun_phase = 0
        self._sun_phase_offset = 0
        self._sun_elapsed = 0.0
        self._sun_last_frame = None
        self.size = 0
        self.logical_size = 0.0
        self.detail_scale = 1.0
        self.mode = 'dial'
        self.start = GAUGE_START
        self.sweep = -GAUGE_SWEEP
        self.color = self.palette['gauge_primary']
        self.maximum = 1.0
        self.value = None
        self.available = False
        self._shown = 0.0
        self._velocity = 0.0
        self._target = 0.0
        self._base = None
        self._photo = None
        self._item = None
        self._texts = {}
        self._geom_key = None
        self._settled = True
        self._last_frame = 0.0
        self._pending = True

    # -- geometry ---------------------------------------------------------
    def _demo_ink(self, role, default, key='color'):
        return demo_style.value(self.demo_side, role, key, default)

    def _geometry(self, size):
        # Padding and stroke details are logical; ``detail_scale`` converts
        # them to the physical raster grid at 125/150/200 % scaling.
        ds = self.detail_scale
        pad = (max(15.0, (size / ds) * (17.0 / 272.0))
               if self.weather in (CLEAR_DAY, cloudy.CLOUDY, rainy.RAINY)
               else max(20.0, (size / ds) * (20.0 / 272.0))
               if self.weather == snowy.SNOWY else 3.0) * ds
        radius = size / 2.0 - pad
        stroke = max(6.2 * ds, size * GAUGE_STROKE_RATIO)
        reference = 272 * GAUGE_STROKE_RATIO
        stroke *= self._demo_ink('progress', reference, 'width') / reference
        return radius, stroke

    def _rim_geometry(self, track_r, stroke):
        ds = self.detail_scale
        return track_r - stroke / 2.0 - 1.1 * ds, 1.0 * ds

    def _rim(self, draw, cx, cy, track_r, stroke, color, *, cap):
        outer, width = self._rim_geometry(track_r, stroke)
        self._arc(draw, cx, cy, outer, self.start, self.start + self.sweep,
                  width, color, cap=cap)

    def configure(self, size, mode='dial', color=None, maximum=None,
                  logical_size=None, detail_scale=1.0):
        size = max(96, int(round(size)))
        detail_scale = max(0.1, float(detail_scale))
        if logical_size is None:
            logical_size = size / detail_scale
        logical_size = float(logical_size)
        key = (size, mode, color, round(float(maximum or 1), 6), self.weather,
               round(logical_size, 3), round(detail_scale, 4))
        if key == self._geom_key:
            return False
        first_or_mode_changed = self._geom_key is None or mode != self.mode
        size_changed = size != self.size
        self.size = size
        self.logical_size = logical_size
        self.detail_scale = detail_scale
        self.mode = mode
        ring = mode == 'ring'
        offset = SUN_PHASE_OFFSET_RING if ring else 0
        self._sun_phase_offset = offset
        if first_or_mode_changed:
            self._sun_phase = offset
        self.start = GAUGE_RING_START if ring else GAUGE_START
        self.sweep = -(GAUGE_RING_SWEEP if ring else GAUGE_SWEEP)
        if self.weather == snowy.SNOWY:
            if self._snow_state is not None:
                snowy.reconfigure_snow_arc(self._snow_state, self.start, self.sweep)
        elif self._snow_state is not None:
            self._snow_state = None
        self._geom_key = key
        self.color = color or self.palette['gauge_primary']
        self.maximum = max(1e-9, float(maximum or 1))
        self._base = None
        if size_changed:
            self._photo = None
        self._settled = False
        self._pending = True
        return True

    def _draw_ticks(self, draw, cx, cy, track_r, stroke):
        ds = self.detail_scale
        ring = self.mode == 'ring'
        steps = GAUGE_MINOR_STEPS
        tick_out = track_r - stroke / 2.0 - (4.0 if ring else 5.5) * ds
        for index in range(steps + 1):
            angle = self.start + self.sweep * index / float(steps)
            major = index % max(1, steps // 4) == 0
            self._tick(draw, cx, cy, tick_out,
                       ((5.2 if major else 2.8) if ring
                        else (8.6 if major else 4.0)) * ds,
                       angle,
                       (1.35 if major else 0.85) * ds,
                       self._demo_ink('major' if major else 'minor',
                                      GAUGE['tick_major' if major else 'tick_minor']))

    def _build_base(self):
        size, ss = self.size, self.ss
        radius, stroke = self._geometry(size)
        cx = cy = size / 2.0
        palette = self.palette
        image = Image.new('RGB', (size * ss, size * ss),
                          self._demo_ink('card', palette['panel']))
        draw = ImageDraw.Draw(image)
        track_r = radius - stroke / 2.0
        track_ink = self._demo_ink('track', GAUGE['track'])
        rim_ink = self._demo_ink('rim', GAUGE['track_rim'])
        self._arc(draw, cx, cy, track_r, self.start, self.start + self.sweep,
                  stroke, track_ink, cap=True)
        if self.weather == snowy.SNOWY:
            snowy.paint_snow_track_frost(
                image, (cx, cy), track_r, stroke, self.start, self.sweep,
                track_ink, rim_ink, ss, self.detail_scale)
            draw = ImageDraw.Draw(image)
        else:
            # Same neutral static seat as the version before the gold rim.
            self._rim(draw, cx, cy, track_r, stroke, rim_ink, cap=True)
        # The same 45-stop tick rail on both instruments.  The speed dial
        # needs the longer rail for legibility; the ring keeps a shorter, very
        # quiet rail so its 13 % arc never looks bare beside the dial.
        self._draw_ticks(draw, cx, cy, track_r, stroke)
        self._base = image

    def _arc(self, draw, cx, cy, radius, start, end, width, color,
             cap=True, cap_end=None):
        ss = self.ss
        box = ((cx - radius) * ss, (cy - radius) * ss,
               (cx + radius) * ss, (cy + radius) * ss)
        if abs(end - start) < 1e-4:
            return
        draw.arc(box, start=-start, end=-end, fill=color,
                 width=max(1, int(round(width * ss))))
        end_cap = cap if cap_end is None else cap_end
        if not cap and not end_cap:
            return
        r = width * ss / 2.0
        for angle, enabled in ((start, cap), (end, end_cap)):
            if not enabled:
                continue
            # Pillow puts the entire stroke inside its bounding box. Placing
            # caps on that box instead of the centerline creates stray beads.
            x, y = polar(cx, cy, radius - width / 2.0, angle)
            draw.ellipse((x * ss - r, y * ss - r, x * ss + r, y * ss + r),
                         fill=color)

    def _tick(self, draw, cx, cy, outer, length, angle, width, color):
        ss = self.ss
        inner = outer - length
        x0, y0 = polar(cx, cy, outer, angle)
        x1, y1 = polar(cx, cy, inner, angle)
        draw.line((x0 * ss, y0 * ss, x1 * ss, y1 * ss), fill=color,
                  width=max(1, int(round(width * ss))))
        # Rounded tick tips: two sub-pixel dots, invisible at 1x but they stop
        # the major ticks from looking cut off on a 150 % display.
        for x, y in ((x0, y0), (x1, y1)):
            r = width * ss / 2.0
            draw.ellipse((x * ss - r, y * ss - r, x * ss + r, y * ss + r),
                         fill=color)

    # -- data -------------------------------------------------------------
    def set_value(self, value, available=True):
        value = float(value) if available and value is not None else None
        had_value = self.available
        self._pending |= (value is not None) != had_value
        self.value = value
        self.available = value is not None
        self._target = max(0.0, min(1.0, value / self.maximum)) if self.available else 0.0
        if self._reduced_motion or self.available != had_value:
            self.snap()

    def snap(self):
        if self._shown != self._target or self._pending:
            self._shown = self._target
            self._velocity = 0.0
            self._paint()
        self._settled = True

    def _motion_visible(self):
        canvas = self.canvas
        if not self.available or self._item is None:
            return False
        area = canvas.bbox(self._item)
        if not area or not canvas.winfo_viewable():
            return False
        top = canvas.winfo_toplevel()
        focused = top.focus_get()
        if focused is None or focused.winfo_toplevel() != top:
            return False
        # Scene and instrument coordinates are physical pixels. The parent
        # viewport clips the scene when scrolling, even while it is mapped.
        viewport = canvas.master
        offset = canvas.winfo_rooty() - viewport.winfo_rooty()
        return offset + area[3] > 0 and offset + area[1] < viewport.winfo_height()

    def _sun_visible(self):
        return self.weather == CLEAR_DAY and self._motion_visible()

    def _advance_clouds(self, now):
        if (self.weather != cloudy.CLOUDY or self._shown <= .045
                or not self._motion_visible()):
            self._cloud_last_frame = None
            return False
        if self._cloud_last_frame is not None:
            delta = now - self._cloud_last_frame
            if 0 <= delta < .25:
                self._cloud_elapsed += delta
        self._cloud_last_frame = now
        phase = (self._cloud_elapsed / cloudy.PERIOD % 1.0) * cloudy.STEPS
        if phase != self._cloud_phase:
            self._cloud_phase = phase
            self._pending = True
        return True

    def _advance_sun(self, now):
        if not self._sun_visible():
            self._sun_last_frame = None
            return False
        if self._sun_last_frame is not None:
            elapsed = now - self._sun_last_frame
            # Do not catch up after the parent timer was suspended.
            if 0 <= elapsed < .25:
                self._sun_elapsed += elapsed
        self._sun_last_frame = now
        period = (demo_style.value('speed', 'period', 'seconds', SUN_PERIOD)
                  if self.demo_side else SUN_PERIOD)
        fps = SUN_STEPS / period
        phase = (int(self._sun_elapsed * fps) + self._sun_phase_offset) % SUN_STEPS
        if phase != self._sun_phase:
            self._sun_phase = phase
            self._pending = True
        return True

    def _advance_rain(self, now):
        if self.weather != rainy.RAINY or not self._motion_visible():
            self._rain_last_frame = None
            return False
        if self._rain_last_frame is not None:
            delta = now - self._rain_last_frame
            if 0 <= delta < .25:
                self._rain_elapsed += delta
        self._rain_last_frame = now
        phase = (self._rain_elapsed / rainy.RAIN_PERIOD % 1.0) * rainy.RAIN_STEPS
        if phase != self._rain_phase:
            self._rain_phase = phase
            self._pending = True
        return True

    def _ensure_snow_state(self):
        if self._snow_state is None:
            seed = self._snow_seed or (207 if self.mode == 'ring' else 101)
            self._snow_state = snowy.create_snow_state(
                start=self.start, sweep=self.sweep, seed=seed, warm_up=True)
        return self._snow_state

    def _advance_snow(self, now):
        if self.weather != snowy.SNOWY or not self._motion_visible():
            self._snow_last_frame = None
            return False
        state = self._ensure_snow_state()
        need_repaint, timer_active = snowy.step_snow_state(
            state,
            now,
            visible=True,
            reduced_motion=self._reduced_motion,
            available=self.available,
            mode=self.mode,
            target_frac=max(0.0, min(1.0, self._target)),
            shown_frac=max(0.0, min(1.0, self._shown)),
        )
        self._snow_last_frame = now if timer_active else None
        self._snow_phase = float(state.get('elapsed', 0.0))
        if need_repaint:
            self._pending = True
        return timer_active

    def frame(self, now=None):
        """Advance the spring and weather on the monitor's shared timer."""
        if self._base is None or self._reduced_motion:
            return False
        now = time.monotonic() if now is None else now
        weather_active = (self._advance_sun(now) or self._advance_clouds(now)
                          or self._advance_rain(now)
                          or self._advance_snow(now))
        if self._settled and self._target == self._shown and not self._pending:
            return weather_active
        if self.weather not in (cloudy.CLOUDY, rainy.RAINY, snowy.SNOWY) and self._last_frame and now - self._last_frame < 0.016:
            return True
        dt = 0.033 if not self._last_frame else min(0.06, now - self._last_frame)
        self._last_frame = now
        k, damping = GAUGE_SPRING, 2.0 * math.sqrt(GAUGE_SPRING)
        delta = self._target - self._shown
        if abs(delta) < 0.0015 and abs(self._velocity) < 0.02:
            if not self._settled or self._pending:
                self._shown = self._target
                self._velocity = 0.0
                self._settled = True
                self._paint()
            return weather_active
        self._settled = False
        self._velocity += (delta * k - self._velocity * damping) * dt
        self._shown += self._velocity * dt
        self._paint()
        return True

    def _progress(self, image, draw, cx, cy, track_r, stroke, end, sunny):
        warning = self.mode == 'ring' and self._target >= .8
        ink = self.color if warning else self._demo_ink('progress', self.color)
        self._arc(draw, cx, cy, track_r, self.start, end, stroke, ink,
                  cap=True, cap_end=True)
        if not sunny or warning:
            return
        default_tip = self._demo_ink('sun-rays', SUN_ACCENT)
        # Older solid-style designs still apply as solids; a new gradient
        # keeps its endpoint even if the ring's data reaches warning range.
        style = demo_style.STYLE.get(self.demo_side, {}).get('progress')
        tip = style.get('tip', ink) if style else default_tip
        if ink.lower() == tip.lower():
            return
        start = transition_start(self.start, end)
        mask = Image.new('L', image.size)
        self._arc(ImageDraw.Draw(mask), cx, cy, track_r, start, end, stroke,
                  255, cap=False, cap_end=True)
        ss = self.ss
        a, b = (polar(cx*ss, cy*ss, (track_r - stroke / 2)*ss, theta)
                for theta in (start, end))
        shade_progress(image, mask, a, b, ink, tip)

    def _bitmap(self):
        ss, size = self.ss, self.size
        radius, stroke = self._geometry(size)
        cx = cy = size / 2.0
        track_r = radius - stroke / 2.0
        image = self._base.copy()
        draw = ImageDraw.Draw(image)
        sunny = self.weather == CLEAR_DAY
        rainy_mode = self.weather == rainy.RAINY
        snowy_mode = self.weather == snowy.SNOWY
        fraction = max(0.0, min(1.0, self._shown)) if self.available else 0.0
        if snowy_mode:
            if self.available:
                snow_state = self._ensure_snow_state()
                ds = self.detail_scale
                ring = self.mode == 'ring'
                readout_box = (
                    (cx - 46.0 * ds) * ss,
                    (cy + radius * (-0.22 if ring else 0.14)) * ss,
                    (cx + 46.0 * ds) * ss,
                    (cy + radius * (0.34 if ring else 0.68)) * ss,
                )
                # L1: Far background snow particles
                snowy.paint_snow_particles(
                    image, snow_state, (cx, cy), track_r, ss, ds,
                    layers=('far',), readout_box=readout_box)
                # L3 + L4: Seasonal-ice-blue blended progress arc + frost highlights/specks
                if fraction > 0.001:
                    warning = ring and self._target >= .8
                    ink = (self.palette.get('warning', self.color) if warning
                           else self._demo_ink('progress', self.color))
                    snowy.paint_snow_progress(
                        image, (cx, cy), track_r, stroke, self.start, self.sweep,
                        fraction, ink, warning, ss, ds)
                # L5: Dynamic snow blanket covering active progress bar (wider than stroke)
                snowy.paint_snow_accumulation(
                    image, snow_state, (cx, cy), track_r, stroke, fraction, ss, ds)
                # L6: Adhering, settling, sliding, and detached crust particles
                snowy.paint_snow_particles(
                    image, snow_state, (cx, cy), track_r, ss, ds,
                    layers=('surface',), readout_box=None)
                # L7: Mid/near falling snow particles (attenuated over readout zone)
                snowy.paint_snow_particles(
                    image, snow_state, (cx, cy), track_r, ss, ds,
                    layers=('near',), readout_box=readout_box)
                # L8: Hexagonal SVG snowflake endpoint synced to progress tip
                snowy.paint_snowflake_endpoint(
                    image, snow_state, (cx, cy), track_r, stroke,
                    self.start, self.sweep, fraction, ss, ds, self.logical_size)
                # L9: Crisp ticks & needle above weather layers (never occluded by snow)
                draw = ImageDraw.Draw(image)
                self._draw_ticks(draw, cx, cy, track_r, stroke)
                if not ring:
                    self._needle(draw, cx, cy, track_r, stroke, fraction)
            return image.reduce(ss)
        clouds = ()
        if self.weather == cloudy.CLOUDY and fraction > 0:
            clouds = tuple(self._cloud_layout(fraction, track_r - stroke / 2))
        if clouds:
            cloud_style = demo_style.STYLE.get('clouds', {}).get(self.cloud_variant, {})
            cloudy.paint(image, clouds, 'behind', ss, cloud_style)
        if fraction > 0.001:
            if rainy_mode:
                warning = self.mode == 'ring' and self._target >= .8
                ink = self.color if warning else self._demo_ink('progress', self.color)
                card_bg = self._demo_ink('card', self.palette['panel'])
                rainy.paint_rainy_bottle(
                    image, (cx, cy), track_r, stroke, self.start, self.sweep,
                    fraction, ink, card_bg, self._rain_phase, ss, self.detail_scale,
                    ring=self.mode == 'ring')
            else:
                self._progress(image, draw, cx, cy, track_r, stroke,
                               self.start + self.sweep * fraction, sunny)
        if self.available:
            if self.mode == 'dial':
                self._needle(draw, cx, cy, track_r, stroke, fraction)
            if sunny:
                end = polar(cx, cy, track_r - stroke / 2.0,
                            self.start + self.sweep * fraction)
                sun_scale = self.detail_scale * min(
                    1.0, (self.logical_size or (size / self.detail_scale)) / 272.0)
                paint_clear_day(image, (cx, cy), end, stroke, self._sun_phase,
                                ss, beam=self.mode == 'dial',
                                dense=self.sun_beam_dense,
                                demo_style=demo_style.STYLE.get(self.demo_side),
                                ds=sun_scale)
            elif rainy_mode:
                cloud_frac = min(fraction, rainy.RAIN_CLOUD_MAX_FRACTION)
                end = polar(cx, cy, track_r - stroke / 2.0,
                            self.start + self.sweep * cloud_frac)
                rain_scale = self.detail_scale * min(
                    1.0, (self.logical_size or (size / self.detail_scale)) / 272.0)
                rainy.paint_rainy_logo(
                    image, end, self._rain_phase, ss, rain_scale,
                    ring=self.mode == 'ring')
        if clouds:
            cloudy.paint(image, clouds, 'front', ss, cloud_style)
        return image.reduce(ss)

    def _cloud_layout(self, fraction, radius):
        return cloudy.layout(self.cloud_variant, (self.size/2, self.size/2),
                             radius, self.start, self.sweep, fraction,
                             self.detail_scale, self._cloud_phase, ring=self.mode == 'ring')

    def _paint(self):
        if self._base is None:
            return
        t0 = time.perf_counter() if self.weather == snowy.SNOWY else 0.0
        reduced = self._bitmap()
        if self.weather == snowy.SNOWY and self._snow_state is not None:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            prev_ms = self._snow_state.get('ema_paint_ms', 4.0)
            self._snow_state['ema_paint_ms'] = 0.85 * prev_ms + 0.15 * dt_ms
        self._pending = False
        if self._photo is None:
            self._photo = ImageTk.PhotoImage(reduced)
            if self._item is not None and self.canvas is not None:
                tk.Canvas.itemconfigure(self.canvas, self._item, image=self._photo)
        else:
            self._photo.paste(reduced)

    def _needle(self, draw, cx, cy, track_r, stroke, fraction):
        """A slim tapered blade with a small, precise pivot.

        The old 7px white hub plate read as a slider knob and fought the
        readout.  This blade is 2.4px at the hub, tapers to a rounded 0.5px
        tip, stops 9px short of the ticks, and carries a 6px counterweight.
        """
        ss = self.ss
        ds = self.detail_scale
        needle = self._demo_ink('needle', GAUGE['needle'])
        angle = self.start + self.sweep * fraction
        tip_r = track_r - stroke / 2.0 - 9.0 * ds
        tail_r = min(9.0 * ds, tip_r * 0.085)
        half_base = 1.22 * ds
        radians = math.radians(angle)
        ux, uy = math.cos(radians), -math.sin(radians)
        px, py = -uy, ux
        tipx, tipy = cx + ux * tip_r, cy + uy * tip_r
        tailx, taily = cx - ux * tail_r, cy - uy * tail_r
        # Main blade: a three-point taper from the pivot to the tip.
        draw.polygon([
            (tipx * ss, tipy * ss),
            ((cx + px * half_base) * ss, (cy + py * half_base) * ss),
            ((cx - px * half_base) * ss, (cy - py * half_base) * ss),
        ], fill=needle)
        # Counterweight: a short rounded stem behind the pivot so the needle
        # never looks like a detached line.
        draw.line(((cx) * ss, (cy) * ss, tailx * ss, taily * ss),
                  fill=needle, width=max(1, int(round(1.35 * ds * ss))))
        r = 0.62 * ds * ss
        draw.ellipse((tipx * ss - r, tipy * ss - r,
                      tipx * ss + r, tipy * ss + r), fill=needle)
        r = 0.9 * ds * ss
        draw.ellipse((tailx * ss - r, taily * ss - r,
                      tailx * ss + r, taily * ss + r), fill=needle)
        # Hub: a 4.3px solid moss bearing with a 1.4px warm core.  Small enough
        # to read as a pivot, not as a button.
        r = 4.3 * ds * ss
        draw.ellipse((cx * ss - r, cy * ss - r, cx * ss + r, cy * ss + r),
                     fill=self._demo_ink('hub', GAUGE['hub']))
        r = 1.35 * ds * ss
        draw.ellipse((cx * ss - r, cy * ss - r, cx * ss + r, cy * ss + r),
                     fill=GAUGE['hub_core'])

    def _value_style(self, value_text, logical, value_color=None):
        empty = (not self.available) or str(value_text).strip() in ('', '—', 'None')
        value_size = max(TYPE_METRIC_EMPTY, min(TYPE_METRIC, round(logical * 0.102)))
        if empty:
            value_size = TYPE_METRIC_EMPTY
        elif len(str(value_text)) > 5 and logical < 220:
            value_size = min(value_size, 19)
        elif self.mode == 'dial' and len(str(value_text)) >= 6:
            value_size = min(value_size, 20)
        has_cjk = any('\u4e00' <= ch <= '\u9fff' for ch in str(value_text))
        font_key = 'dial-value-cjk' if has_cjk else 'dial-value'
        if self.weather == snowy.SNOWY:
            is_warn = bool(value_color and value_color == self.palette.get('warning')) or (
                self.mode == 'ring' and self._target >= .8)
            fill = snowy.snow_text_ink(
                available=not empty, warning=is_warn, fallback=GAUGE['value_empty'],
                value_default=GAUGE['value'],
                warning_ink=self.palette.get('warning', snowy.SNOW_WARNING_INK))
        else:
            fill = value_color or (GAUGE['value_empty'] if empty else GAUGE['value'])
        return value_size, font_key, fill

    # -- canvas items -----------------------------------------------------
    def attach(self, x, y, *, value_text='—', unit='', status='',
               labels=(), places=1, tag='content', value_color=None):
        """Place the physical bitmap and its readout at a logical origin."""
        if self._base is None:
            self._build_base()
        if self._photo is None or self._pending:
            self._paint()
        if self._item is not None:
            try:
                self.canvas.delete(self._item)
            except tk.TclError:
                pass
        ds = self.detail_scale
        x = round(x * ds)
        y = round(y * ds)
        # Raw Tk canvas calls: the scene's logical-coordinate override must
        # not scale this physical instrument a second time.
        self._item = tk.Canvas.create_image(
            self.canvas, x, y, anchor='nw', image=self._photo,
            tags=(tag, 'instrument', 'fixed'))
        self._texts = {}
        cx = x + self.size / 2.0
        cy = y + self.size / 2.0
        radius, _stroke = self._geometry(self.size)
        # The point size follows the *logical* dial so Tk's point scaling does
        # the enlargement once; using the physical size here would double it.
        logical = self.logical_size or (self.size / ds)
        value_size, font_key, value_fill = self._value_style(
            value_text, logical, value_color)
        value_font = self.font_for(font_key, value_size, 'bold')
        unit_font = self.font_for('dial-unit', TYPE_BODY, 'bold')
        status_font = self.font_for('dial-status', TYPE_AUX)

        dial = self.mode == 'dial'
        baseline = cy + radius * (0.30 if dial else -0.04)
        unit_y = baseline + (value_font.metrics('linespace')
                            + unit_font.metrics('linespace')) / 2 + 1 * ds
        status_y = unit_y + (unit_font.metrics('linespace')
                             + status_font.metrics('linespace')) / 2 + 2 * ds
        # Fixed readout anchors; never scale already-rasterised characters.
        for key, text, mid, font, color in (
                ('value', value_text, baseline, value_font, value_fill),
                ('unit', unit, unit_y, unit_font, GAUGE['unit']),
                ('status', status, status_y, status_font, GAUGE['status'])):
            self._texts[key] = tk.Canvas.create_text(
                self.canvas, round(cx), round(mid), text=text, anchor='center',
                fill=color, font=font, tags=tag)
        if labels:
            label_font = self.font_for('dial-tick', TYPE_AUX, 'bold')
            ring = self.mode == 'ring'
            label_r = radius - ((_stroke + 4 * ds + 4 * ds) if ring
                                else (_stroke + 5 * ds + 20 * ds))
            for index, text in labels:
                angle = self.start + self.sweep * index
                lx, ly = polar(cx, cy, label_r, angle)
                tk.Canvas.create_text(self.canvas, round(lx), round(ly), text=text,
                                      anchor='center', fill=GAUGE['label'],
                                      font=label_font, tags=tag)
        return self._texts

    def update_text(self, value_text=None, unit=None, status=None, value_color=None):
        if value_text is not None and 'value' in self._texts:
            logical = self.logical_size or (self.size / self.detail_scale)
            value_size, font_key, value_fill = self._value_style(
                value_text, logical, value_color)
            self.canvas.itemconfigure(
                self._texts['value'], text=value_text,
                fill=value_fill,
                font=self.font_for(font_key, value_size, 'bold'))
        elif value_color is not None and 'value' in self._texts:
            if self.weather == snowy.SNOWY:
                fill = snowy.snow_text_ink(
                    available=self.available,
                    warning=(value_color == self.palette.get('warning')) or (self.mode == 'ring' and self._target >= .8),
                    fallback=GAUGE['value_empty'],
                    value_default=GAUGE['value'],
                    warning_ink=self.palette.get('warning', snowy.SNOW_WARNING_INK))
            else:
                fill = value_color
            self.canvas.itemconfigure(self._texts['value'], fill=fill)
        if unit is not None and 'unit' in self._texts:
            self.canvas.itemconfigure(self._texts['unit'], text=unit)
        if status is not None and 'status' in self._texts:
            self.canvas.itemconfigure(self._texts['status'], text=status)

    def destroy(self):
        self._base = None
        self._photo = None
        self._item = None
        self._texts = {}
        self._snow_state = None
