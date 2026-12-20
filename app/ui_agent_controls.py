"""Small, bounded canvas controls used by the Agent Monitor page."""
from __future__ import annotations

import math
import time
import tkinter as tk
import tkinter.font as tkfont

from ui_bars import _unit_bezier, system_reduced_motion
from ui_precision import spinner_photo, surface_photo, ui_icon_photo
import ui_theme as T
from ui_theme import (FONT, FONT_NUM, MOTION_CONTROL, MONITOR as PALETTE,
                      TABS_SLIDE_EASE, TABS_SLIDE_MS, make_font,
                      text_font_family)
from ui_vector import blend
from ui_widgets import SoftScrollbar

_ease_tab_slide = _unit_bezier(*TABS_SLIDE_EASE)


def line_icon(canvas, name, x, y, size, color, tags=()):
    """Draw a 4x supersampled icon at physical canvas coordinates."""
    cache = getattr(canvas, '_aa_icon_cache', None)
    if cache is None:
        cache = {}
        canvas._aa_icon_cache = cache
    key = (name, round(float(size)), str(color))
    photo = cache.get(key)
    if photo is None:
        photo = ui_icon_photo(name, size, color)
        cache[key] = photo
    holder = getattr(canvas, '_aa_icon_refs', None)
    if holder is None:
        holder = []
        canvas._aa_icon_refs = holder
    holder.append(photo)
    if len(holder) > 128:
        del holder[:64]
    return tk.Canvas.create_image(canvas, round(x), round(y), image=photo,
                                  anchor='nw', tags=tags)


class CapsuleRail(tk.Frame):
    """Fixed-size pills in a clipped horizontal viewport; no overflow menu.

    The rail is a single tab stop. Arrow keys / Home / End select a choice,
    and its full label is always brought into view. A mouse, trackpad or the
    scrollbar can inspect the remaining choices without changing the filter.
    """
    def __init__(self, parent, select, scale, *, surface=None, height=32,
                 joined=False, single=False, icon=None, size=10, scroll=True, counted=False):
        surface = T.BG if surface is None else surface
        super().__init__(parent, bg=surface)
        self._surface = surface
        self._select = select
        self._scale = scale
        self._height = round(height * scale)
        self._joined = joined
        self._single = single
        self._icon = icon
        self._reduced = system_reduced_motion()
        self._font = make_font(root=self, family=FONT, size=size)
        self._strong_font = make_font(root=self, family=FONT, size=size, weight='bold')
        self._latin_font = make_font(root=self, family=FONT_NUM, size=size)
        self._latin_strong = make_font(root=self, family=FONT_NUM, size=size, weight='bold')
        self._counts = {}
        self._count_font = make_font(root=self, family=FONT_NUM, size=size, weight='bold')
        self._count_room = self._count_font.measure('000') if counted else 0
        self._choices = ()
        self._items = {}
        self._active = self._hover = self._pressed = None
        self._focused = False
        self._track = 1
        self._full_width = 1
        self._motions = {}
        self._after = None
        self._pill_item = None
        self._pill_photo = None
        self._pill_rect = None
        self._pill_anim = None
        self._pill_after = None
        self._busy = False
        self._busy_label = None
        self._spin_phase = 0
        self._spin_after = None
        self._spin_photos = {}
        self._wheel_delta = 0
        self.canvas = tk.Canvas(self, bg=surface, width=1, height=self._height,
                                borderwidth=0, highlightthickness=0, takefocus=1)
        self.canvas.pack(fill='x')
        self.bar = None
        if scroll:
            h = round(8 * scale)
            self._gutter = tk.Frame(self, height=h, bg=surface)
            self._gutter.pack(fill='x', pady=(round(1 * scale), 0))
            self.bar = SoftScrollbar(self._gutter, orient='horizontal', thickness=h,
                                      track=surface, command=self.canvas.xview)
            self.bar.configure(takefocus=0)
            self.canvas.configure(xscrollcommand=self._scroll_state)
        for event, handler in (
            ('<Configure>', self._resize), ('<Map>', self._resize),
            ('<Enter>', self._move), ('<Motion>', self._move),
            ('<Leave>', self._leave), ('<ButtonPress-1>', self._press),
            ('<ButtonRelease-1>', self._release),
            ('<MouseWheel>', self._wheel), ('<Shift-MouseWheel>', self._wheel),
            ('<FocusIn>', lambda _: self._focus(True)),
            ('<FocusOut>', lambda _: self._focus(False)),
            ('<Left>', lambda _: self._key(-1)), ('<Right>', lambda _: self._key(1)),
            ('<Home>', lambda _: self._key(None)), ('<End>', lambda _: self._key(None, last=True)),
            ('<Return>', self._activate_focused), ('<space>', self._activate_focused),
        ):
            self.canvas.bind(event, handler)
        self.bind('<Destroy>', lambda _: self._cancel(), add='+')

    @property
    def options(self):
        return self._choices

    def _scroll_state(self, low, high):
        self.bar.set(low, high)
        if float(high) - float(low) < .99999:
            if not self.bar.winfo_manager():
                self.bar.place(x=0, y=0, relwidth=1, relheight=1)
        elif self.bar.winfo_manager():
            self.bar.place_forget()

    @staticmethod
    def _count_text(value):
        return '—' if value is None else f'{value:,}'

    def set_options(self, options, active, counts=None):
        options = tuple(options)
        counts = counts or {}
        room = self._count_room
        if room:
            self._count_room = max((room, *(self._count_font.measure(self._count_text(v))
                                            for v in counts.values())))
        if options == self._choices and room == self._count_room:
            self.set_active(active)
            if counts != self._counts:
                for key, item in self._items.items():
                    if item['count'] is not None and self._counts.get(key) != counts[key]:
                        self.canvas.itemconfigure(item['count'], text=self._count_text(counts[key]))
                self._counts = counts
            return
        self._counts = counts
        left = self.canvas.canvasx(0)
        self._cancel()
        self._choices = options
        self._active = active
        self._hover = self._pressed = None
        self.canvas.delete('all')
        self._items.clear()
        scale = self._scale
        inset = round(3 * scale) if self._joined else 1
        gap = round((2 if self._joined else 7) * scale)
        y0, y1 = inset, self._height - inset
        x = inset
        if self._joined:
            self._track_item = self.canvas.create_image(0, 0, anchor='nw')
            self._pill_item = self.canvas.create_image(0, 0, anchor='nw', state='hidden')
        else:
            self._pill_item = None
            self._pill_rect = None
        count_gap = round(6 * scale) + self._count_room if self._count_room else 0
        for key, label in options:
            icon_space = round(22 * scale) if self._icon else 0
            f_reg, f_bold = self._fonts_for(label)
            text_width = max(f_reg.measure(label), f_bold.measure(label))
            w = max(round(42 * scale), text_width + round((22 if self._joined else 26) * scale)
                    + icon_space + count_gap)
            bg_id = self.canvas.create_image(x, y0, anchor='nw')
            cx, cy = x + w / 2, self._height / 2
            glyph = f'glyph:{key}'
            if self._icon:
                glyph_id = line_icon(self.canvas, self._icon, x + round(12 * scale),
                                     cy - 8 * scale, 16 * scale, PALETTE['accent_text'], glyph)
            else:
                glyph_id = None
            label_id = self.canvas.create_text(cx + (icon_space - count_gap) / 2,
                                               cy, text=label, font=f_reg)
            count_id = (self.canvas.create_text(x + w - 12 * scale, cy,
                                                text=self._count_text(counts[key]), anchor='e',
                                                font=self._count_font)
                        if self._count_room else None)
            self._items[key] = {'box': (x, y0, x + w, y1), 'bg': bg_id,
                                'glyph': glyph_id, 'glyph_pos': (x + round(12 * scale), cy - 8 * scale),
                                'label': label_id, 'label_text': label,
                                'idle_label': label,
                                'count': count_id, 'col': self._colors(key)}
            self._paint(key, self._items[key]['col'])
            x += w + gap
        self._full_width = max(1, x - gap + inset) if options else 1
        if self._joined:
            self._track_photo = surface_photo(
                self._full_width, self._height, self._height / 2,
                PALETTE['chip'], PALETTE['border'], self._surface)
            self.canvas.itemconfigure(self._track_item, image=self._track_photo)
            self._snap_sliding_pill()
        if self._joined or self._single:
            self.canvas.configure(width=self._full_width)
        self._set_region(self.canvas.winfo_width())
        self.canvas.xview_moveto(left / self._track)
        self.reveal(active)

    def set_active(self, active):
        if active != self._active:
            old, self._active = self._active, active
            if self._joined:
                self._slide_pill(old, active)
            self._retarget(old, active)
            self.reveal(active)

    def _set_region(self, width):
        self._track = max(1, width, self._full_width)
        self.canvas.configure(scrollregion=(0, 0, self._track, self._height))

    def _resize(self, event):
        self._set_region(event.width if event.type == tk.EventType.Configure
                         else self.canvas.winfo_width())
        self.reveal(self._active)

    def reveal(self, key):
        if key not in self._items:
            return
        width = self.canvas.winfo_width()
        if width <= 1:
            return
        x0, _y0, x1, _y1 = self._items[key]['box']
        left = self.canvas.canvasx(0)
        if x0 < left + 1:
            self.canvas.xview_moveto((x0 - 1) / self._track)
        elif x1 > left + width - 1:
            self.canvas.xview_moveto((x1 + 1 - width) / self._track)

    def set_busy(self, busy, label=None):
        """Show tactile spinning feedback on single-action pills without layout shift."""
        flag = bool(busy)
        if flag == self._busy and (not flag or label == self._busy_label):
            return
        self._busy = flag
        self._busy_label = label if flag else None
        if not self._items:
            return
        key = next(iter(self._items))
        item = self._items[key]
        if flag:
            if label:
                self.canvas.itemconfigure(item['label'], text=label)
            self._spin_phase = 0
            self._paint(key, self._colors(key))
            self._paint_busy_glyph(item)
            if not self._reduced and self.winfo_exists():
                if self._spin_after is not None:
                    try:
                        self.after_cancel(self._spin_after)
                    except tk.TclError:
                        pass
                self._spin_after = self.after(62, self._spin_tick)
        else:
            if self._spin_after is not None:
                try:
                    self.after_cancel(self._spin_after)
                except tk.TclError:
                    pass
                self._spin_after = None
            self.canvas.itemconfigure(item['label'], text=item.get('idle_label', item['label_text']))
            self._restore_idle_glyph(item)
            self._paint(key, self._colors(key))

    def _paint_busy_glyph(self, item):
        glyph_id = item.get('glyph')
        if glyph_id is None or not self.canvas.winfo_exists():
            return
        sz = max(12, round(15 * self._scale))
        color = T.SOURCE_SELECTION_INK
        key = (sz, color, T.BORDER_STRONG, self._spin_phase)
        photo = self._spin_photos.get(key)
        if photo is None:
            photo = spinner_photo(sz, color, track_color=T.BORDER_STRONG,
                                  phase=self._spin_phase, steps=8)
            self._spin_photos[key] = photo
        item['spin_photo'] = photo
        self.canvas.itemconfigure(glyph_id, image=photo)

    def _restore_idle_glyph(self, item):
        glyph_id = item.get('glyph')
        if glyph_id is None or not self._icon or not self.canvas.winfo_exists():
            return
        sz = round(16 * self._scale)
        photo = ui_icon_photo(self._icon, sz, PALETTE['accent_text'])
        item['idle_photo'] = photo
        self.canvas.itemconfigure(glyph_id, image=photo)

    def _spin_tick(self):
        self._spin_after = None
        if not self._busy or not self.winfo_exists() or not self._items:
            return
        self._spin_phase = (self._spin_phase + 1) % 8
        item = self._items[next(iter(self._items))]
        self._paint_busy_glyph(item)
        self._spin_after = self.after(62, self._spin_tick)

    def _colors(self, key):
        active, hot = (key == self._active or self._busy), key in (self._hover, self._pressed)
        if key == self._pressed:
            fill, edge = T.SOURCE_CHIP_PRESSED, T.SOURCE_SELECTION_BORDER
        elif active:
            fill = T.SOURCE_CHIP_SELECTED_HOVER if hot else T.SOURCE_CHIP_SELECTED
            edge = T.SOURCE_SELECTION_BORDER
        elif hot:
            fill, edge = PALETTE['accent_wash'], PALETTE['accent_soft']
        elif self._joined:
            fill = edge = PALETTE['chip']
        else:
            fill, edge = PALETTE['panel'], T.BORDER_STRONG
        if self._focused and (active or self._single):
            edge = T.SOURCE_FOCUS
        ink = T.SOURCE_SELECTION_INK if active or hot else PALETTE['text']
        return fill, edge, ink

    def _fonts_for(self, text):
        if text_font_family(text) == FONT_NUM:
            return self._latin_font, self._latin_strong
        return self._font, self._strong_font

    def _paint(self, key, colors):
        item = self._items[key]
        x0, y0, x1, y1 = item['box']
        fill, border, ink = colors
        matte = PALETTE['chip'] if self._joined else self._surface
        if self._joined and self._pill_item is not None and key == self._active:
            # In joined mode, the floating _pill_item owns the active capsule so it
            # can slide smoothly across tabs (Qoder .t-tabs-pill).
            item['photo'] = surface_photo(x1 - x0, y1 - y0, (y1 - y0) / 2,
                                          PALETTE['chip'], PALETTE['chip'], matte)
            if self._pill_anim is None:
                self._paint_sliding_pill(item['box'])
        else:
            item['photo'] = surface_photo(x1 - x0, y1 - y0, (y1 - y0) / 2,
                                          fill, border, matte)
        self.canvas.itemconfigure(item['bg'], image=item['photo'])
        f_reg, f_bold = self._fonts_for(item.get('label_text', ''))
        self.canvas.itemconfigure(item['label'], fill=ink,
                                  font=f_bold if key == self._active else f_reg)
        if item['count'] is not None:
            self.canvas.itemconfigure(item['count'], fill=ink)
        item['col'] = colors

    def _paint_sliding_pill(self, rect):
        if self._pill_item is None or not self.canvas.winfo_exists():
            return
        x0, y0, x1, y1 = rect
        w = max(2, int(round(x1 - x0)))
        h = max(2, int(round(y1 - y0)))
        fill, edge, _ink = self._colors(self._active)
        self._pill_photo = surface_photo(w, h, h / 2.0, fill, edge, PALETTE['chip'])
        self.canvas.coords(self._pill_item, round(x0), round(y0))
        self.canvas.itemconfigure(self._pill_item, image=self._pill_photo, state='normal')
        self._pill_rect = tuple(rect)

    def _snap_sliding_pill(self):
        self._cancel_pill_anim()
        if not self._joined or self._pill_item is None:
            return
        item = self._items.get(self._active)
        if item is None:
            self._pill_rect = None
            self.canvas.itemconfigure(self._pill_item, state='hidden')
            return
        self._paint_sliding_pill(item['box'])

    def _slide_pill(self, old_key, new_key):
        if not self._joined or self._pill_item is None:
            return
        target_item = self._items.get(new_key)
        if target_item is None:
            self._snap_sliding_pill()
            return
        target_rect = tuple(target_item['box'])
        start_rect = self._pill_rect
        if start_rect is None and old_key in self._items:
            start_rect = tuple(self._items[old_key]['box'])
        if (self._reduced or not self.winfo_ismapped()
                or start_rect is None or start_rect == target_rect):
            self._snap_sliding_pill()
            return
        self._cancel_pill_anim()
        self._pill_anim = (time.monotonic(), start_rect, target_rect)
        self._pill_step()

    def _pill_step(self):
        self._pill_after = None
        if not self._pill_anim or not self.canvas.winfo_exists():
            self._pill_anim = None
            return
        started, start_r, end_r = self._pill_anim
        elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)
        progress = elapsed_ms / float(TABS_SLIDE_MS)
        if progress >= 1.0:
            self._pill_anim = None
            self._paint_sliding_pill(end_r)
            return
        eased = _ease_tab_slide(progress)
        rect = tuple(s + (e - s) * eased for s, e in zip(start_r, end_r))
        self._paint_sliding_pill(rect)
        self._pill_after = self.after(16, self._pill_step)

    def _cancel_pill_anim(self):
        self._pill_anim = None
        if self._pill_after is not None:
            try:
                self.after_cancel(self._pill_after)
            except tk.TclError:
                pass
            self._pill_after = None

    def _retarget(self, *keys):
        # High-frequency filter pills & keyboard switches snap immediately
        # without per-frame 4x PIL bitmap churn.
        for key in dict.fromkeys(keys):
            if key not in self._items:
                continue
            new = self._colors(key)
            self._motions.pop(key, None)
            self._paint(key, new)

    def _frame(self):
        self._after = None
        for key, (start, old, new) in list(self._motions.items()):
            t = min(1.0, (time.monotonic() - start) * 1000 / MOTION_CONTROL)
            eased = 1 - (1 - t) ** 3
            self._paint(key, tuple(blend(a, b, eased) for a, b in zip(old, new)))
            if t >= 1:
                self._motions.pop(key)
        if self._motions:
            self._after = self.after(20, self._frame)

    def _cancel(self):
        self._cancel_pill_anim()
        if self._after is not None:
            self.after_cancel(self._after)
            self._after = None
        if self._spin_after is not None:
            try:
                self.after_cancel(self._spin_after)
            except tk.TclError:
                pass
            self._spin_after = None
        self._motions.clear()

    def _find(self, event):
        if not (0 <= event.x < self.canvas.winfo_width()):
            return None
        x = self.canvas.canvasx(event.x)
        return next((key for key, item in self._items.items()
                     if item['box'][0] <= x < item['box'][2]
                     and item['box'][1] <= event.y < item['box'][3]), None)

    def _move(self, event):
        key = self._find(event)
        if self._hover != key:
            old, self._hover = self._hover, key
            self.canvas.configure(cursor='hand2' if key is not None else 'arrow')
            self._retarget(old, key)

    def _leave(self, _event):
        old, self._hover = self._hover, None
        self._retarget(old)

    def _focus(self, value):
        self._focused = value
        key = self._choices[0][0] if self._single and self._choices else self._active
        if value and self._pressed is None:
            self.reveal(key)
        self._retarget(key)

    def _press(self, event):
        key = self._find(event)
        if key is not None:
            self._pressed = key
            self.canvas.focus_set()
            self._retarget(key)
        return 'break'

    def _release(self, event):
        key, self._pressed = self._pressed, None
        self._retarget(key)
        if key is not None and self._find(event) == key:
            self.invoke(key)
        return 'break'

    def invoke(self, key):
        if key in self._items:
            if not self._single:
                self.set_active(key)
            self._select(key)

    def _key(self, step, last=False):
        keys = list(self._items)
        if keys and not self._single:
            if step is None:
                index = -1 if last else 0
            else:
                current = keys.index(self._active) if self._active in keys else 0
                index = max(0, min(len(keys) - 1, current + step))
            self.invoke(keys[index])
        return 'break'

    def _activate_focused(self, _event):
        if self._items:
            self.invoke(next(iter(self._items)) if self._single else self._active)
        return 'break'

    def _wheel(self, event):
        if self._full_width <= self.canvas.winfo_width():
            return None
        self._wheel_delta += event.delta
        steps = math.trunc(self._wheel_delta / 120)
        if steps:
            self._wheel_delta -= steps * 120
            left = self.canvas.canvasx(0) - steps * round(100 * self._scale)
            self.canvas.xview_moveto(left / self._track)
        return 'break'

