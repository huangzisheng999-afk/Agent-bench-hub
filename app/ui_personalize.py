"""Personalization module: Live Dual-Dial Stage, Four-Season Theme Colors, and Weather Dress-ups.

Single-Canvas scene with:
- One lifted Hero Live Stage showing the active Season x Weather dual gauges
  plus concise preview controls (pause/resume loop, >=80% warning preview,
  and an optional collapsed-by-default surface token swatch drawer).
- Four-season theme gallery (responsive 4 / 2 / 1 columns, direct-click cards).
- Four weather dress-up gallery (responsive 4 / 2 / 1 columns, direct-click cards).
- Full hover repaint and keyboard focus navigation (Arrow keys + Enter/Space).
"""
from __future__ import annotations

import math
import time
import tkinter as tk

from ui_bars import system_reduced_motion
from ui_canvas_page import CanvasPage
import ui_cloudy as cloudy
from ui_cloudy import CLOUDY, DEFAULT_VARIANT
from ui_gauge_weather import CLEAR_DAY
from ui_rainy import RAINY, RAIN_FPS
import ui_snowy as snowy
from ui_snowy import SNOWY, SNOW_FPS
from ui_precision import (
    Dial, dot_photo, surface_photo, ui_icon_photo,
)
import ui_theme as T
from ui_theme import (
    FONT, FONT_NUM, MONITOR, RADIUS_CARD, TYPE_AUX, TYPE_BADGE, TYPE_BODY,
    TYPE_CARD, TYPE_SECTION, fit_text as _fit, make_font, resolve_font_family,
    snap_scale,
)
from ui_vector import blend
from geo_weather import format_geo_summary
from ui_weather_palette import (
    SEASON_META, SEASON_ORDER, WEATHER_META, WEATHER_ORDER, normalize_season,
)

PALETTE = MONITOR
PREVIEW_LOOP_PERIOD = 3.0
WARNING_PREVIEW_FRACTION = 0.88


def preview_loop_fraction(elapsed_s):
    """Return normalized [0.0, 1.0] sweep progress across a 3.0s 0->max cycle."""
    u = (max(0.0, float(elapsed_s)) % PREVIEW_LOOP_PERIOD) / PREVIEW_LOOP_PERIOD
    if u <= 0.04:
        return 0.0
    if u >= 0.88:
        return 1.0
    return (u - 0.04) / 0.84


class PersonalizeScene(tk.Canvas):
    """Single-Canvas personalization scene with hover and keyboard focus."""

    RESIZE_MS = 40

    def __init__(self, parent, page):
        super().__init__(parent, bg=PALETTE['bg'], highlightthickness=0,
                         borderwidth=0, takefocus=1)
        self.page = page
        self.app = page.app
        self._scale = self._resolve_scale()
        self._width = 0.0
        self._after = None
        self._last_render = 0.0
        self._fonts = {}
        self._photos = {}
        self._photo_width = 0.0
        self._dials = {}
        self._hit_boxes = []
        self._focus_order = []
        self._hover_id = None
        self._focus_id = None
        self._has_focus = False
        self._reduced_motion = system_reduced_motion()
        self._snap_next = True
        self._loop_start = time.monotonic()
        self._paused_frac = 0.406
        self.bind('<Configure>', self._on_configure)
        self.bind('<Map>', self._on_map)
        self.bind('<Button-1>', self._on_click)
        self.bind('<Motion>', self._on_motion)
        self.bind('<Leave>', self._on_leave)
        self.bind('<FocusIn>', self._on_focus_in)
        self.bind('<FocusOut>', self._on_focus_out)
        self.bind('<Left>', lambda _e: self._move_focus(-1))
        self.bind('<Up>', lambda _e: self._move_focus(-1))
        self.bind('<Right>', lambda _e: self._move_focus(1))
        self.bind('<Down>', lambda _e: self._move_focus(1))
        self.bind('<Return>', self._activate_focus)
        self.bind('<space>', self._activate_focus)
        self.bind('<Destroy>', self._on_destroy)

    def _on_destroy(self, _event=None):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        for dial in self._dials.values():
            dial.destroy()
        self._dials.clear()

    def _resolve_scale(self):
        try:
            return snap_scale(float(self.winfo_fpixels('1i')) / 96.0)
        except (tk.TclError, AttributeError):
            return snap_scale(getattr(self.app, 'ui_scale', 1.0))

    def _measure(self, font, text):
        return font.measure(str(text)) / self._scale

    def _fit(self, font, text, width, suffix='…'):
        return _fit(font, text, width, suffix, self._scale)

    def create_text(self, x, y, **kwargs):
        width = kwargs.get('width')
        if width:
            kwargs['width'] = width * self._scale
        return super().create_text(x * self._scale, y * self._scale, **kwargs)

    def create_line(self, *coords, **kwargs):
        if kwargs.get('width'):
            kwargs['width'] = kwargs['width'] * self._scale
        flat = (list(coords[0]) if len(coords) == 1
                and isinstance(coords[0], (list, tuple)) else list(coords))
        return super().create_line(*[v * self._scale for v in flat], **kwargs)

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
              shadow=False, matte=None):
        scale = self._scale
        pw = max(2, int(round(w * scale)))
        ph = max(2, int(round(h * scale)))
        pr = max(0.0, radius * scale)
        fill_c = fill or PALETTE['panel']
        outline_c = outline or PALETTE['border']
        matte_c = matte or PALETTE['bg']
        key = ('card', pw, ph, round(pr, 1), fill_c, outline_c, shadow, matte_c,
               PALETTE['shadow'], round(scale, 3))
        photo = self._photos.get(key)
        if photo is None:
            photo = surface_photo(
                pw, ph, pr, fill_c, outline_c, matte_c,
                PALETTE['shadow'] if shadow else None, dy=2 * scale)
            self._photos[key] = photo
        return tk.Canvas.create_image(
            self, round(x * scale), round(y * scale), anchor='nw', image=photo,
            tags=('content', 'fixed'))

    def _pill(self, x, y, text, font, fill, border, color, height=24,
              padding=18, matte=None, hit=None, icon=None, dot=None, fixed_w=None):
        icon_extra = 18 if icon else (13 if dot else 0)
        width = fixed_w or (self._measure(font, text) + padding + icon_extra)
        is_focused = bool(hit and self._has_focus and self._focus_id == hit)
        is_hovered = bool(hit and self._hover_id == hit)
        draw_fill = blend(fill, PALETTE['raised'], 0.42) if is_hovered else fill
        draw_border = (T.SOURCE_FOCUS if is_focused
                       else blend(border, PALETTE['accent'], 0.45) if is_hovered
                       else border)
        self._card(x, y, width, height, height / 2.0, draw_fill, draw_border,
                   shadow=False, matte=matte or PALETTE['panel'])
        tx = x + width / 2.0
        if icon:
            self._icon(x + 13, y + height / 2.0, icon, 14, color)
            tx = x + (width + 14) / 2.0
        elif dot:
            self._dot(x + 11, y + height / 2.0, 6.5, dot)
            tx = x + (width + 10) / 2.0
        self._text(tx, y + height / 2.0, text, font, color, anchor='center')
        if hit:
            self._register_hit(x, y, width, height, hit)
        return width

    def _dot(self, cx, cy, diameter, fill, ring=None):
        scale = self._scale
        key = ('dot', round(diameter * scale, 1), fill, ring)
        photo = self._photos.get(key)
        if photo is None:
            photo = dot_photo(max(5.0, diameter * scale), fill, ring=ring)
            self._photos[key] = photo
        return tk.Canvas.create_image(
            self, round(cx * scale), round(cy * scale), anchor='center',
            image=photo, tags=('content', 'fixed'))

    def _icon(self, cx, cy, name, size, color):
        scale = self._scale
        px = max(12, int(round(size * scale)))
        key = ('icon', name, px, color)
        photo = self._photos.get(key)
        if photo is None:
            photo = ui_icon_photo(name, px, color)
            self._photos[key] = photo
        return tk.Canvas.create_image(
            self, round(cx * scale), round(cy * scale), anchor='center',
            image=photo, tags=('content', 'fixed'))

    def _text(self, x, y, text, font, fill=None, anchor='nw', width=None):
        return self.create_text(
            x, y, text=text, anchor=anchor, fill=fill or PALETTE['text'],
            font=font, width=width, tags='content')

    def _register_hit(self, x, y, w, h, action):
        self._hit_boxes.append((x, y, x + w, y + h, action))
        if action not in self._focus_order:
            self._focus_order.append(action)

    def _hit_test(self, lx, ly):
        for x0, y0, x1, y1, action in reversed(self._hit_boxes):
            if x0 <= lx <= x1 and y0 <= ly <= y1:
                return action
        return None

    def _on_click(self, event):
        lx = self.canvasx(event.x) / self._scale
        ly = self.canvasy(event.y) / self._scale
        action = self._hit_test(lx, ly)
        if action:
            self._focus_id = action
            self.page.handle_action(action)

    def _on_motion(self, event):
        lx = self.canvasx(event.x) / self._scale
        ly = self.canvasy(event.y) / self._scale
        action = self._hit_test(lx, ly)
        self.configure(cursor='hand2' if action else '')
        if action != self._hover_id:
            self._hover_id = action
            self._schedule_render()

    def _on_leave(self, _event=None):
        changed = self._hover_id is not None
        self._hover_id = None
        self.configure(cursor='')
        if changed:
            self._schedule_render()

    def _on_focus_in(self, _event=None):
        self._has_focus = True
        if self._focus_id not in self._focus_order and self._focus_order:
            self._focus_id = ('season', self.page.active_season)
            if self._focus_id not in self._focus_order:
                self._focus_id = self._focus_order[0]
        self._schedule_render()

    def _on_focus_out(self, _event=None):
        if self._has_focus:
            self._has_focus = False
            self._schedule_render()

    def _move_focus(self, delta):
        if not self._focus_order:
            return 'break'
        self._has_focus = True
        if self._focus_id in self._focus_order:
            idx = self._focus_order.index(self._focus_id)
            self._focus_id = self._focus_order[(idx + delta) % len(self._focus_order)]
        else:
            self._focus_id = self._focus_order[0]
        self._schedule_render()
        return 'break'

    def _activate_focus(self, _event=None):
        if self._focus_id in self._focus_order:
            self.page.handle_action(self._focus_id)
            return 'break'
        return None

    def _on_configure(self, event):
        scale = self._resolve_scale()
        scale_changed = abs(scale - self._scale) > 0.01
        if scale_changed:
            self._scale = scale
            self._fonts.clear()
            self._photos.clear()
            for dial in self._dials.values():
                dial.destroy()
            self._dials.clear()
        logical_w = event.width / self._scale
        if not scale_changed and abs(logical_w - self._width) < 0.5:
            return
        self._width = logical_w
        self._schedule_render()

    def _on_map(self, _event=None):
        if self._width > 1 and (abs(self._width - self._photo_width) > 0.5
                                or not self.find_withtag('content')):
            self._schedule_render()

    def on_show(self):
        if self._width > 1:
            self._snap_next = True
            self._schedule_render()

    def _schedule_render(self):
        if self._after is not None or self._width <= 1:
            return
        elapsed = max(0.0, time.monotonic() - self._last_render)
        delay = max(0, self.RESIZE_MS - int(elapsed * 1000))
        self._after = self.after(delay, self.render)

    def reset_preview_loop(self):
        self._loop_start = time.monotonic()

    def snapshot_pause_fraction(self):
        """Capture current loop progress before pausing so dials freeze cleanly."""
        self._paused_frac = self._preview_fraction()

    def _preview_fraction(self, now=None):
        if self.page.preview_warning:
            return WARNING_PREVIEW_FRACTION
        if self._reduced_motion:
            return 0.406
        if self.page.preview_paused:
            return self._paused_frac
        cur = time.monotonic() if now is None else now
        return preview_loop_fraction(cur - self._loop_start)

    def _mode_status_texts(self, warning):
        if self.page.preview_warning:
            return '高负载预览', '高占用 · ≥80%'
        if self.page.preview_paused or self._reduced_motion:
            return '已暂停', ('高占用 · ≥80%' if warning else '已暂停')
        return '3s 循环预览', ('高占用 · ≥80%' if warning else '3s 循环预览')

    def _apply_preview_state(self, frac):
        warning = frac >= 0.80
        status_s, status_r = self._mode_status_texts(warning)

        speed_dial = self._dials.get('personalize.speed')
        if speed_dial is not None:
            tps = frac * 200.0
            changed = (abs(speed_dial._shown - frac) > 1e-4
                       or abs(speed_dial._target - frac) > 1e-4
                       or not speed_dial.available)
            speed_dial.available = True
            speed_dial.value = tps
            speed_dial._target = frac
            speed_dial._shown = frac
            speed_dial._velocity = 0.0
            speed_dial._settled = True
            if changed:
                speed_dial._pending = True

        ring_dial = self._dials.get('personalize.context')
        if ring_dial is not None:
            tone = PALETTE['warning'] if warning else PALETTE['gauge_primary']
            if ring_dial.color != tone and ring_dial.size:
                ring_dial.configure(
                    ring_dial.size, mode='ring', color=tone, maximum=1.0,
                    logical_size=ring_dial.logical_size,
                    detail_scale=ring_dial.detail_scale)
            if ring_dial._base is None and ring_dial.size:
                ring_dial._build_base()
            changed_r = (abs(ring_dial._shown - frac) > 1e-4
                         or abs(ring_dial._target - frac) > 1e-4
                         or not ring_dial.available)
            ring_dial.available = True
            ring_dial.value = frac
            ring_dial._target = frac
            ring_dial._shown = frac
            ring_dial._velocity = 0.0
            ring_dial._settled = True
            if changed_r:
                ring_dial._pending = True

    def _sync_preview_texts(self, frac):
        warning = frac >= 0.80
        status_s, status_r = self._mode_status_texts(warning)

        speed_dial = self._dials.get('personalize.speed')
        if speed_dial is not None:
            tps = frac * 200.0
            val_text = f'{tps:.1f}'
            if 'value' in speed_dial._texts:
                fill = (snowy.snow_text_ink(
                            available=True, warning=False,
                            value_default=T.GAUGE['value'], warning_ink=PALETTE['warning'])
                        if speed_dial.weather == SNOWY
                        else T.GAUGE['value'])
                self.itemconfigure(speed_dial._texts['value'],
                                   text=val_text, fill=fill)
            if 'status' in speed_dial._texts:
                self.itemconfigure(speed_dial._texts['status'],
                                   text=status_s, fill=T.GAUGE['status'])

        ring_dial = self._dials.get('personalize.context')
        if ring_dial is not None:
            val_text = f'{frac * 100:.1f}%'
            if 'value' in ring_dial._texts:
                fill = (snowy.snow_text_ink(
                            available=True, warning=warning,
                            value_default=T.GAUGE['value'], warning_ink=PALETTE['warning'])
                        if ring_dial.weather == SNOWY
                        else (PALETTE['warning'] if warning else T.GAUGE['value']))
                self.itemconfigure(ring_dial._texts['value'],
                                   text=val_text, fill=fill)
            if 'status' in ring_dial._texts:
                self.itemconfigure(
                    ring_dial._texts['status'],
                    text=status_r,
                    fill=(PALETTE['warning'] if warning else T.GAUGE['status']))

    def advance(self):
        if not self._dials:
            return False
        frac = None if self._reduced_motion else self._preview_fraction()
        if frac is not None:
            self._apply_preview_state(frac)
        active = False
        for dial in self._dials.values():
            if dial.frame():
                active = True
        if frac is not None:
            self._sync_preview_texts(frac)
            if not self.page.preview_paused and not self.page.preview_warning:
                return True
        return active

    def clouds_animating(self):
        return (self.page.active_weather == CLOUDY) and any(
            d.weather == CLOUDY and d._cloud_last_frame is not None
            for d in self._dials.values())

    def rainy_animating(self):
        return (self.page.active_weather == RAINY) and any(
            d.weather == RAINY and d._rain_last_frame is not None
            for d in self._dials.values())

    def snowy_animating(self):
        return (self.page.active_weather == SNOWY) and any(
            d.weather == SNOWY and d._snow_last_frame is not None
            for d in self._dials.values())

    def _dial(self, key, size, mode, color, maximum):
        dial = self._dials.get(key)
        if dial is None:
            dial = Dial(self, self._font_for_dial, PALETTE,
                        reduced_motion=self._reduced_motion)
            dial.demo_side = 'speed' if mode == 'dial' else 'context'
            dial._snow_seed = 307 if mode == 'dial' else 409
            self._dials[key] = dial
        active_w = self.page.active_weather
        weather = (SNOWY if active_w == SNOWY else
                   RAINY if active_w == RAINY else
                   CLOUDY if active_w == CLOUDY else CLEAR_DAY)
        variant = DEFAULT_VARIANT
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

    def _attach_preview_dials(self, speed_pos, ring_pos, size):
        frac = self._preview_fraction()
        tps, available, ratio = frac * 200.0, True, frac
        warning = ratio >= 0.80
        status_s, status_r = self._mode_status_texts(warning)

        speed_dial = self._dial('personalize.speed', size, 'dial',
                                PALETTE['gauge_primary'], 200.0)
        speed_dial.set_value(tps, available)
        speed_dial.snap()
        speed_dial.attach(
            speed_pos[0], speed_pos[1],
            value_text=f'{tps:.1f}', unit='token/s', status=status_s,
            labels=())

        ring_tone = PALETTE['warning'] if warning else PALETTE['gauge_primary']
        ring_dial = self._dial('personalize.context', size, 'ring',
                               ring_tone, 1.0)
        ring_dial.set_value(ratio, available)
        ring_dial.snap()
        ring_dial.attach(
            ring_pos[0], ring_pos[1],
            value_text=f'{ratio * 100:.1f}%', unit='上下文占用', status=status_r,
            value_color=(PALETTE['warning'] if warning else None))

        ds = self._scale
        val_pt = 19 if size >= 180 else 16
        val_f = self._font('pv-val', FONT_NUM, val_pt, 'bold')
        unit_f = self._font('pv-unit', FONT, 9, 'bold')
        stat_f = self._font('pv-stat', FONT, 8)
        for dial, pos, is_ring in ((speed_dial, speed_pos, False),
                                   (ring_dial, ring_pos, True)):
            cx = round((pos[0] + size / 2.0) * ds)
            cy = (pos[1] + size / 2.0) * ds
            val_y = cy + (size * ds) * (-0.06 if is_ring else 0.19)
            unit_y = val_y + 19 * ds
            stat_y = unit_y + 15 * ds
            if 'value' in dial._texts:
                self.itemconfigure(dial._texts['value'], font=val_f)
                tk.Canvas.coords(self, dial._texts['value'], cx, round(val_y))
            if 'unit' in dial._texts:
                self.itemconfigure(dial._texts['unit'], font=unit_f)
                tk.Canvas.coords(self, dial._texts['unit'], cx, round(unit_y))
            if 'status' in dial._texts:
                self.itemconfigure(dial._texts['status'], font=stat_f)
                tk.Canvas.coords(self, dial._texts['status'], cx, round(stat_y))

    def _section_title(self, x, y, title, subtitle='', max_w=800):
        t_font = self._font('sec-t', FONT, TYPE_SECTION, 'bold')
        s_font = self._font('sec-s', FONT, TYPE_AUX)
        self._text(x, y + 12, title, t_font, PALETTE['text'], anchor='w')
        if subtitle:
            sx = x + self._measure(t_font, title) + 12
            avail = max(40, max_w - (sx - x))
            if avail >= 110:
                self._text(sx, y + 13, self._fit(s_font, subtitle, avail),
                           s_font, PALETTE['faint'], anchor='w')

    def _render_signature(self):
        snap = self.page.geo_snapshot or {}
        return (
            round(self._width, 1),
            round(self._scale, 3),
            self.page.active_season,
            self.page.active_weather,
            self.page.cloud_variant,
            self.page.preview_paused,
            self.page.preview_warning,
            self.page.show_tokens,
            self.page.auto_weather_enabled,
            self.page.geo_syncing,
            snap.get('status'),
            snap.get('location_name'),
            snap.get('weather'),
            snap.get('temperature_c'),
            snap.get('updated_at'),
        )

    def render(self, force=True):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        if self._width <= 1:
            return
        sig = self._render_signature()
        if not force and sig == getattr(self, '_rendered_sig', None) and self.find_withtag('content'):
            return
        self._last_render = time.monotonic()
        self._rendered_sig = sig
        width = self._width
        self.configure(bg=PALETTE['bg'])
        self.delete('content')
        if abs(width - self._photo_width) > 0.5:
            self._photos.clear()
            self._photo_width = width
        self._hit_boxes.clear()
        self._focus_order.clear()

        y = self._draw_layout(0, width)
        self._snap_next = False
        self.configure(height=max(1, int(round((y + 18) * self._scale))))
        if hasattr(self.page, '_scroll'):
            self.page._scroll.refresh_bindings()

    # =========================================================================
    # Responsive Single-Canvas Personalization Layout
    # =========================================================================
    def _draw_token_strip(self, x, y, avail_w):
        roles = (
            ('画布', T.ACTIVE_THEME['canvas']),
            ('卡片', T.ACTIVE_THEME['surface']),
            ('侧栏', T.ACTIVE_THEME['sidebar']),
            ('边框', T.ACTIVE_THEME['border']),
            ('底轨', T.ACTIVE_THEME['track']),
            ('主色', PALETTE['accent']),
        )
        cols = 3 if avail_w >= 280 else 2
        gap = 8
        tw = (avail_w - (cols - 1) * gap) / cols
        th = 40
        role_f = self._font('b-tr', FONT, TYPE_BADGE)
        hex_f = self._font('b-th', FONT_NUM, TYPE_BADGE, 'bold')
        for idx, (r_label, r_hex) in enumerate(roles):
            r, c = divmod(idx, cols)
            tx = x + c * (tw + gap)
            ty = y + r * (th + 8)
            self._card(tx, ty, tw, th, 9, fill=PALETTE['raised'],
                       outline=PALETTE['border'], shadow=False,
                       matte=PALETTE['panel'])
            self._card(tx + 7, ty + 7, 24, 24, 6, fill=r_hex,
                       outline=PALETTE['grid_strong'], shadow=False,
                       matte=PALETTE['raised'])
            self._text(tx + 37, ty + 6, r_label, role_f, PALETTE['faint'])
            self._text(tx + 37, ty + 20, r_hex.upper(), hex_f, PALETTE['text'])
        rows = math.ceil(len(roles) / cols)
        return rows * th + max(0, rows - 1) * 8

    def _draw_preview_controls(self, x, y, max_w):
        b_font = self._font('pv-btn', FONT, TYPE_BADGE, 'bold')
        paused = self.page.preview_paused
        warning = self.page.preview_warning
        tokens = self.page.show_tokens
        specs = (
            (('preview', 'toggle_pause'), '继续循环' if paused else '暂停循环', paused),
            (('preview', 'toggle_warning'), '恢复常规' if warning else '告警预览 ≥80%', warning),
            (('preview', 'toggle_tokens'), '收起色值' if tokens else '查看色值', tokens),
        )
        cx, cy = x, y
        row_h = 26
        for action, label, active in specs:
            w = self._measure(b_font, label) + 20
            if cx > x and cx + w > x + max_w:
                cx = x
                cy += row_h + 8
            fill = T.SOURCE_CHIP_SELECTED if active else PALETTE['raised']
            border = T.SOURCE_SELECTION_BORDER if active else PALETTE['border']
            ink = T.SOURCE_SELECTION_INK if active else PALETTE['text']
            self._pill(cx, cy, label, b_font, fill, border, ink,
                       height=row_h, padding=20, matte=PALETTE['panel'], hit=action)
            cx += w + 8
        return cy + row_h - y

    def _draw_layout(self, y, width):
        season_info = SEASON_META[self.page.active_season]
        weather_info = WEATHER_META[self.page.active_weather]
        pad = 22
        stacked_stage = width < 820
        show_tokens = self.page.show_tokens

        # 1. Hero Live Stage (the ONE lifted card on this page)
        if stacked_stage:
            info_w = width - 2 * pad
            controls_h = 26 if info_w >= 330 else 60
            tokens_h = (96 if info_w >= 280 else 144) if show_tokens else 0
            top_h = 70 + controls_h + (tokens_h + 14 if show_tokens else 0)
            g_card_h = 224
            stage_h = top_h + 16 + g_card_h + 16
            self._card(0, y, width, stage_h, shadow=True)

            h_font = self._font('b-hero', FONT, TYPE_SECTION, 'bold')
            hero_title = f"{season_info['name']}  /  {weather_info['title']}"
            self._text(pad, y + 20, self._fit(h_font, hero_title, info_w),
                       h_font, PALETTE['text'])

            used_ctrl_h = self._draw_preview_controls(pad, y + 54, info_w)
            if show_tokens:
                self._draw_token_strip(pad, y + 54 + used_ctrl_h + 14, info_w)

            div_y = y + top_h
            self.create_line(pad, div_y, width - pad, div_y,
                             fill=PALETTE['grid'], tags='content')

            g_gap = 14
            g_card_w = (width - 2 * pad - g_gap) / 2.0
            dial_size = min(176, int(g_card_h - 46), int(g_card_w - 28))
            gy = div_y + 14
            mode_note = ('告警预览' if self.page.preview_warning
                         else '已暂停' if self.page.preview_paused else '3s 循环')
            for idx, g_title in enumerate(('模型输出速度', '上下文占用')):
                gx = pad + idx * (g_card_w + g_gap)
                self._card(gx, gy, g_card_w, g_card_h, 12,
                           fill=PALETTE['panel'], outline=PALETTE['border'],
                           shadow=False, matte=PALETTE['panel'])
                self._text(gx + 14, gy + 12, g_title,
                           self._font('b-gt', FONT, TYPE_CARD, 'bold'))
                self._text(gx + g_card_w - 14, gy + 14, mode_note,
                           self._font('b-gs', FONT, TYPE_BADGE), PALETTE['faint'],
                           anchor='ne')
            s_dx = pad + (g_card_w - dial_size) / 2.0
            r_dx = pad + g_card_w + g_gap + (g_card_w - dial_size) / 2.0
            self._attach_preview_dials((s_dx, gy + 36), (r_dx, gy + 36), dial_size)
        else:
            left_panel_w = max(318, min(392, round(width * 0.34)))
            stage_h = 264 if show_tokens else 236
            self._card(0, y, width, stage_h, shadow=True)

            info_w = left_panel_w - 14
            h_font = self._font('b-hero', FONT, TYPE_SECTION, 'bold')
            hero_title = f"{season_info['name']}  /  {weather_info['title']}"
            self._text(pad, y + 26, self._fit(h_font, hero_title, info_w),
                       h_font, PALETTE['text'])

            ctrl_y = y + 66
            used_ctrl_h = self._draw_preview_controls(pad, ctrl_y, info_w)
            if show_tokens:
                self._draw_token_strip(pad, ctrl_y + used_ctrl_h + 16, info_w)

            self.create_line(left_panel_w + pad, y + 18, left_panel_w + pad,
                             y + stage_h - 18, fill=PALETTE['grid'], tags='content')

            stage_rx = left_panel_w + pad + 20
            stage_rw = width - stage_rx - 20
            g_gap = 16
            g_card_w = (stage_rw - g_gap) / 2.0
            g_card_h = stage_h - 32
            dial_size = min(182, int(g_card_h - 42), int(g_card_w - 32))
            mode_note = ('告警预览' if self.page.preview_warning
                         else '已暂停' if self.page.preview_paused else '3s 循环')

            for idx, g_title in enumerate(('模型输出速度', '上下文占用')):
                gx = stage_rx + idx * (g_card_w + g_gap)
                gy = y + 16
                self._card(gx, gy, g_card_w, g_card_h, 12,
                           fill=PALETTE['panel'], outline=PALETTE['border'],
                           shadow=False, matte=PALETTE['panel'])
                self._text(gx + 16, gy + 12, g_title,
                           self._font('b-gt', FONT, TYPE_CARD, 'bold'))
                self._text(gx + g_card_w - 16, gy + 14, mode_note,
                           self._font('b-gs', FONT, TYPE_BADGE), PALETTE['faint'],
                           anchor='ne')

            dial_y = y + 16 + max(34, (g_card_h - dial_size) / 2.0 + 10)
            s_dx = stage_rx + (g_card_w - dial_size) / 2.0
            r_dx = stage_rx + g_card_w + g_gap + (g_card_w - dial_size) / 2.0
            self._attach_preview_dials((s_dx, dial_y), (r_dx, dial_y), dial_size)

        # 2. Local Geolocation Season & Weather Auto-Switch Strip
        geo_y = y + stage_h + 16
        geo_h = self._draw_geo_auto_bar(0, geo_y, width)

        # 3. Four-Season Theme Colors (Responsive 4 / 2 / 1 columns)
        sec1_y = geo_y + geo_h + 18
        self._section_title(0, sec1_y, '四季主题色', '', width)
        row1_y = sec1_y + 30
        c_gap = 14
        s_cols = 4 if width >= 860 else (2 if width >= 480 else 1)
        s_w = (width - (s_cols - 1) * c_gap) / s_cols
        s_h = 84
        for idx, s_key in enumerate(SEASON_ORDER):
            r, c = divmod(idx, s_cols)
            sx = c * (s_w + c_gap)
            sy = row1_y + r * (s_h + 12)
            self._draw_season_card(sx, sy, s_w, s_h, s_key)
        s_rows = math.ceil(len(SEASON_ORDER) / s_cols)
        sec1_bottom = row1_y + s_rows * s_h + max(0, s_rows - 1) * 12

        # 4. Weather Dress-ups (Responsive 4 / 2 / 1 columns)
        sec2_y = sec1_bottom + 20
        self._section_title(0, sec2_y, '天气装扮', '', width)
        row2_y = sec2_y + 30
        w_cols = s_cols
        w_w = (width - (w_cols - 1) * c_gap) / w_cols
        w_h = 80
        for idx, w_key in enumerate(WEATHER_ORDER):
            r, c = divmod(idx, w_cols)
            wx = c * (w_w + c_gap)
            wy = row2_y + r * (w_h + 12)
            self._draw_active_weather_card(wx, wy, w_w, w_h, w_key)
        w_rows = math.ceil(len(WEATHER_ORDER) / w_cols)
        return row2_y + w_rows * w_h + max(0, w_rows - 1) * 12

    def _draw_geo_auto_bar(self, x, y, width):
        auto_on = self.page.auto_weather_enabled
        syncing = self.page.geo_syncing
        snap = self.page.geo_snapshot
        narrow = width < 760
        h = 98 if narrow else 66
        fill = (blend(PALETTE['panel'], PALETTE['accent_wash'], 0.24)
                if auto_on else PALETTE['panel'])
        border = PALETTE['accent'] if auto_on else PALETTE['border']
        self._card(x, y, width, h, RADIUS_CARD, fill=fill, outline=border, shadow=False)

        pad = 16
        t_font = self._font('geo-t', FONT, TYPE_CARD, 'bold')
        b_font = self._font('geo-b', FONT, TYPE_BADGE, 'bold')
        s_font = self._font('geo-s', FONT, TYPE_AUX)

        icon_color = PALETTE['accent_text'] if auto_on else PALETTE['muted']
        self._icon(x + pad + 8, y + 21, 'pin', 16, icon_color)
        title = '跟随本机位置自动切换'
        self._text(x + pad + 22, y + 21, title, t_font, PALETTE['text'], anchor='w')

        if syncing:
            badge_txt = '定位同步中…'
            b_fill, b_border, b_ink = (
                T.SOURCE_CHIP_SELECTED, T.SOURCE_SELECTION_BORDER, T.SOURCE_SELECTION_INK)
        elif auto_on:
            if snap and snap.get('status') in ('offline', 'partial'):
                badge_txt = '离线仅季节'
                b_fill, b_border, b_ink = PALETTE['raised'], PALETTE['border'], PALETTE['muted']
            else:
                badge_txt = '自动跟随中'
                b_fill, b_border, b_ink = (
                    T.SOURCE_CHIP_SELECTED, T.SOURCE_SELECTION_BORDER, T.SOURCE_SELECTION_INK)
        else:
            badge_txt = '已手动切换'
            b_fill, b_border, b_ink = PALETTE['raised'], PALETTE['border'], PALETTE['muted']

        title_end = x + pad + 22 + self._measure(t_font, title) + 10
        bw = self._measure(b_font, badge_txt) + 14
        if title_end + bw < x + width - pad:
            self._pill(title_end, y + 11, badge_txt, b_font,
                       b_fill, b_border, b_ink,
                       height=20, padding=14, fixed_w=bw, matte=fill)

        sync_lbl = '同步中…' if syncing else '立即定位同步'
        toggle_lbl = '自动跟随：已开启' if auto_on else '开启自动跟随'
        sync_w = self._measure(b_font, sync_lbl) + 22
        toggle_w = self._measure(b_font, toggle_lbl) + 22

        summary = format_geo_summary(snap, auto_enabled=auto_on, syncing=syncing)
        if narrow:
            sub_w = max(80, width - 2 * pad)
            self._text(x + pad, y + 42, self._fit(s_font, summary, sub_w),
                       s_font, PALETTE['muted'], anchor='w')
            btn_y = y + 60
            self._pill(x + pad, btn_y, sync_lbl, b_font,
                       PALETTE['raised'], PALETTE['border'], PALETTE['text'],
                       height=26, padding=22, fixed_w=sync_w, matte=fill,
                       hit=('geo', 'sync_now'))
            t_fill = T.SOURCE_CHIP_SELECTED if auto_on else PALETTE['raised']
            t_border = T.SOURCE_SELECTION_BORDER if auto_on else PALETTE['border']
            t_ink = T.SOURCE_SELECTION_INK if auto_on else PALETTE['text']
            self._pill(x + pad + sync_w + 8, btn_y, toggle_lbl, b_font,
                       t_fill, t_border, t_ink,
                       height=26, padding=22, fixed_w=toggle_w, matte=fill,
                       hit=('geo', 'toggle_auto'))
        else:
            right_w = sync_w + 8 + toggle_w
            sub_w = max(100, width - 2 * pad - right_w - 16)
            self._text(x + pad, y + 46, self._fit(s_font, summary, sub_w),
                       s_font, PALETTE['muted'], anchor='w')
            btn_y = y + (h - 26) / 2.0
            tx = x + width - pad - toggle_w
            sx = tx - 8 - sync_w
            self._pill(sx, btn_y, sync_lbl, b_font,
                       PALETTE['raised'], PALETTE['border'], PALETTE['text'],
                       height=26, padding=22, fixed_w=sync_w, matte=fill,
                       hit=('geo', 'sync_now'))
            t_fill = T.SOURCE_CHIP_SELECTED if auto_on else PALETTE['raised']
            t_border = T.SOURCE_SELECTION_BORDER if auto_on else PALETTE['border']
            t_ink = T.SOURCE_SELECTION_INK if auto_on else PALETTE['text']
            self._pill(tx, btn_y, toggle_lbl, b_font,
                       t_fill, t_border, t_ink,
                       height=26, padding=22, fixed_w=toggle_w, matte=fill,
                       hit=('geo', 'toggle_auto'))
        return h

    def _draw_season_card(self, x, y, w, h, s_key):
        info = SEASON_META[s_key]
        action = ('season', s_key)
        selected = (self.page.active_season == s_key)
        hovered = (self._hover_id == action)
        focused = (self._has_focus and self._focus_id == action)

        if selected:
            fill = blend(PALETTE['panel'], info['base']['sidebar'], 0.28)
            border = T.SOURCE_FOCUS if focused else info['monitor']['accent']
        elif hovered:
            fill = blend(PALETTE['panel'], PALETTE['raised'], 0.55)
            border = T.SOURCE_FOCUS if focused else blend(PALETTE['border'], info['monitor']['accent'], 0.45)
        else:
            fill = PALETTE['panel']
            border = T.SOURCE_FOCUS if focused else PALETTE['border']

        self._card(x, y, w, h, RADIUS_CARD, fill=fill, outline=border, shadow=False)
        self._register_hit(x, y, w, h, action)

        pad = 16
        t_font = self._font('sb-t', FONT, TYPE_CARD, 'bold')
        self._icon(x + pad + 7, y + 22, 'leaf', 15, info['monitor']['accent'])
        self._text(x + pad + 20, y + 22, info['name'], t_font,
                   PALETTE['text'], anchor='w')

        if selected:
            b_font = self._font('sb-b', FONT, TYPE_BADGE, 'bold')
            bw = self._measure(b_font, '使用中') + 14
            self._pill(x + w - pad - bw, y + 12, '使用中', b_font,
                       info['base']['track'], info['monitor']['accent'],
                       info['monitor']['accent_text'],
                       height=20, padding=14, fixed_w=bw, matte=fill)

        rib_y = y + 46
        seg_w = (w - 2 * pad - 4 * 5) / 5.0
        for i, hex_c in enumerate(info['swatches']):
            sx = x + pad + i * (seg_w + 5)
            self._card(sx, rib_y, seg_w, 22, 6, fill=hex_c,
                       outline=info['base']['border'], shadow=False, matte=fill)

    def _draw_active_weather_card(self, x, y, w, h, w_key):
        info = WEATHER_META[w_key]
        action = ('weather', w_key)
        selected = (self.page.active_weather == w_key)
        hovered = (self._hover_id == action)
        focused = (self._has_focus and self._focus_id == action)

        if selected:
            fill = blend(PALETTE['panel'], PALETTE['accent_wash'], 0.35)
            border = T.SOURCE_FOCUS if focused else PALETTE['accent']
        elif hovered:
            fill = blend(PALETTE['panel'], PALETTE['raised'], 0.55)
            border = T.SOURCE_FOCUS if focused else blend(PALETTE['border'], PALETTE['accent'], 0.45)
        else:
            fill = PALETTE['panel']
            border = T.SOURCE_FOCUS if focused else PALETTE['border']

        self._card(x, y, w, h, RADIUS_CARD, fill=fill, outline=border, shadow=False)
        self._register_hit(x, y, w, h, action)

        pad = 16
        self._icon(x + pad + 9, y + 24, info['icon'], 18,
                   PALETTE['accent_text'] if selected else info['accent'])
        t_font = self._font('wa-t', FONT, TYPE_CARD, 'bold')
        b_font = self._font('wa-b', FONT, TYPE_BADGE, 'bold')
        bw = (self._measure(b_font, '使用中') + 14) if selected else 0
        title_room = max(60, w - 2 * pad - 24 - (bw + 8 if bw else 0))
        self._text(x + pad + 24, y + 24, self._fit(t_font, info['title'], title_room),
                   t_font, PALETTE['text'], anchor='w')

        if selected:
            self._pill(x + w - pad - bw, y + 13, '使用中', b_font,
                       T.SOURCE_CHIP_SELECTED, T.SOURCE_SELECTION_BORDER,
                       T.SOURCE_SELECTION_INK,
                       height=20, padding=14, fixed_w=bw, matte=fill)

        s_font = self._font('wa-s', FONT, TYPE_AUX)
        body_w = max(80, w - 2 * pad)
        self._text(x + pad, y + 48, info['summary'], s_font, PALETTE['muted'], width=body_w)


class PersonalizePage(tk.Frame):
    """Sidebar Personalization module with live dual-dial stage and theme galleries."""

    ANIM_MS = 33

    def __init__(self, parent, app, **_kwargs):
        super().__init__(parent, bg=PALETTE['bg'])
        self.app = app
        self.visible = False
        self._anim_after = None
        self._cloud_beat = (None, None)
        self._local_paused = False
        self._local_warning = False
        self._local_show_tokens = False
        self._scroll = CanvasPage(self, background=PALETTE['bg'])
        self._scroll.pack(fill='both', expand=True)
        self.scene = PersonalizeScene(self._scroll.canvas, self)
        self._scroll.add('personalize', self.scene, y=0)
        self._scroll.show('personalize')
        self._scroll.refresh_bindings()

    @property
    def preview_paused(self):
        return bool(getattr(self.app, '_personalize_paused', self._local_paused))

    @preview_paused.setter
    def preview_paused(self, value):
        flag = bool(value)
        self._local_paused = flag
        if hasattr(self.app, '_personalize_paused'):
            self.app._personalize_paused = flag

    @property
    def preview_warning(self):
        return bool(getattr(self.app, '_personalize_warning', self._local_warning))

    @preview_warning.setter
    def preview_warning(self, value):
        flag = bool(value)
        self._local_warning = flag
        if hasattr(self.app, '_personalize_warning'):
            self.app._personalize_warning = flag

    @property
    def show_tokens(self):
        return bool(getattr(self.app, '_personalize_show_tokens', self._local_show_tokens))

    @show_tokens.setter
    def show_tokens(self, value):
        flag = bool(value)
        self._local_show_tokens = flag
        if hasattr(self.app, '_personalize_show_tokens'):
            self.app._personalize_show_tokens = flag

    @property
    def active_season(self):
        return normalize_season(getattr(self.app, '_theme_season', T.ACTIVE_SEASON))

    @property
    def active_weather(self):
        mode = getattr(self.app, '_weather_mode', None)
        if mode in (CLEAR_DAY, CLOUDY, RAINY, SNOWY):
            return mode
        variant = getattr(self.app, '_cloud_variant', None)
        if variant is not None:
            return CLOUDY
        return (T.ACTIVE_WEATHER
                if T.ACTIVE_WEATHER in (CLEAR_DAY, CLOUDY, RAINY, SNOWY)
                else CLEAR_DAY)

    @property
    def cloud_variant(self):
        return DEFAULT_VARIANT if self.active_weather == CLOUDY else None

    @property
    def auto_weather_enabled(self):
        return bool(getattr(self.app, '_auto_weather_enabled', False))

    @property
    def geo_snapshot(self):
        return getattr(self.app, '_geo_weather_snapshot', None)

    @property
    def geo_syncing(self):
        return bool(getattr(self.app, '_geo_weather_syncing', False))

    def handle_action(self, action):
        kind = action[0]
        if kind == 'season':
            season_key = normalize_season(action[1])
            if season_key == self.active_season and not self.auto_weather_enabled:
                return
            self.app.apply_personalization(
                season=season_key,
                weather=self.active_weather,
                cloud_variant=DEFAULT_VARIANT if self.active_weather == CLOUDY else None)
        elif kind == 'weather':
            w_key = action[1]
            if w_key not in (CLEAR_DAY, CLOUDY, RAINY, SNOWY):
                return
            if w_key == self.active_weather and not self.auto_weather_enabled:
                return
            variant = DEFAULT_VARIANT if w_key == CLOUDY else None
            self.app.apply_personalization(
                season=self.active_season,
                weather=w_key,
                cloud_variant=variant)
        elif kind == 'geo':
            cmd = action[1]
            if cmd == 'toggle_auto':
                if hasattr(self.app, 'set_auto_weather'):
                    self.app.set_auto_weather(not self.auto_weather_enabled, sync_now=True)
            elif cmd == 'sync_now':
                if not self.auto_weather_enabled and hasattr(self.app, 'set_auto_weather'):
                    self.app.set_auto_weather(True, sync_now=True)
                elif hasattr(self.app, 'sync_geo_weather'):
                    self.app.sync_geo_weather(reason='manual')
        elif kind == 'preview':
            cmd = action[1]
            if cmd == 'toggle_pause':
                if not self.preview_paused:
                    self.scene.snapshot_pause_fraction()
                    self.preview_paused = True
                else:
                    self.preview_paused = False
                    self.preview_warning = False
                    self.scene.reset_preview_loop()
            elif cmd == 'toggle_warning':
                self.preview_warning = not self.preview_warning
                if not self.preview_warning:
                    self.preview_paused = False
                    self.scene.reset_preview_loop()
            elif cmd == 'toggle_tokens':
                self.show_tokens = not self.show_tokens
            self.scene.render()
            self._schedule_anim()

    def refresh(self, force=True):
        self.scene.render(force=force)
        self._scroll.refresh_bindings()
        self._schedule_anim()

    def start(self):
        self._schedule_anim()

    def stop(self):
        if self._anim_after is not None:
            try:
                self.after_cancel(self._anim_after)
            except tk.TclError:
                pass
            self._anim_after = None

    def set_visible(self, visible):
        visible = bool(visible)
        if visible == self.visible:
            return
        self.visible = visible
        if visible:
            if not self.scene.find_withtag('content'):
                self.scene.reset_preview_loop()
                self.scene._snap_next = True
                self.scene.render(force=True)
                self._scroll.refresh_bindings()
            else:
                self.scene.render(force=False)
            self._schedule_anim()
        else:
            self.stop()

    def set_window_active(self, active):
        """Suspend preview dial & weather loop timers when window is minimized."""
        if not self.visible:
            return
        if active:
            if self._anim_after is None:
                self._schedule_anim()
        else:
            self.stop()

    def _schedule_anim(self):
        if self._anim_after is None and self.visible:
            is_cloud = self.scene.clouds_animating()
            is_rain = self.scene.rainy_animating()
            is_snow = self.scene.snowy_animating()
            loop_active = (not self.scene._reduced_motion
                           and not self.preview_paused
                           and not self.preview_warning)
            if is_cloud or is_rain or is_snow or loop_active:
                now = time.monotonic()
                fps = (cloudy.target_fps() if is_cloud else RAIN_FPS if is_rain
                       else SNOW_FPS if is_snow else 60)
                step = 1.0 / fps
                deadline, prev_step = self._cloud_beat
                if deadline is None or step != prev_step:
                    deadline = now
                deadline += step
                if deadline <= now:
                    deadline += (math.floor((now - deadline) / step) + 1) * step
                self._cloud_beat = (deadline, step)
                delay = max(1, round((deadline - now) * 1000))
            else:
                self._cloud_beat = (None, None)
                delay = self.ANIM_MS
            self._anim_after = self.after(delay, self._anim_tick)

    def _anim_tick(self):
        self._anim_after = None
        if not self.visible or getattr(self.app, '_closing', False):
            return
        try:
            active = bool(self.scene.advance())
        except tk.TclError:
            active = False
        if active:
            self._schedule_anim()
        else:
            self._cloud_beat = (None, None)
