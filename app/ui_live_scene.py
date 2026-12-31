"""Single-Canvas live-agent scene (P2b-2a).

All cards, headings, values, gauges and rows are Canvas items.  The scene owns
no native child window, so scrolling and resizing it cannot leave half-moved
HWND frames behind.  The old board Canvases and the event table are gone; the
real-time event stream was removed from the product UI.
"""
from __future__ import annotations

from collections import deque
import json
import math
import time
import tkinter as tk
from tkinter import filedialog, messagebox
import tkinter.font as tkfont

import runtime_monitor as RM
from ui_monitor_shared import (ToolCallDialog, fmt_number, fmt_percent, fmt_seconds)
from ui_bars import CapsuleTooltip, system_reduced_motion
from ui_gauge_weather import CLEAR_DAY
from ui_cloudy import CLOUDY, DEFAULT_VARIANT, VARIANTS as CLOUD_VARIANTS
from ui_rainy import RAINY, RAIN_FPS
from ui_snowy import SNOWY, SNOW_FPS
import ui_demo_style
from ui_precision import (Dial, capsule_photo, dot_photo, downsample_series,
                          sparkline_photo, surface_photo)
from ui_theme import (
    CARD_NOTE_INSET, CARD_VALUE_TOP, FONT, FONT_NUM, FONT_TIMER, MONITOR,
    RADIUS_CARD, SECTION_HEADER_HEIGHT, SPACE_SM, SPACE_MD, SPACE_LG, SPACE_XL,
    TYPE_AUX, TYPE_BADGE, TYPE_BODY, TYPE_CARD, TYPE_METRIC, TYPE_METRIC_EMPTY,
    TYPE_METRIC_SMALL, TYPE_SECTION, fit_text as _fit, make_font,
    resolve_font_family, snap_scale, text_font_family,
)

PALETTE = MONITOR

CATEGORY_ROWS = (
    ('terminal', 'Terminal / CLI'),
    ('browser', 'Browser'),
    ('mcp', 'MCP'),
    ('filesystem', 'Filesystem'),
    ('github', 'GitHub'),
    ('other', '其他工具'),
)


class LiveScene(tk.Canvas):
    RESIZE_MS = 60

    def __init__(self, parent, app, *, on_select_session=None):
        super().__init__(parent, bg=PALETTE['bg'], highlightthickness=0,
                         borderwidth=0, takefocus=0)
        self.app = app
        self.on_select_session = on_select_session
        self.view = None
        # Layout is authored in logical pixels. Canvas positions and rasters
        # are scaled once; native Tk fonts are rasterised directly from points.
        self._scale = self._resolve_scale()
        self._width = 0
        self._after = None
        self._last_render = 0.0
        self._buttons = []
        self._rows = []
        self._signature = None
        self._fonts = {}
        self._photos = {}
        self._photo_width = 0
        self._dials = {}
        self._cloud_variant = None
        self._weather_mode = None
        self._clock = None
        self._clock_y = 0
        self._snap_next = False
        self._reduced_motion = system_reduced_motion()
        self._head_hints = []
        self._hint_after = None
        self._hint_target = None
        self._hint = CapsuleTooltip(self.winfo_toplevel(), animated=False)
        self._ranges = {}
        self._speed_history = {}
        self._ctx_history = {}
        self._section_y = {}
        self._session_menu = None
        self._session_menu_var = tk.StringVar(self, value='')
        self.on_scroll_to = None
        self.bind('<Configure>', self._on_configure)
        self.bind('<Button-1>', self._click)
        self.bind('<Motion>', self._motion)
        self.bind('<Leave>', self._hide_hint)
        self.bind('<Unmap>', self._hide_hint)
        self.bind('<MouseWheel>', self._hide_hint, add='+')
        self.bind('<Destroy>', self._dispose)

    def _dispose(self, _event):
        self._cancel()
        self._hide_hint()
        self._hint.destroy()

    def _cancel(self):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    # ---------------------------------------------------------------- helpers
    def _resolve_scale(self):
        """Use Tk's current display scale, not a cached startup DPI."""
        try:
            return snap_scale(float(self.winfo_fpixels('1i')) / 96.0)
        except (tk.TclError, AttributeError):
            return snap_scale(getattr(self.app, 'ui_scale', 1.0))

    def _measure(self, font, text):
        """Font metrics in logical units (Tk measures physical pixels)."""
        return font.measure(str(text)) / self._scale

    def _fit(self, font, text, width, suffix='…'):
        return _fit(font, text, width, suffix, self._scale)

    def _scaled(self, value):
        return value * self._scale

    @staticmethod
    def _grid_gap(width):
        """Card breathing room, tight enough for 4-column wide layouts."""
        return 16 if width >= 1180 else 14 if width >= 840 else 12

    @staticmethod
    def _section_gap(width):
        """Space between distinct functional blocks (not inside a grid)."""
        return 28 if width >= 1180 else SPACE_XL

    @staticmethod
    def _dash_gap(width):
        """Space around the two large instrument cards."""
        return 20 if width >= 900 else 16

    @staticmethod
    def _card_pad(width):
        """Inner card breathing room; tighten only when the card is narrow."""
        return 20 if width >= 780 else SPACE_LG

    # The scene is authored in logical units, so the canvas primitives own the
    # one and only scale conversion.  Text pass-through is deliberate: fonts
    # are already in physical points, and width= is a wrap width in pixels.
    def create_text(self, x, y, **kwargs):
        width = kwargs.get('width')
        if width:
            kwargs['width'] = width * self._scale
        return super().create_text(x * self._scale, y * self._scale, **kwargs)

    @staticmethod
    def _flat_coords(coords):
        # Canvas accepts both ``create_polygon(*points)`` and
        # ``create_polygon(points)``; normalise before scaling.
        if len(coords) == 1 and isinstance(coords[0], (list, tuple)):
            return list(coords[0])
        return list(coords)

    def create_line(self, *coords, **kwargs):
        if kwargs.get('width'):
            kwargs['width'] = kwargs['width'] * self._scale
        flat = self._flat_coords(coords)
        return super().create_line(
            *[value * self._scale for value in flat], **kwargs)

    def create_polygon(self, *coords, **kwargs):
        if kwargs.get('width'):
            kwargs['width'] = kwargs['width'] * self._scale
        flat = self._flat_coords(coords)
        return super().create_polygon(
            *[value * self._scale for value in flat], **kwargs)

    def create_oval(self, x0, y0, x1, y1, **kwargs):
        if kwargs.get('width'):
            kwargs['width'] = kwargs['width'] * self._scale
        return super().create_oval(x0 * self._scale, y0 * self._scale,
                                   x1 * self._scale, y1 * self._scale,
                                   **kwargs)

    def create_rectangle(self, x0, y0, x1, y1, **kwargs):
        if kwargs.get('width'):
            kwargs['width'] = kwargs['width'] * self._scale
        return super().create_rectangle(
            x0 * self._scale, y0 * self._scale,
            x1 * self._scale, y1 * self._scale, **kwargs)

    def _font(self, key, family=FONT, size=TYPE_AUX, weight='normal'):
        resolved = resolve_font_family(family, weight)
        cache_key = (key, resolved, size, weight)
        cache = self._fonts.get(cache_key)
        if cache is None:
            cache = make_font(root=self, family=resolved, size=size, weight=weight)
            self._fonts[cache_key] = cache
        return cache

    def _font_for_dial(self, key, size, weight='normal'):
        return self._font(key, FONT_NUM if key in ('dial-value', 'dial-tick') else FONT,
                          size, weight)

    def _card(self, x, y, w, h, radius=RADIUS_CARD, fill=None, outline=None,
              shadow=True, matte=None):
        scale = self._scale
        pw = max(2, int(round(w * scale)))
        ph = max(2, int(round(h * scale)))
        pr = max(0.0, radius * scale)
        key = (pw, ph, round(pr, 1),
               fill or PALETTE['panel'], outline or PALETTE['border'], shadow,
               matte, round(scale, 3))
        photo = self._photos.get(key)
        if photo is None:
            photo = surface_photo(
                pw, ph, pr, fill or PALETTE['panel'],
                outline or PALETTE['border'], matte or PALETTE['bg'],
                PALETTE['shadow'] if shadow else None, dy=2 * scale)
            self._photos[key] = photo
        # Card rasters are physical, so bypass the logical-coordinate canvas
        # override and place them at their scaled physical origin.
        return tk.Canvas.create_image(
            self, x * scale, y * scale, anchor='nw', image=photo,
            tags=('content', 'fixed'))

    def _bar(self, x, y, w, h, color):
        """Crisp 4x supersampled capsule bar."""
        scale = self._scale
        pw = max(2, int(round(w * scale)))
        ph = max(2, int(round(h * scale)))
        key = ('bar', pw, ph, color, round(scale, 3))
        photo = self._photos.get(key)
        if photo is None:
            photo = capsule_photo(pw, ph, color)
            self._photos[key] = photo
        return tk.Canvas.create_image(
            self, x * scale, y * scale, anchor='nw', image=photo,
            tags=('content', 'fixed'))

    def _text(self, x, y, text, font, fill=None, anchor='nw', width=None):
        return self.create_text(
            x, y, text=text, anchor=anchor, fill=fill or PALETTE['text'],
            font=font, width=width, tags='content')

    def _heading(self, y, title, subtitle=''):
        title_font = self._font('section', FONT, TYPE_SECTION, 'bold')
        self._text(0, y + 14, title, title_font, anchor='w')
        if subtitle:
            x = SPACE_MD + self._measure(title_font, title)
            font = self._font('section-note', FONT, TYPE_AUX)
            self._text(x, y + 14, self._fit(font, subtitle, self._width - x),
                       font, fill=PALETTE['faint'], anchor='w')

    def _badge(self, x, y, text, tone='muted', bg=None):
        if not text:
            return
        font = self._font('badge', FONT, TYPE_BADGE, 'bold')
        width = self._measure(font, text) + 2 * SPACE_SM
        fill = bg or PALETTE['raised']
        self._card(x - width, y - 10, width, 20, 10,
                   fill, fill, shadow=False,
                   matte=PALETTE['panel'])
        self._text(x - width / 2, y, text, font,
                   fill=PALETTE.get(tone, PALETTE['muted']), anchor='center')
        return width

    # --------------------------------------------------------------- lifecycle
    def _on_configure(self, event):
        scale = self._resolve_scale()
        scale_changed = abs(scale - self._scale) > 0.01
        if scale_changed:
            # Moving between monitors can change the DPI without recreating
            # the widget.  Fonts and rasters belong to the old pixel grid, so
            # rebuild both rather than stretching stale bitmaps.
            self._scale = scale
            self._fonts.clear()
            self._photos.clear()
            for dial in self._dials.values():
                dial.destroy()
            self._dials.clear()
            self._signature = None
        logical_width = event.width / self._scale
        if not scale_changed and abs(logical_width - self._width) < 0.01:
            return
        self._width = logical_width
        self._hide_hint()
        # Reflow at a bounded cadence while the window edge is dragged.  A
        # trailing-only debounce (the old 110 ms timer) left the scene at the
        # previous width for the whole drag, which is what looked like a
        # stretched/clipped page.  Hidden scenes are not re-rendered at all.
        if self.winfo_ismapped():
            self._schedule_render()

    def _schedule_render(self):
        if self._after is not None or self._width <= 1:
            return
        elapsed = max(0.0, time.monotonic() - self._last_render)
        delay = self.RESIZE_MS - int(elapsed * 1000)
        self._after = self.after(max(0, delay), self._render)

    def on_show(self):
        """Repaint a scene that was hidden while the page was resized."""
        if self.view is not None and self._width > 1:
            self._snap_next = True
            self._schedule_render()

    def reset_instruments(self):
        """A different agent must not inherit the previous needle position."""
        self._snap_next = True
        self._ranges.clear()

    def _range_for(self, key, value, peak=None):
        """Auto-ranging speed scale: grow at once, decay only after a lull.

        The reported rate is unchanged; the span just keeps the needle in the
        readable half of the dial instead of pinning it at 4 % after a burst.
        Retain the existing headroom for measured token/s peaks, even though
        the dial no longer draws a marker. Output-token counts are not rates.
        """
        state = self._ranges.setdefault(key, {'max': 0.0, 'low': None})
        if not RM.is_number(value):
            return state['max'] or 100.0
        peak = float(peak) if RM.is_number(peak) else 0.0
        # Floor the span at 100 token/s: a paused session must not collapse the
        # dial to 0-10, and the tick labels stay meaningful across agents.
        need = RM.gauge_range(
            max(float(value) * 1.35, peak * 1.08, 100.0),
            default=100, minimum=10)['max']
        now = time.monotonic()
        if need > state['max']:
            state['max'] = need
            state['low'] = None
        elif state['max'] and float(value) < state['max'] * 0.22:
            if state['low'] is None:
                state['low'] = now
            elif now - state['low'] > 8.0:
                state['max'] = need
                state['low'] = None
        else:
            state['low'] = None
        return state['max'] or need

    def _record_trend_samples(self, view):
        if not view:
            return
        agent_key = view.get('agent_id') or view.get('run_id') or 'default'
        now_t = time.time()
        speed = view.get('speed') or {}
        tokens = view.get('tokens') or {}

        s_buf = self._speed_history.setdefault(agent_key, deque(maxlen=60))
        if not s_buf and speed.get('series'):
            for pt in speed.get('series')[-60:]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2 and RM.is_number(pt[0]) and RM.is_number(pt[1]):
                    s_buf.append((float(pt[0]), float(pt[1])))
        tps = speed.get('tps')
        if speed.get('available') and RM.is_number(tps):
            if not s_buf or now_t - s_buf[-1][0] >= 0.8 or abs(float(tps) - s_buf[-1][1]) >= 0.05:
                s_buf.append((now_t, float(tps)))

        c_buf = self._ctx_history.setdefault(agent_key, deque(maxlen=60))
        ratio = tokens.get('context_ratio')
        if RM.is_number(ratio):
            r_val = max(0.0, min(1.0, float(ratio)))
            if not c_buf or now_t - c_buf[-1][0] >= 0.8 or abs(r_val - c_buf[-1][1]) >= 0.002:
                c_buf.append((now_t, r_val))

    def refresh(self, view):
        self.view = view
        self._record_trend_samples(view)
        if self._width <= 1 or not self.winfo_ismapped():
            return
        signature = (round(self._scale, 3), repr(view))
        if signature == self._signature:
            self._tick_clock()
            return
        self._signature = signature
        self._render()

    def advance(self):
        active = False
        for dial in self._dials.values():
            if dial.frame():
                active = True
        return active

    def clouds_animating(self):
        return bool(self._cloud_variant) and any(
            d.weather == CLOUDY and d._cloud_last_frame is not None
            for d in self._dials.values())

    def rainy_animating(self):
        return (self._weather_mode == RAINY) and any(
            d.weather == RAINY and d._rain_last_frame is not None
            for d in self._dials.values())

    def snowy_animating(self):
        return (self._weather_mode == SNOWY) and any(
            d.weather == SNOWY and d._snow_last_frame is not None
            for d in self._dials.values())

    def set_cloud_variant(self, variant):
        if variant is not None and variant not in CLOUD_VARIANTS:
            raise ValueError('Unknown cloudy preview')
        self._cloud_variant = variant
        self._weather_mode = CLOUDY if variant else CLEAR_DAY
        self._render()

    def set_weather_state(self, weather, cloud_variant=None):
        if cloud_variant is not None and cloud_variant not in CLOUD_VARIANTS:
            raise ValueError('Unknown cloudy preview')
        self._weather_mode = weather or (CLOUDY if cloud_variant else CLEAR_DAY)
        self._cloud_variant = cloud_variant if self._weather_mode == CLOUDY else None
        self._render()

    def _dial(self, key, size, mode, color, maximum):
        dial = self._dials.get(key)
        if dial is None:
            dial = Dial(self, self._font_for_dial, PALETTE,
                        reduced_motion=self._reduced_motion)
            dial.demo_side = {'live.speed': 'speed', 'live.context': 'context'}.get(key)
            dial._snow_seed = {'live.speed': 101, 'live.context': 207}.get(key, 307)
            self._dials[key] = dial
        if dial.demo_side:
            weather = (self._weather_mode if self._weather_mode in (CLEAR_DAY, CLOUDY, RAINY, SNOWY)
                       else (CLOUDY if self._cloud_variant else CLEAR_DAY))
            variant = (self._cloud_variant or DEFAULT_VARIANT) if weather == CLOUDY else DEFAULT_VARIANT
            if (dial.weather, dial.cloud_variant) != (weather, variant):
                dial.weather, dial.cloud_variant = weather, variant
                dial._cloud_last_frame = dial._sun_last_frame = dial._rain_last_frame = dial._snow_last_frame = None
                dial._cloud_phase = dial._rain_phase = 0
                dial._snow_phase = 0.0
                dial._cloud_elapsed = dial._rain_elapsed = 0.0
                dial._snow_state = None
                dial._pending = True
        dial.configure(int(round(size * self._scale)), mode=mode, color=color,
                       maximum=maximum, logical_size=size,
                       detail_scale=self._scale)
        return dial

    def _stat_row(self, x, y, width, items, height=38):
        """Consistent label, numeric readout and divider anchors."""
        each = width / max(1, len(items))
        label_font = self._font('stat-label', FONT, TYPE_AUX)
        self.create_line(x, y - SPACE_SM, x + width, y - SPACE_SM,
                         fill=PALETTE['grid'], tags='content')
        for index, (label, value, tone) in enumerate(items):
            left = x + each * index
            cx = left + (SPACE_MD if index else 0)
            room = each - (SPACE_XL if index else SPACE_MD)
            is_cjk = any('一' <= char <= '鿿' for char in str(value))
            family = FONT if is_cjk else FONT_NUM
            value_font = self._font('stat-value', family, TYPE_METRIC_SMALL, 'bold')
            self._text(cx, y, self._fit(label_font, label, room), label_font,
                       PALETTE['faint'])
            self._text(cx, y + 18, self._fit(value_font, value, room),
                       value_font, PALETTE.get(tone, PALETTE['muted']))
            if index:
                self.create_line(left, y, left, y + height,
                                 fill=PALETTE['grid'], tags='content')

    # ------------------------------------------------------------------ render
    def _render(self):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
        self._after = None
        self._last_render = time.monotonic()
        if self._width <= 1:
            return
        if not self.view:
            self._hide_hint()
            self._head_hints.clear()
            self.delete('content')
            self.delete('clock')
            self._clock = None
            self.configure(height=1)
            return
        view = self.view
        width = self._width
        self.configure(bg=PALETTE['bg'])
        self.delete('content')
        self.delete('clock')
        if width != self._photo_width:
            # Card bitmaps are keyed by their exact box; a new layout would
            # otherwise grow the cache forever while the edge is dragged.
            self._photos.clear()
            self._photo_width = width
        self._buttons = []
        self._rows = []
        self._head_hints.clear()
        self._section_y = {}
        y = 0
        y = self._head(y, width, view)
        self._section_y['gauges'] = y + self._dash_gap(width)
        y = self._gauges(self._section_y['gauges'], width, view)
        y = self._kpis(y + self._section_gap(width), width, view)
        self._section_y['tools'] = y + self._section_gap(width)
        y = self._tools(self._section_y['tools'], width, view)
        self._section_y['distribution'] = y + self._dash_gap(width)
        y = self._distribution(self._section_y['distribution'], width, view)
        self._section_y['health'] = y + self._section_gap(width)
        y = self._health(self._section_y['health'], width, view)
        self._footer(y + self._section_gap(width), width, view)
        self._check_hint()
        self._snap_next = False
        self.configure(height=max(1, int(round((y + 44) * self._scale))))

    def _pill(self, x, y, text, font, fill, border, color, height=22,
              padding=20):
        width = self._measure(font, text) + padding
        self._card(x, y, width, height, height / 2, fill, border,
                   shadow=False, matte=PALETTE['panel'])
        self._text(x + width / 2, y + height / 2, text, font, color,
                   anchor='center')
        return width

    def _hint_text(self, x, y, width, text, font, fill=None, *, detail=None):
        """Single-line text; the shared tooltip exposes the complete value."""
        raw = str(text)
        line = ' '.join(raw.split())
        displayed = self._fit(font, line, width)
        self._text(x, y, displayed, font, fill, anchor='w')
        if displayed and (displayed != raw or detail):
            height = font.metrics('linespace') / self._scale
            self._head_hints.append((x, y - height / 2,
                                     x + self._measure(font, displayed),
                                     y + height / 2, detail or raw))

    def _summary_head(self, y, width, *, agent, model, phase, active, status,
                      title_label, title, metadata, actions=False,
                      sessions=None, current_session_id=None):
        """Shared live/task hierarchy; one row for identity, one for the task + session switcher."""
        compact = width < 700
        pad = self._card_pad(width)
        right = width - pad
        height = 138 if compact else 124
        # Keep the session summary quiet and flat so the weather gauges remain the hero.
        self._card(0, y, width, height + (40 if actions else 0), shadow=False)
        badge_font = self._font('head-badge', FONT, TYPE_BADGE, 'bold')
        ink = PALETTE['accent_text'] if active else PALETTE['muted']
        phase_fill = PALETTE['accent_wash'] if active else PALETTE['raised']
        phase_w = self._measure(badge_font, phase) + 2 * SPACE_SM
        self._pill(right - phase_w, y + 15, phase, badge_font, phase_fill,
                   PALETTE['border'], ink, height=22, padding=2 * SPACE_SM)
        name_font = self._font('head-agent', text_font_family(agent), TYPE_SECTION, 'bold')
        model_font = self._font('head-model', text_font_family(model), TYPE_BODY)
        identity_w = right - phase_w - pad - SPACE_MD
        name_w = identity_w if compact else min(identity_w * 0.52,
                                                 self._measure(name_font, agent))
        self._hint_text(pad, y + 26, name_w, agent, name_font)
        if compact:
            self._hint_text(pad, y + 48, right - pad, model, model_font,
                            PALETTE['muted'])
        else:
            model_x = pad + name_w + SPACE_LG
            self._hint_text(model_x, y + 26, right - phase_w - SPACE_MD - model_x,
                            model, model_font, PALETTE['muted'])

        divider_y = y + (64 if compact else 50)
        self.create_line(pad, divider_y, right, divider_y,
                         fill=PALETTE['grid'], tags='content')
        title_y = divider_y + 19
        label_font = self._font('head-label', FONT, TYPE_AUX)
        title_font = self._font('head-task', FONT, TYPE_CARD, 'bold')
        self._text(pad, title_y, title_label, label_font, PALETTE['faint'], anchor='w')
        task_x = pad + self._measure(label_font, title_label) + SPACE_SM
        status_w = self._measure(badge_font, status) + 2 * SPACE_SM
        if status != phase:
            self._pill(right - status_w, title_y - 11, status, badge_font,
                       PALETTE['raised'], PALETTE['raised'], ink, height=22,
                       padding=2 * SPACE_SM)
            cursor_x = right - status_w - SPACE_SM
        else:
            status_w = 0
            cursor_x = right

        switch_left = cursor_x
        if sessions and callable(self.on_select_session):
            switch_left = self._draw_session_switcher(
                cursor_x, title_y, sessions, current_session_id, badge_font)

        title_room = max(60.0, switch_left - SPACE_MD - task_x)
        self._hint_text(task_x, title_y, title_room, title, title_font)

        line_y = divider_y + 51
        col_w = min(max(132, (right - pad) / 4), (right - pad) / 3)
        for i, (label, value, detail) in enumerate(metadata):
            x = pad + i * col_w
            w = col_w if i < 2 else right - x
            if i:
                self.create_line(x - SPACE_SM, line_y - 7, x - SPACE_SM, line_y + 7,
                                 fill=PALETTE['grid'], tags='content')
            self._text(x, line_y, label, label_font, PALETTE['faint'], anchor='w')
            vx = x + self._measure(label_font, label) + SPACE_SM
            font = self._font('head-meta-value', FONT_NUM if i < 2 else FONT,
                              TYPE_BODY)
            self._hint_text(vx, line_y, x + w - SPACE_MD - vx, value, font,
                            PALETTE['muted'], detail=detail)
        return y + height

    def _draw_session_switcher(self, right_x, center_y, sessions, current_id, font):
        """Render inline single-canvas session switcher controls on the 会话 row."""
        total = len(sessions)
        idx = next((i for i, s in enumerate(sessions) if s.get('id') == current_id), 0)
        pill_y = center_y - 11
        pill_h = 22
        x = right_x
        if total > 1:
            next_id = sessions[(idx + 1) % total].get('id')
            prev_id = sessions[(idx - 1) % total].get('id')
            btn_w = 22
            x -= btn_w
            self._card(x, pill_y, btn_w, pill_h, pill_h / 2, PALETTE['panel'],
                       PALETTE['border'], shadow=False, matte=PALETTE['panel'])
            self._text(x + btn_w / 2, center_y, '›', font, PALETTE['text'], anchor='center')
            self._buttons.append((x, pill_y, x + btn_w, pill_y + pill_h,
                                  lambda sid=next_id: self.on_select_session(sid)))
            x -= 4

        live_cnt = sum(1 for s in sessions if s.get('running'))
        label = (f'会话 {idx + 1}/{total} · 切换 ▾' if total > 1
                 else '会话 1/1 ▾')
        pill_w = self._measure(font, label) + 18
        x -= pill_w
        fill = PALETTE['accent_wash'] if total > 1 else PALETTE['raised']
        border = PALETTE['accent'] if total > 1 else PALETTE['border']
        ink = PALETTE['accent_text'] if total > 1 else PALETTE['muted']
        self._card(x, pill_y, pill_w, pill_h, pill_h / 2, fill, border,
                   shadow=False, matte=PALETTE['panel'])
        self._text(x + pill_w / 2, center_y, label, font, ink, anchor='center')
        menu_x, menu_y = x, pill_y + pill_h + 2
        self._buttons.append((
            x, pill_y, x + pill_w, pill_y + pill_h,
            lambda mx=menu_x, my=menu_y, rows=sessions, cur=current_id:
                self._open_session_menu(mx, my, rows, cur)))
        hint = f'当前 {idx + 1}/{total} 个会话（{live_cnt} 个运行中），点击切换或查看不同会话'
        self._head_hints.append((x, pill_y, x + pill_w, pill_y + pill_h, hint))

        if total > 1:
            x -= 4
            btn_w = 22
            x -= btn_w
            self._card(x, pill_y, btn_w, pill_h, pill_h / 2, PALETTE['panel'],
                       PALETTE['border'], shadow=False, matte=PALETTE['panel'])
            self._text(x + btn_w / 2, center_y, '‹', font, PALETTE['text'], anchor='center')
            self._buttons.append((x, pill_y, x + btn_w, pill_y + pill_h,
                                  lambda sid=prev_id: self.on_select_session(sid)))
        return x

    def _open_session_menu(self, logical_x, logical_y, sessions, current_id):
        if not sessions or not callable(self.on_select_session):
            return
        if self._session_menu is not None:
            try:
                self._session_menu.destroy()
            except tk.TclError:
                pass
        menu_font = self._font('session-menu', FONT, TYPE_BODY)
        menu = tk.Menu(self, tearoff=False, font=menu_font,
                       background=PALETTE['panel'], foreground=PALETTE['text'],
                       activebackground=PALETTE['accent_wash'],
                       activeforeground=PALETTE['accent_text'])
        self._session_menu = menu
        self._session_menu_var.set(current_id or '')
        sep_added = False
        for item in sessions:
            if item.get('other_agent') and not sep_added:
                menu.add_separator()
                sep_added = True
            dot = '●' if item.get('running') else '○'
            prefix = f"[{item.get('agent_name')}] " if item.get('other_agent') else ''
            title = ' '.join(str(item.get('title') or '未命名会话').split())
            if len(title) > 26:
                title = title[:25] + '…'
            parts = [f"{dot} {prefix}{title}"]
            if item.get('model') and item.get('model') != '—':
                parts.append(str(item['model']))
            ratio = item.get('context_ratio')
            if RM.is_number(ratio):
                parts.append(f"{float(ratio) * 100:.1f}%")
            tps = item.get('tps')
            if RM.is_number(tps) and float(tps) > 0:
                parts.append(f"{float(tps):.1f} tok/s")
            parts.append(item.get('status_text') or '')
            sid = item.get('id')
            menu.add_radiobutton(
                label='  ·  '.join(p for p in parts if p),
                variable=self._session_menu_var,
                value=sid,
                command=lambda target=sid: self.on_select_session(target))
        px = round(logical_x * self._scale - self.canvasx(0))
        py = round(logical_y * self._scale - self.canvasy(0))
        try:
            menu.tk_popup(self.winfo_rootx() + px, self.winfo_rooty() + py, 0)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _head(self, y, width, view):
        running = bool(view.get('running'))
        phase = ('实时' if running else
                 '已结束' if view.get('journal') else '进程未运行')
        model = (str(view.get('model') or '—')
                 + (f" · {view['effort']}" if view.get('effort') else ''))
        path = view.get('cwd') or view.get('project') or ''
        location = path.replace(chr(92), '/').rstrip('/').rsplit('/', 1)[-1]
        idle = view.get('idle_seconds')
        title = view.get('title')
        if not title:
            title = ('暂无活动会话'
                     if not running and not view.get('journal')
                     else '未命名会话')
        bottom = self._summary_head(
            y, width, agent=view.get('agent_name') or '—', model=model,
            phase=phase, active=running, status=view.get('status_text') or '—',
            title_label='会话', title=title,
            sessions=view.get('sessions'),
            current_session_id=view.get('agent_id'),
            metadata=(
                ('会话时长', fmt_seconds(view.get('elapsed_seconds')), None),
                ('最后活动', f'{fmt_seconds(idle)} 前' if idle is not None else '—',
                 None),
                ('位置', location or '—', path if path != location else None),
            ))
        alert = self._active_alert(view)
        if alert:
            bottom = self._draw_alert_strip(bottom + 10, width, *alert)
        return bottom

    def _active_alert(self, view):
        """Surface high-priority operational anomalies above the fold; silent when healthy."""
        health = view.get('health') or {}
        tokens = view.get('tokens') or {}
        tools = view.get('tools') or {}
        if view.get('_stale_error'):
            return ('warning', '采集暂时异常 · 当前显示上次可用快照，恢复后将自动更新', '', None)
        if health.get('stalled'):
            idle = health.get('no_progress_seconds')
            return ('error',
                    f"运行停滞 · 已 {fmt_seconds(idle)} 无新事件，且无进行中工具",
                    '查看健康 →', lambda: self._jump_to('health'))
        loop_state = health.get('loop_state')
        if loop_state in ('high', 'suspected'):
            tone = 'error' if loop_state == 'high' else 'warning'
            label = '高风险循环' if loop_state == 'high' else '疑似循环'
            reason = health.get('loop_reason') or '检测到重复工具调用模式'
            return (tone, f'{label} · {reason}', '查看健康 →',
                    lambda: self._jump_to('health'))
        ratio = tokens.get('context_ratio')
        if RM.is_number(ratio) and float(ratio) >= 0.80:
            return ('warning',
                    f"上下文占用 {float(ratio) * 100:.1f}% · 已达到 80% 预警线",
                    '查看上下文 →', lambda: self._jump_to('gauges'))
        failed = tools.get('failed') or 0
        fail_rate = tools.get('failure_rate')
        if failed > 0 and RM.is_number(fail_rate) and float(fail_rate) >= 15.0:
            return ('error',
                    f"工具失败率偏高 · {failed} 次失败（{float(fail_rate):.1f}%）",
                    '查看失败记录 →', self._open_failed_tools)
        return None

    def _draw_alert_strip(self, y, width, tone, message, cta, callback):
        h = 34
        pad = self._card_pad(width)
        wash = PALETTE['error_wash'] if tone == 'error' else PALETTE['warning_wash']
        ink = PALETTE['error'] if tone == 'error' else PALETTE['warning']
        self._card(0, y, width, h, radius=10, fill=wash, outline=ink, shadow=False)
        dot = dot_photo(max(6.0, 7.5 * self._scale), ink)
        self._photos[('alert-dot', tone, round(self._scale, 2))] = dot
        tk.Canvas.create_image(self, round((pad + 4) * self._scale),
                               round((y + h / 2.0) * self._scale),
                               anchor='center', image=dot, tags=('content', 'fixed'))
        cta_font = self._font('alert-cta', FONT, TYPE_AUX, 'bold')
        cta_w = (self._measure(cta_font, cta) + 12) if cta and callable(callback) else 0
        msg_font = self._font('alert-msg', FONT, TYPE_AUX, 'bold')
        msg_room = max(80.0, width - 2 * pad - 18 - cta_w)
        self._text(pad + 14, y + h / 2.0, self._fit(msg_font, message, msg_room),
                   msg_font, ink, anchor='w')
        if cta and callable(callback):
            self._text(width - pad, y + h / 2.0, cta, cta_font, ink, anchor='e')
            self._buttons.append((0, y, width, y + h, callback))
        return y + h

    def _jump_to(self, section):
        target = self._section_y.get(section)
        if target is not None and callable(self.on_scroll_to):
            self.on_scroll_to(target)

    def _open_failed_tools(self):
        service = getattr(self.app, 'live_service', None)
        view = self.view or {}
        calls = []
        if service is not None and hasattr(service, 'tool_calls'):
            all_calls = service.tool_calls(view.get('agent_id'), None) or []
            calls = [call for call in all_calls
                     if call.get('failed') or str(call.get('status') or '').lower() in ('failed', 'error')]
            if not calls:
                calls = all_calls
        ToolCallDialog(self, '工具失败 · 调用记录', calls)

    def _open_pending_tools(self):
        tools = (self.view or {}).get('tools') or {}
        pending = tools.get('pending_items') or []
        now_t = time.time()
        calls = []
        for item in pending:
            if not isinstance(item, dict):
                continue
            elapsed = item.get('elapsed_seconds')
            if not RM.is_number(elapsed) and RM.is_number(item.get('start')):
                elapsed = max(0.0, now_t - float(item['start']))
            category = item.get('category') or RM.classify_tool(item.get('name'))
            calls.append({
                'started': item.get('started') if RM.is_number(item.get('started')) else 0.0,
                'name': item.get('name') or item.get('tool') or '工具调用',
                'category': category,
                'category_label': item.get('category_label') or dict(CATEGORY_ROWS).get(category, '其他工具'),
                'status': 'running',
                'duration': elapsed,
                'repeat': False,
                'no_effect': None,
                'timeout': False,
            })
        ToolCallDialog(self, '进行中工具 · 实时状态', calls)

    def _export_live_snapshot(self):
        view = self.view
        if not view:
            return
        agent = (view.get('agent') or 'live').replace(' ', '_')
        default_name = f"bench-{agent}-{time.strftime('%Y%m%d-%H%M%S')}.json"
        path = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            title='导出实时监控快照',
            defaultextension='.json',
            initialfile=default_name,
            filetypes=[('JSON', '*.json')],
        )
        if not path:
            return
        payload = {
            'exported_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
            'view': view,
        }
        try:
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)
        except OSError as error:
            messagebox.showerror('导出失败', str(error), parent=self.winfo_toplevel())
            return
        footer_var = getattr(self.app, 'footer_text', None)
        if footer_var is not None:
            footer_var.set(f'已导出实时快照：{path}')

    def _card_grid(self, y, width, specs, columns, card_h,
                   heading_h=SECTION_HEADER_HEIGHT):
        rows = math.ceil(len(specs) / columns)
        gap = self._grid_gap(width)
        pad = self._card_pad(width)
        card_w = (width - (columns - 1) * gap) / columns
        title_font = self._font('card-title', FONT, TYPE_CARD, 'bold')
        note_font = self._font('card-note', FONT, TYPE_AUX)
        for index, spec in enumerate(specs):
            row, col = divmod(index, columns)
            x = col * (card_w + gap)
            cy = y + heading_h + row * (card_h + gap)
            self._card(x, cy, card_w, card_h)
            badge = spec.get('badge') or ''
            badge_w = self._badge(x + card_w - pad, cy + 22, badge,
                                  'warning' if badge == '估算' else 'muted') or 0
            room = card_w - 2 * pad
            title = self._fit(title_font, spec.get('title', ''),
                              room - (badge_w + SPACE_SM if badge_w else 0))
            self._text(x + pad, cy + 22, title, title_font, anchor='w')
            kind = spec.get('kind', 'count')
            value = str(spec.get('value', '—'))
            empty = value.strip() in ('', '—', 'None')
            size = (TYPE_METRIC_EMPTY if empty else TYPE_METRIC_SMALL
                    if kind == 'loop' else TYPE_METRIC)
            family = FONT if kind == 'loop' else FONT_NUM
            font = self._font('card-value', family, size, 'bold')
            # Choose compact typography by available space, not by the
            # current sample. Crossing a digit boundary won't change its size.
            if size == TYPE_METRIC and self._measure(font, '888,888,888') > room:
                font = self._font('card-value', family, TYPE_METRIC_SMALL, 'bold')
            tone = spec.get('tone')
            self._text(x + pad, cy + CARD_VALUE_TOP, self._fit(font, value, room),
                       font, PALETTE['muted'] if empty else
                       PALETTE.get(tone, PALETTE['text']))
            self._text(x + pad, cy + card_h - CARD_NOTE_INSET,
                       self._fit(note_font, spec.get('note', ''), room),
                       note_font, PALETTE['faint'])
        return y + heading_h + rows * card_h + (rows - 1) * gap

    def _kpis(self, y, width, view):
        """Compact, deduplicated hairline summary band beneath the hero gauges."""
        tools = view.get('tools') or {}
        tokens = view.get('tokens') or {}
        finished = tools.get('finished') or 0
        # Output & Cache tokens already sit directly inside the Speed Gauge footer;
        # keep only the 6 distinct secondary metrics here in one calm flat strip.
        specs = (
            {'title': '轮次', 'value': fmt_number(view.get('turns')),
             'note': '', 'tone': 'text', 'action': None},
            {'title': '工具调用', 'value': fmt_number(tools.get('total')),
             'note': f'{finished} 次已完成' if finished else '',
             'tone': 'text',
             'action': (lambda: self._jump_to('distribution')) if tools.get('total') else None},
            {'title': '工具失败', 'value': fmt_number(tools.get('failed')),
             'note': (f"{tools.get('failure_rate') or 0:.1f}% 失败率"
                      if tools.get('failed') else ''),
             'tone': 'error' if tools.get('failed') else 'muted',
             'action': self._open_failed_tools if tools.get('failed') else None},
            {'title': '待完成', 'value': fmt_number(tools.get('pending')),
             'note': '正在执行' if tools.get('pending') else '',
             'tone': 'text' if tools.get('pending') else 'muted',
             'action': self._open_pending_tools if tools.get('pending') else None},
            {'title': '输入 Token', 'value': fmt_number(tokens.get('input')),
             'note': '', 'tone': 'accent_text', 'action': None},
            {'title': '活跃时长',
             'value': fmt_seconds(view.get('activity_seconds')),
             'note': '', 'tone': 'text', 'action': None},
        )
        columns = 6 if width >= 940 else 3 if width >= 540 else 2
        rows = math.ceil(len(specs) / columns)
        pad = self._card_pad(width)
        row_h = 98
        total_h = rows * row_h + 16
        self._card(0, y, width, total_h, shadow=False)
        title_font = self._font('kpi-title', FONT, TYPE_AUX, 'bold')
        note_font = self._font('kpi-note', FONT, TYPE_AUX)
        inner_w = max(120.0, width - 2 * pad)
        cell_w = inner_w / columns
        for index, spec in enumerate(specs):
            row, col = divmod(index, columns)
            cx = pad + col * cell_w
            cy = y + 8 + row * row_h
            if col:
                self.create_line(cx, cy + 12, cx, cy + row_h - 12,
                                 fill=PALETTE['grid'], tags='content')
            if row and col == 0:
                self.create_line(pad, cy, width - pad, cy,
                                 fill=PALETTE['grid'], tags='content')
            lx = cx + (14 if col else 0)
            room = max(40.0, cell_w - (24 if col else 10))
            self._text(lx, cy + 16, self._fit(title_font, spec['title'], room),
                       title_font, PALETTE['muted'], anchor='w')
            value = str(spec['value'])
            empty = value.strip() in ('', '—', 'None')
            v_size = TYPE_METRIC_EMPTY if empty else TYPE_METRIC_SMALL
            v_font = self._font('kpi-value', FONT_NUM, v_size, 'bold')
            if not empty and self._measure(v_font, value) > room:
                v_font = self._font('kpi-value-sm', FONT_NUM, 13, 'bold')
            self._text(lx, cy + 48, self._fit(v_font, value, room), v_font,
                       PALETTE['muted'] if empty else PALETTE.get(spec['tone'], PALETTE['text']),
                       anchor='w')
            self._text(lx, cy + row_h - 18, self._fit(note_font, spec['note'], room),
                       note_font, PALETTE['faint'], anchor='w')
            if callable(spec.get('action')):
                self._buttons.append((cx, cy, cx + cell_w, cy + row_h, spec['action']))
        return y + total_h

    def _draw_gauge_trend(self, x, y, w, h, points, color, caption, *,
                          threshold=None, threshold_color=None, value_bounds=None):
        """Quiet top-right trend context strictly outside the circular dial."""
        sampled = downsample_series(points, max_points=32)
        if len(sampled) < 2:
            return
        scale = self._scale
        pw = max(24, int(round(w * scale)))
        ph = max(12, int(round(h * scale)))
        photo = sparkline_photo(
            pw, ph, sampled, color, PALETTE['accent_wash'],
            ss=4, line_width=max(1.2, 1.3 * scale),
            threshold=threshold, threshold_color=threshold_color,
            show_dot=True, value_bounds=value_bounds)
        if photo is None:
            return
        cap_font = self._font('trend-cap', FONT, TYPE_BADGE)
        cap_h = max(16.0, math.ceil(cap_font.metrics('linespace') / scale) + 1.0)
        self._text(x + w, y, caption, cap_font, PALETTE['faint'], anchor='ne')
        key = ('gauge-trend', x, y, len(sampled), sampled[-1][1], color)
        self._photos[key] = photo
        tk.Canvas.create_image(
            self, round(x * scale), round((y + cap_h) * scale),
            anchor='nw', image=photo, tags=('content', 'fixed'))

    def _trend(self, x, y, width, height, points, color):
        """Quiet 16px antialiased trend band; the numeric read-outs carry precision."""
        sampled = downsample_series(points, max_points=48)
        if len(sampled) < 2:
            return
        scale = self._scale
        photo = sparkline_photo(
            max(16, int(round(width * scale))),
            max(10, int(round(height * scale))),
            sampled, color, PALETTE['accent_wash'], ss=4,
            line_width=max(1.2, 1.3 * scale), show_dot=True)
        if photo is not None:
            self._photos[('trend', round(x), round(y), color)] = photo
            tk.Canvas.create_image(
                self, round(x * scale), round(y * scale),
                anchor='nw', image=photo, tags=('content', 'fixed'))

    def _gauges(self, y, width, view):
        heading_h, card_h, gap = SECTION_HEADER_HEIGHT, 374, self._dash_gap(width)
        self._heading(y, 'Token 与上下文')
        columns = 2 if width >= 700 else 1
        card_w = max(180.0, (width - (columns - 1) * gap) / columns)
        pad = self._card_pad(width)
        speed = view.get('speed') or {}
        model_basis = (speed.get('basis') == 'model')
        positions = []
        for index, (title, subtitle) in enumerate((
                ('模型输出速度', ''),
                ('上下文占用', ''))):
            row, col = divmod(index, columns)
            x = col * (card_w + gap)
            cy = y + heading_h + row * (card_h + gap)
            positions.append((x, cy))
            side = ('speed', 'context')[index]
            self._card(x, cy, card_w, card_h,
                       fill=ui_demo_style.value(side, 'card', 'color', None),
                       outline=ui_demo_style.value(side, 'card', 'border', None))
            self._text(x + pad, cy + 15, title,
                       self._font('card-title', FONT, TYPE_CARD, 'bold'))
            if subtitle:
                font = self._font('card-note', FONT, TYPE_AUX)
                self._text(x + pad, cy + 36, self._fit(font, subtitle, card_w - 2 * pad),
                           font, PALETTE['faint'])
        tokens = view.get('tokens') or {}
        value = speed.get('tps')
        running = bool(view.get('running'))
        available = bool(speed.get('available')) and RM.is_number(value)
        # Keep the measured token/s peak as a range input only.
        peak = speed.get('peak')
        maximum = self._range_for('live.speed', value, peak)
        size = int(max(150, min(card_h - 96, card_w - 44, 272)))
        left_x, left_y = positions[0]
        dial = self._dial('live.speed', size, 'dial', PALETTE['gauge_primary'],
                          maximum)
        dial.set_value(value if available else None, available)
        generating = bool(speed.get('generating'))
        if self._snap_next:
            dial.snap()
        generating_seconds = speed.get('generating_seconds')
        idle = view.get('idle_seconds')
        still_here = (not RM.is_number(idle)) or idle <= 120.0
        if (running and generating and still_here
                and RM.is_number(generating_seconds)):
            status_text = f'生成中 {generating_seconds:.0f}s'
        elif available and model_basis:
            status_text = '采样' if view.get('source') == 'desktop' else '实测'
        elif available:
            status_text = '吞吐'
        else:
            status_text = '会话已结束' if not running else '等待输出'
        dial.attach(left_x + (card_w - size) / 2, left_y + 54,
                    value_text=fmt_number(value, 1) if available else '—',
                    unit='token/s',
                    status=status_text,
                    labels=[(index / 4.0,
                             RM.tick_text(maximum * index / 4.0,
                                          maximum / 4.0))
                            for index in range(5)])
        latest = speed.get('latest_tps')
        speed_badge = (('实时' if RM.is_number(latest) else '平均')
                       if (available and model_basis)
                       else '吞吐' if available else '—')
        self._badge(left_x + card_w - pad, left_y + 22, speed_badge)
        agent_key = view.get('agent_id') or view.get('run_id') or 'default'
        if card_w >= 430 and available:
            s_pts = list(self._speed_history.get(agent_key) or ())
            if len(s_pts) >= 2:
                vals = [v for _t, v in s_pts]
                cap = f"近 60s · 峰 {max(vals):.0f}"
                self._draw_gauge_trend(
                    left_x + card_w - pad - 104, left_y + 37, 104, 16,
                    s_pts, PALETTE['gauge_primary'], cap)
        self._stat_row(left_x + pad, left_y + card_h - 50,
                       card_w - 2 * pad, (
            ('输出累计', fmt_number(tokens.get('output')), 'text'),
            ('缓存 Token', fmt_number(tokens.get('cached')), 'muted'),
        ))
        ratio = tokens.get('context_ratio')
        window = tokens.get('context_window')
        ctx_source = str(tokens.get('context_window_source') or '').strip()
        used = tokens.get('last_input')
        percent = ratio * 100.0 if RM.is_number(ratio) else None
        fraction = max(0.0, min(1.0, ratio)) if percent is not None else 0.0
        ctx_badge_map = {
            'log': '日志上报',
            'runtime': '运行态',
            'config': '配置',
            'env': '环境变量',
            'error_limit': '报错提取',
            'probed': '主动实测',
            'user_override': '手动校准',
            'endpoint': '目录',
            'compaction': '压缩观测',
            'derived_ratio': '占比反推',
            'reported': '实测',
        }
        ctx_status_map = {
            'log': '日志上报上限',
            'runtime': '按运行态实读',
            'config': '按客户端配置',
            'env': '按环境变量设置',
            'error_limit': '按超限报错提取',
            'probed': '按主动实测上限',
            'user_override': '按手动校准上限',
            'endpoint': '按接口目录上限',
            'compaction': '按压缩观测上限',
            'derived_ratio': '按占比反推上限',
            'reported': '最近一次请求',
        }
        # Same progress ink as the speed dial: only the warning threshold may
        # change the hue, so the two instruments read as one system.
        warning = percent is not None and percent >= 80
        tone = PALETTE['warning'] if warning else PALETTE['gauge_primary']
        right_x, right_y = positions[1]
        ring = self._dial('live.context', size, 'ring', tone, 1.0)
        ring.set_value(fraction if percent is not None else None,
                       percent is not None)
        if self._snap_next:
            ring.snap()
        ring.attach(right_x + (card_w - size) / 2, right_y + 54,
                    value_text=(f'{percent:.1f}%' if percent is not None
                                else '窗口未知'),
                    unit='上下文占用',
                    status=('高占用 · ≥80%' if warning else
                            (ctx_status_map.get(ctx_source, '最近一次请求')
                             if percent is not None else '未获取上限配置')),
                    value_color=(PALETTE['warning'] if warning else None))
        if warning:
            self._badge(right_x + card_w - pad, right_y + 22,
                        '高占用', tone='warning', bg=PALETTE['warning_wash'])
        else:
            self._badge(right_x + card_w - pad, right_y + 22,
                        ctx_badge_map.get(ctx_source, '已获取') if percent is not None else '—')
        if card_w >= 430 and percent is not None:
            c_pts = list(self._ctx_history.get(agent_key) or ())
            if len(c_pts) >= 2:
                self._draw_gauge_trend(
                    right_x + card_w - pad - 104, right_y + 37, 104, 16,
                    c_pts, tone, '近 60s · 80% 线',
                    threshold=0.80, threshold_color=PALETTE['warning'],
                    value_bounds=(0.0, 1.0))
        remaining = (max(0, int(window) - int(used))
                     if window and RM.is_number(used) else None)
        self._stat_row(right_x + pad, right_y + card_h - 50,
                       card_w - 2 * pad, (
            ('已用 Token', fmt_number(used) if RM.is_number(used) else '—',
             'text'),
            ('上下文容量', fmt_number(window) if window else '—', 'muted'),
            ('剩余', fmt_number(remaining) if remaining is not None else '—',
             'muted'),
        ))
        rows = math.ceil(2 / columns)
        return y + heading_h + rows * card_h + (rows - 1) * gap

    def _tools(self, y, width, view):
        tools = view.get('tools') or {}
        finished = tools.get('finished') or 0
        unknown = tools.get('no_effect_unknown') or 0
        specs = (
            {'title': '工具成功率', 'kind': 'percent',
             'value': fmt_percent(tools.get('success_rate')),
             'note': f"{tools.get('success') or 0} / {finished} 次已完成",
             'tone': 'success' if tools.get('success') else 'muted'},
            {'title': '工具失败率', 'kind': 'percent',
             'value': fmt_percent(tools.get('failure_rate')),
             'note': f"{tools.get('failed') or 0} / {finished} 次已完成",
             'tone': 'error' if tools.get('failed') else 'muted'},
            {'title': '工具重复率', 'kind': 'percent',
             'badge': '最近 40 次',
             'value': fmt_percent(tools.get('repeat_rate')),
             'note': (f"{tools.get('repeat') or 0} 次重复 / "
                      f"{tools.get('total') or 0} 次调用"),
             'tone': 'warning' if tools.get('repeat') else 'muted'},
            {'title': '工具无效率', 'kind': 'percent',
             'badge': '估算' if unknown else '',
             'value': fmt_percent(tools.get('no_effect_rate')),
             'note': ((f"{tools.get('no_effect_count') or 0} / "
                       f"{tools.get('total') or 0} 次"
                       + (f' · {unknown} 次不可判定' if unknown else ''))
                      if tools.get('no_effect_rate') is not None else '桌面日志未采集'),
             'tone': ('warning' if tools.get('no_effect_count') else 'muted')},
            {'title': '工具超时率', 'kind': 'percent',
             'value': fmt_percent(tools.get('timeout_rate')),
             'note': ((f"{tools.get('timeout_count') or 0} / "
                       f"{tools.get('total') or 0} 次")
                      if tools.get('timeout_rate') is not None else '桌面日志未采集'),
             'tone': 'error' if tools.get('timeout_count') else 'muted'},
        )
        columns = (5 if width >= 1060 else 3 if width >= 700 else
                   2 if width >= 400 else 1)
        self._heading(y, '工具调用')
        return self._card_grid(y, width, specs, columns, 116)

    def _distribution(self, y, width, view):
        tools = view.get('tools') or {}
        by = {row.get('key'): row for row in tools.get('by_category') or []}
        self._heading(y, '工具依赖分布')
        columns = 2 if width >= 560 else 1
        pad = self._card_pad(width)
        row_h = 54
        rows = math.ceil(len(CATEGORY_ROWS) / columns)
        card_y = y + SECTION_HEADER_HEIGHT
        card_h = 10 + rows * row_h
        self._card(0, card_y, width, card_h)
        top = ' · '.join(f"{item['name']} {item['count']}"
                         for item in (tools.get('by_name') or [])[:3])
        note_font = self._font('note', FONT, TYPE_AUX)
        summary = f"共 {tools.get('total') or 0} 次"
        if top:
            summary += f' · 最多 {top}'
        self._text(width, y + 14,
                   self._fit(note_font, summary, width - 180),
                   note_font, PALETTE['faint'], anchor='e')
        col_w = width / columns
        for index, (key, label) in enumerate(CATEGORY_ROWS):
            row, col = divmod(index, columns)
            x = col * col_w
            cy = card_y + 8 + row * row_h
            data = by.get(key) or {}
            count = data.get('count') or 0
            ratio = data.get('ratio')
            self._text(x + pad, cy + 10, label,
                       self._font('row-label', text_font_family(label), TYPE_AUX, 'bold'))
            self._text(x + col_w - pad, cy + 10,
                       (f'{count} 次 · {ratio:.1f}%' if count and ratio
                        else f'{count} 次'),
                       self._font('row-value', FONT, TYPE_AUX), PALETTE['muted'],
                       anchor='ne')
            bar_w = max(10, col_w - 2 * pad)
            self._bar(x + pad, cy + 34, bar_w, 7, PALETTE['track'])
            if ratio:
                self._bar(x + pad, cy + 34,
                          max(4, bar_w * min(1.0, ratio / 100.0)),
                          7, PALETTE['accent'])
            if row:
                self.create_line(x + 14, cy + 1, x + col_w - 14, cy + 1,
                                 fill=PALETTE['grid'], tags='content')
            self._rows.append((x, cy, x + col_w, cy + row_h, key))
        return card_y + card_h

    def _health(self, y, width, view):
        health = view.get('health') or {}
        idle = health.get('no_progress_seconds')
        if health.get('stalled'):
            tone, note = 'error', '超过 120 秒无新事件'
        elif health.get('waiting') == 'tool':
            tone, note = 'text', '工具执行中'
        elif health.get('waiting') == 'model':
            tone, note = 'text', '模型生成中'
        elif not view.get('running'):
            tone, note = 'muted', '会话已结束'
        else:
            tone, note = 'text', ''
        if (RM.is_number(idle) and idle >= 120 and not health.get('waiting')):
            tone = 'warning'
        state = health.get('loop_state') or 'normal'
        loop_text = {'normal': '正常', 'suspected': '疑似循环',
                     'high': '高风险循环'}.get(state, state)
        loop_tone = {'normal': 'success', 'suspected': 'warning',
                     'high': 'error'}.get(state, 'text')
        specs = (
            {'title': '无进展时长', 'kind': 'timer',
             'value': fmt_seconds(idle) if RM.is_number(idle) else '—',
             'note': note, 'tone': tone},
            {'title': '异常次数', 'value': fmt_number(health.get('errors')),
             'note': (f"{health.get('api_errors')} 次接口异常"
                      if health.get('api_errors') else ''),
             'tone': 'error'},
            {'title': '停滞次数', 'value': fmt_number(health.get('stalls')),
             'note': '' if health.get('stalls') is not None else '桌面日志未采集',
             'tone': 'warning'},
            {'title': '恢复次数',
             'value': fmt_number(health.get('recoveries')),
             'note': '' if health.get('recoveries') is not None else '桌面日志未采集',
             'tone': 'success'},
            {'title': '中断次数',
             'value': fmt_number(health.get('interruptions')),
             'note': '' if health.get('interruptions') is not None else '桌面日志未采集',
             'tone': 'error'},
            {'title': '循环嫌疑', 'kind': 'loop', 'value': loop_text,
             'note': (health.get('loop_reason') or '') if state != 'normal' else '',
             'tone': loop_tone},
        )
        self._heading(y, '运行健康')
        columns = (4 if width >= 1080 else 3 if width >= 700 else
                   2 if width >= 400 else 1)
        return self._card_grid(y, width, specs, columns, 136)

    def _footer(self, y, width, view):
        # Export snapshot pill on the left + honest data-age freshness on the right.
        btn_font = self._font('footer-btn', FONT, TYPE_BADGE, 'bold')
        btn_text = '导出快照 JSON'
        bw = self._measure(btn_font, btn_text) + 20
        self._card(0, y - 3, bw, 22, 11, PALETTE['panel'], PALETTE['border'],
                   shadow=False, matte=PALETTE['bg'])
        self._text(bw / 2.0, y + 8, btn_text, btn_font, PALETTE['muted'], anchor='center')
        self._buttons.append((0, y - 3, bw, y + 19, self._export_live_snapshot))

        self.delete('clock')
        self._clock_y = y
        self._clock = self.create_text(
            width - 2, y + 8, text=self._clock_text(), anchor='e',
            fill=PALETTE['warning'] if (view or {}).get('_stale_error') else PALETTE['faint'],
            font=self._font('clock', FONT_TIMER, TYPE_AUX),
            tags='clock')
        return y + 28

    def _clock_text(self):
        view = self.view or {}
        if view.get('_stale_error'):
            return '采集异常 · 保留上次快照'
        last = view.get('last_event_at')
        poll_ms = view.get('_poll_ms') or 1000
        cadence = f'{poll_ms / 1000:.1f}s' if poll_ms % 1000 else f'{int(poll_ms // 1000)}s'
        if RM.is_number(last) and float(last) > 0:
            stamp = time.strftime('%H:%M:%S', time.localtime(float(last)))
            age = max(0, int(time.time() - float(last)))
            age_txt = f'{age}s 前' if age < 60 else f'{age // 60}m 前'
            return f'最近数据 {stamp}（{age_txt}） · 轮询 {cadence}'
        return f'等待数据 · 轮询 {cadence}'

    def _tick_clock(self):
        if self._clock is None:
            return
        try:
            self.itemconfigure(self._clock, text=self._clock_text())
        except tk.TclError:
            self._clock = None

    # ------------------------------------------------------------------ input
    def _click(self, event):
        x = self.canvasx(event.x) / self._scale
        y = self.canvasy(event.y) / self._scale
        for x0, y0, x1, y1, callback in self._buttons:
            if x0 <= x <= x1 and y0 <= y <= y1 and callable(callback):
                callback()
                return
        for x0, y0, x1, y1, key in self._rows:
            if x0 <= x <= x1 and y0 <= y <= y1:
                service = getattr(self.app, 'live_service', None)
                view = self.view or {}
                calls = (service.tool_calls(view.get('agent_id'), key)
                         if service is not None and hasattr(service, 'tool_calls')
                         else [])
                label = dict(CATEGORY_ROWS).get(key, key)
                ToolCallDialog(self, f'{label} · 真实调用记录', calls)
                return

    def _check_hint(self):
        if self._hint_target and self._hint_target not in self._head_hints:
            self._hide_hint()

    def _hide_hint(self, _event=None):
        if self._hint_after is not None:
            self.after_cancel(self._hint_after)
            self._hint_after = None
        self._hint_target = None
        self._hint.hide()

    def _show_head_hint(self, x_root, y_root):
        self._hint_after = None
        if self._hint_target and self._hint_target in self._head_hints:
            self._hint.show(self._hint_target[-1], x_root, y_root)

    def _motion(self, event):
        x = self.canvasx(event.x) / self._scale
        y = self.canvasy(event.y) / self._scale
        hit = any(x0 <= x <= x1 and y0 <= y <= y1
                  for x0, y0, x1, y1, _cb in self._buttons + self._rows)
        self.configure(cursor='hand2' if hit else '')
        target = next((hint for hint in self._head_hints
                       if hint[0] <= x <= hint[2] and hint[1] <= y <= hint[3]),
                      None)
        if target != self._hint_target:
            self._hide_hint()
            if target is not None:
                self._hint_target = target
                self._hint_after = self.after(320, self._show_head_hint,
                                             event.x_root, event.y_root)
