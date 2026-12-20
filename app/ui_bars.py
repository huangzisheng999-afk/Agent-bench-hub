"""Capsule progress system — Astra-style precision bars for the Bench UI.

One shared material and motion grammar for every progress bar in the app
(Agent comparison rows, Benchmark outcome composition, run progress, budget
meters): full-radius capsule tracks with soft inset depth, gradient fills whose
length is always exactly the true data ratio, and four animation states —
entrance, retargeted update, running micro-sheen and a one-shot completion
pulse.

Geometry is rasterised through ``ui_vector.VectorSurface`` (3x supersample +
box filter), so track edges, fill tips and segment boundaries are true
antialiased vectors at 100/125/150/200% DPI instead of Tk's aliased canvas
polygons.  Animation is time-based (never tick-counted), always retargets from
the currently shown position so a burst of data updates converges on the
latest real value, and stops completely once values settle or the widget is
unmapped — no idle CPU, no repeated entrance replays on ordinary refreshes.

The layer never interprets data: fractions, counts and denominators arrive
fully decided by the presentation/business layer and are drawn as-is.
"""
from __future__ import annotations

import ctypes
import math
import os
import time
import tkinter as tk

import ui_theme as T
from ui_theme import (BAR_EASE, BAR_FRAME_MS, BAR_PULSE_MS, DRAWER_EASE,
                      FONT, TYPE_AUX, ui_font)
from ui_vector import blend


def system_reduced_motion():
    """Honour the Windows "show animations" preference when available."""
    if os.name != 'nt':
        return False
    try:
        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(
                0x1042, 0, ctypes.byref(enabled), 0):
            return not bool(enabled.value)
    except Exception:
        pass
    try:
        animation = ctypes.c_ulong(0)
        if ctypes.windll.user32.SystemParametersInfoW(
                0x0048, 0, ctypes.byref(animation), 0):
            return animation.value == 0
    except Exception:
        pass
    return False


def dpi_scale(widget):
    """Logical-px scale factor for the display the widget lives on."""
    try:
        return max(1.0, widget.winfo_fpixels('1i') / 96.0)
    except (tk.TclError, AttributeError):
        return 1.0


# --------------------------------------------------------------------- easing
def _unit_bezier(p1x, p1y, p2x, p2y):
    """Build cubic-bezier(p1x, p1y, p2x, p2y) as a time -> progress function.

    Same construction as the browser unit-bezier: solve x(u) = t for u with a
    few Newton steps and a bisection fallback, then evaluate y(u).
    """
    cx = 3.0 * p1x
    bx = 3.0 * (p2x - p1x) - cx
    ax = 1.0 - cx - bx
    cy = 3.0 * p1y
    by = 3.0 * (p2y - p1y) - cy
    ay = 1.0 - cy - by

    def sample_x(u):
        return ((ax * u + bx) * u + cx) * u

    def sample_y(u):
        return ((ay * u + by) * u + cy) * u

    def sample_dx(u):
        return (3.0 * ax * u + 2.0 * bx) * u + cx

    def ease(t):
        t = max(0.0, min(1.0, t))
        u = t
        for _ in range(6):
            error = sample_x(u) - t
            if abs(error) < 1e-5:
                return sample_y(u)
            slope = sample_dx(u)
            if abs(slope) < 1e-6:
                break
            u -= error / slope
        lo, hi = 0.0, 1.0
        u = t
        for _ in range(24):
            error = sample_x(u) - t
            if abs(error) < 1e-5:
                break
            if error > 0:
                hi = u
            else:
                lo = u
            u = (lo + hi) / 2.0
        return sample_y(u)

    return ease


#: Strong UI ease-out — cubic-bezier(0.23, 1, 0.32, 1).
astra_ease = _unit_bezier(*BAR_EASE)
ease_out_ui = astra_ease
#: Drawer slide curve — cubic-bezier(0.32, 0.72, 0, 1).
ease_drawer = _unit_bezier(*DRAWER_EASE)


# ------------------------------------------------------------------ animator
class BarAnimator:
    """Time-based multi-channel scalar animator.

    Each channel keeps ``shown`` and retargets from it, so rapid successive
    data updates glide continuously toward the newest value and never restart
    from zero.  ``step`` reports whether anything is still moving so callers
    can stop the frame loop the moment everything settles.
    """

    def __init__(self, ease=astra_ease):
        self._ease = ease
        self._channels = {}

    def known(self, name):
        return name in self._channels

    def value(self, name, default=0.0):
        channel = self._channels.get(name)
        return channel['shown'] if channel else default

    def target(self, name, default=0.0):
        channel = self._channels.get(name)
        return channel['target'] if channel else default

    def retarget(self, name, value, duration_ms, now=None):
        """Move ``name`` from its current shown position to ``value``."""
        now = time.monotonic() if now is None else now
        value = float(value)
        channel = self._channels.get(name)
        if channel is None:
            self._channels[name] = {'shown': value, 'from': value,
                                    'target': value, 'start': now,
                                    'duration': 0.0}
            return
        if value == channel['target']:
            return
        channel['from'] = channel['shown']
        channel['target'] = value
        channel['start'] = now
        channel['duration'] = max(0.0, duration_ms / 1000.0)

    def set_value(self, name, value):
        """Place a channel exactly at ``value`` with no animation."""
        value = float(value)
        self._channels[name] = {'shown': value, 'from': value,
                                'target': value, 'start': 0.0, 'duration': 0.0}

    def snap(self, name=None):
        if name is None:
            for channel in self._channels.values():
                channel['shown'] = channel['target']
            return
        channel = self._channels.get(name)
        if channel:
            channel['shown'] = channel['target']

    def moving(self):
        return any(channel['shown'] != channel['target']
                   for channel in self._channels.values())

    def step(self, now=None):
        """Advance all channels; return True while anything is still moving."""
        now = time.monotonic() if now is None else now
        moving = False
        for channel in self._channels.values():
            if channel['shown'] == channel['target']:
                continue
            duration = channel['duration']
            if duration <= 0.0:
                channel['shown'] = channel['target']
                continue
            t = (now - channel['start']) / duration
            if t >= 1.0:
                channel['shown'] = channel['target']
                continue
            channel['shown'] = (channel['from']
                                + (channel['target'] - channel['from'])
                                * self._ease(t))
            moving = True
        return moving


# --------------------------------------------------------------- capsule math
def capsule_rows(x0, y0, x1, y1, step):
    """Row sampling positions (local units) covering [y0, y1]."""
    height = y1 - y0
    if height <= 0 or step <= 0:
        return []
    count = max(1, int(math.ceil(height / step)))
    return [y0 + (index + 0.5) * height / count for index in range(count)]


def _row_span(x0, x1, y0, y1, radius, y):
    """Horizontal span of a rounded capsule at row ``y`` (local units)."""
    height = y1 - y0
    half = height / 2.0
    radius = max(0.0, min(radius, (x1 - x0) / 2.0, half))
    cy = (y0 + y1) / 2.0
    dy = abs(y - cy)
    straight = half - radius
    if dy <= straight or radius <= 0.0:
        return x0, x1
    offset = dy - straight
    dx = math.sqrt(max(0.0, radius * radius - offset * offset))
    return x0 + radius - dx, x1 - radius + dx


def _rect(pen, xa, ya, xb, yb, color):
    if xb <= xa or yb <= ya:
        return
    px0, py0 = pen.pt(xa, ya)
    px1, py1 = pen.pt(xb, yb)
    pen.draw.rectangle((px0, py0, px1, py1), fill=color)


#: Raster rows per gradient strip.  Two rows at the bar supersample factor is
#: far below the visible banding threshold for these low-contrast ramps and
#: halves the per-frame rectangle count.
ROW_STEP_ROWS = 2.0

#: Bars are solid capsules (no hairline strokes), so 2x supersampling is
#: already true antialiasing at every display scale and keeps animation
#: frames cheap; the dials keep their own 3x surface.
BAR_SS = 2


def paint_track(pen, x0, y0, x1, y1, track=None,
                inset=None, rim=None, hover=False):
    """Capsule track with a soft inset top shadow and a hairline bottom rim.

    Depth comes from two very low-contrast bands inside the exact capsule
    silhouette — no border, no blur, no heavy skeuomorphism.
    """
    track = T.BAR_TRACK if track is None else track
    inset = T.BAR_TRACK_INSET if inset is None else inset
    rim = T.BAR_TRACK_RIM if rim is None else rim
    if x1 - x0 < 1 or y1 - y0 < 1:
        return
    base = blend(track, T.BAR_TRACK_HOVER, 1.0) if hover else track
    radius = min((y1 - y0) / 2.0, (x1 - x0) / 2.0)
    pen.rounded(x0, y0, x1, y1, radius, fill=base)
    height = y1 - y0
    step = ROW_STEP_ROWS / max(1, pen.ss)
    inset_depth = max(2.0, height * 0.30)
    rim_depth = max(1.5, height * 0.22)
    for y in capsule_rows(x0, y0, x1, y1, step):
        left, right = _row_span(x0, x1, y0, y1, radius, y)
        if right - left < 0.5:
            continue
        top_weight = max(0.0, 1.0 - (y - y0) / inset_depth)
        if top_weight > 0.02:
            _rect(pen, left, y - step / 2.0, right, y + step / 2.0,
                  blend(base, inset, 0.85 * top_weight))
        bottom_weight = max(0.0, 1.0 - (y1 - y) / rim_depth)
        if bottom_weight > 0.02:
            _rect(pen, left, y - step / 2.0, right, y + step / 2.0,
                  blend(base, rim, 0.9 * bottom_weight))


def fill_geometry(x0, y0, x1, y1, frac):
    """Exact fill extent for ``frac`` — never longer than the true ratio."""
    frac = max(0.0, min(1.0, frac))
    span = (x1 - x0) * frac
    fx = x0 + span
    radius = (y1 - y0) / 2.0
    lead = min(radius, span / 2.0) if span < radius * 2 else radius
    return fx, max(0.6, lead)


def paint_fill(pen, x0, y0, x1, y1, frac, base, top=None, sheen_phase=None,
               sheen_color=None, sheen_strength=0.0, pulse=0.0,
               pulse_color=None):
    """Capsule fill ending at exactly ``frac`` of the track.

    The silhouette is the track capsule clipped at the fill extent with a
    rounded leading edge, so the tip stays smooth at every value — including
    1-5% where the fill hugs the left cap without faking extra length.  A
    same-hue vertical gradient keeps the surface soft; the optional sheen is a
    quiet light band drifting inside the fill (running feedback only) and
    ``pulse`` is a one-shot brightness lift at the tip (completion feedback).
    """
    if frac <= 0.0 or x1 - x0 < 1 or y1 - y0 < 1:
        return
    fx, lead = fill_geometry(x0, y0, x1, y1, frac)
    if fx - x0 < 0.35:
        return
    top = top or blend(base, '#FFFFFF', 0.16)
    track_radius = min((y1 - y0) / 2.0, (x1 - x0) / 2.0)
    height = y1 - y0
    step = ROW_STEP_ROWS / max(1, pen.ss)
    rows = capsule_rows(x0, y0, x1, y1, step)

    # Sheen band geometry (inside the fill only).
    band_half = 0.0
    band_center = None
    if sheen_phase is not None and sheen_strength > 0.0:
        fill_span = fx - x0
        band_half = max(6.0, min(26.0, fill_span * 0.22))
        band_center = x0 + fill_span * sheen_phase
    slices = None
    if band_center is not None:
        slices = []
        steps = 6
        for index in range(steps):
            offset = (index + 0.5) / steps * 2.0 - 1.0
            weight = math.exp(-2.6 * offset * offset) * sheen_strength
            if weight > 0.02:
                slices.append((band_center + offset * band_half,
                               band_half * 2.0 / steps, weight))
    tip_len = max(4.0, height * 0.9)
    for y in rows:
        track_left, track_right = _row_span(x0, x1, y0, y1, track_radius, y)
        fill_left = track_left
        # Leading edge: rounded cap of radius ``lead`` at fx.
        straight = height / 2.0 - lead
        dy = abs(y - (y0 + y1) / 2.0)
        if dy <= straight:
            fill_right = fx
        else:
            offset = dy - straight
            fill_right = fx - lead + math.sqrt(
                max(0.0, lead * lead - offset * offset))
        fill_right = min(fill_right, track_right, fx)
        if fill_right - fill_left < 0.3:
            continue
        t = (y - y0) / height
        row_color = blend(top, base, t)
        half = step / 2.0
        if slices:
            cursor = fill_left
            for centre, width, weight in slices:
                seg_left = max(fill_left, centre - width / 2.0)
                seg_right = min(fill_right, centre + width / 2.0)
                if cursor < seg_left:
                    _rect(pen, cursor, y - half, seg_left, y + half, row_color)
                if seg_right > seg_left:
                    _rect(pen, seg_left, y - half, seg_right, y + half,
                          blend(row_color, sheen_color or '#FFFFFF', weight))
                cursor = max(cursor, seg_right)
            if cursor < fill_right:
                _rect(pen, cursor, y - half, fill_right, y + half, row_color)
        else:
            _rect(pen, fill_left, y - half, fill_right, y + half, row_color)
        if pulse > 0.0:
            tip_left = max(fill_left, fill_right - tip_len)
            weight = pulse * 0.55
            _rect(pen, tip_left, y - half, fill_right, y + half,
                  blend(row_color, pulse_color or '#FFFFFF', weight))


def paint_end_dot(pen, x0, y0, x1, y1, frac, color):
    """Precise endpoint hint for sliver fills (< ~1 radius): a 2px marker at
    the exact data position.  It marks where the value is; it never extends
    the fill."""
    fx, _ = fill_geometry(x0, y0, x1, y1, frac)
    cy = (y0 + y1) / 2.0
    radius = max(1.2, (y1 - y0) * 0.14)
    pen.circle(min(fx, x1 - radius), cy, radius, fill=color)


# ------------------------------------------------------------------ tooltip
class CapsuleTooltip:
    """Hover card with time-based 140ms ease-out entry and instant consecutive switching."""

    ENTER_MS = 140.0
    WARM_WINDOW_S = 0.30

    def __init__(self, root, *, animated=True):
        self.root = root
        self._animated = animated and not system_reduced_motion()
        self.window = None
        self.label = None
        self._after = None
        self._anim_start = 0.0
        self._last_hidden_at = 0.0

    def _ensure(self):
        if self.window is not None and self.window.winfo_exists():
            return
        self.window = tk.Toplevel(self.root)
        self.window.wm_overrideredirect(True)
        self.window.withdraw()
        try:
            self.window.attributes('-topmost', True)
        except tk.TclError:
            pass
        self.window.configure(bg=T.BORDER)
        scale = dpi_scale(self.root)
        self.label = tk.Label(self.window, justify='left', anchor='w',
                              wraplength=round(360 * scale), padx=round(12 * scale),
                              pady=round(8 * scale), font=ui_font(TYPE_AUX), bg=T.SURFACE, fg=T.INK,
                              highlightthickness=1,
                              highlightbackground=T.BORDER,
                              highlightcolor=T.BORDER)
        self.label.pack()

    def show(self, text, x_root, y_root):
        if not text:
            return self.hide()
        self._ensure()
        self.label.configure(text=text)
        self.window.update_idletasks()
        width = self.window.winfo_reqwidth()
        height = self.window.winfo_reqheight()
        x = min(x_root + 14, self.root.winfo_screenwidth() - width - 10)
        y = min(y_root + 18, self.root.winfo_screenheight() - height - 12)
        self._target = (max(2, x), max(2, y))
        visible = self.window.state() != 'withdrawn'
        warm = (time.monotonic() - self._last_hidden_at) <= self.WARM_WINDOW_S
        if not self._animated or visible or warm:
            self.window.wm_geometry(f'+{self._target[0]}+{self._target[1]}')
            try:
                self.window.attributes('-alpha', 1.0)
            except tk.TclError:
                pass
        self.window.deiconify()
        self.window.lift()
        if self._animated and not visible and not warm and self._after is None:
            self._anim_start = time.monotonic()
            self._animate_in()

    def _animate_in(self):
        if self.window is None or not self.window.winfo_exists():
            self._after = None
            return
        elapsed_ms = (time.monotonic() - self._anim_start) * 1000.0
        t = min(1.0, elapsed_ms / self.ENTER_MS)
        eased = ease_out_ui(t)
        x, y = self._target
        try:
            self.window.wm_geometry(f'+{x}+{int(y + 4 * (1.0 - eased))}')
            self.window.attributes('-alpha', 0.40 + 0.60 * eased)
        except tk.TclError:
            self._after = None
            return
        if t < 1.0:
            self._after = self.window.after(16, self._animate_in)
        else:
            self._after = None

    def hide(self):
        if self._after is not None and self.window is not None:
            try:
                self.window.after_cancel(self._after)
            except (tk.TclError, AttributeError):
                pass
        self._after = None
        if self.window is not None and self.window.winfo_exists():
            if self.window.state() != 'withdrawn':
                self._last_hidden_at = time.monotonic()
            self.window.withdraw()

    def destroy(self):
        self.hide()
        if self.window is not None and self.window.winfo_exists():
            try:
                self.window.destroy()
            except tk.TclError:
                pass
        self.window = None
        self.label = None


# --------------------------------------------------------------- loop mixin
class AnimatedBarMixin:
    """after() frame loop that runs only while something actually moves.

    The loop pauses while the widget is unmapped (hidden notebook page) and
    cancels itself on destroy, so bars never burn CPU in the background and
    never fire into a dead interpreter.
    """

    BAR_FRAME_MS = BAR_FRAME_MS

    def _bar_loop_init(self):
        self._bar_after = None
        self._bar_mapped = True
        self.bind('<Map>', lambda _: self._bar_map(True), add='+')
        self.bind('<Unmap>', lambda _: self._bar_map(False), add='+')
        self.bind('<Destroy>', lambda _: self._bar_stop(), add='+')

    def _bar_map(self, mapped):
        self._bar_mapped = mapped
        if mapped:
            self._bar_kick()
        else:
            self._bar_stop()

    def _bar_kick(self):
        if (self._bar_after is None and self._bar_mapped
                and self.winfo_exists()):
            try:
                self._bar_after = self.after(self.BAR_FRAME_MS, self._bar_tick)
            except tk.TclError:
                self._bar_after = None

    def _bar_stop(self):
        if self._bar_after is not None:
            try:
                self.after_cancel(self._bar_after)
            except tk.TclError:
                pass
            self._bar_after = None

    def _bar_tick(self):
        self._bar_after = None
        if not self.winfo_exists() or not self._bar_mapped:
            return
        keep_running = False
        try:
            keep_running = bool(self._bar_frame())
        except tk.TclError:
            return
        if keep_running:
            self._bar_kick()
