"""Single-canvas data-source selector. It displays choices, not selection policy."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import re
import time
import tkinter as tk
import tkinter.font as tkfont

from ui_bars import system_reduced_motion
from ui_precision import (
    chevron_photo, diamond_photo, dot_photo, layers_icon_photo, surface_photo,
)
import ui_theme as T
from ui_theme import (FONT, FONT_NUM, MOTION_CONTROL, MOTION_HOVER, RADIUS_SM,
                      SOURCE_BAR_HEIGHT, SOURCE_BAR_RADIUS, SOURCE_CHIP_HEIGHT,
                      SOURCE_CHIP_RADIUS, SOURCE_COUNT_DIGITS, SOURCE_FRAME_MS,
                      SPACE_LG, SPACE_MD, SPACE_SM, TYPE_CONTROL, make_font,
                      snap_scale, text_font_family)
from ui_vector import blend

_MORE = object()
_CLOCK_TAIL = re.compile(r'^(.*\S)\s+(\d{2}:\d{2}:\d{2})$')


@dataclass(frozen=True)
class _Choice:
    key: str
    label: str
    count: str = ''
    dot: str = ''


class SourceBar(tk.Canvas):
    """A DPI-aware segmented toolbar. Full names are never clipped or wrapped."""

    def __init__(self, parent, *, on_select, scale=1.0):
        super().__init__(parent, bg=T.BG, borderwidth=0, highlightthickness=0,
                         takefocus=1, height=round(SOURCE_BAR_HEIGHT * scale))
        self._on_select = on_select
        self._scale = scale
        self._width = 0
        self._choices = ()
        self._active = 'auto'
        self._status = ('', '')
        self._status_photo = None
        self._status_dot_photo = None
        self._status_prefix = None
        self._status_clock = None
        self._focused = self._hover = self._pressed = None
        self._has_focus = False
        self._keys = {}
        self._overflow = ()
        self._items = {}
        self._painted = {}
        self._transitions = {}
        self._photos = OrderedDict()
        self._icons = {}
        self._outer_photo = None
        self._header_icon_photo = None
        self._after = None
        self._layout_key = None
        self._menu = None
        self._menu_value = tk.StringVar(self, value='auto')
        self._reduced = system_reduced_motion()
        self._set_fonts()
        self.bind('<Configure>', self._on_configure)
        self.bind('<Motion>', self._motion)
        self.bind('<Leave>', self._leave)
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<FocusIn>', lambda _: self._focus(True))
        self.bind('<FocusOut>', lambda _: self._focus(False))
        self.bind('<Map>', lambda _: self._update_styles())
        self.bind('<Unmap>', self._unmap)
        self.bind('<Destroy>', self._unmap)
        for key in ('Left', 'Right', 'Home', 'End', 'Return', 'space', 'Down'):
            self.bind(f'<{key}>', self._keyboard)
        self.set_sources((), 'auto', False)

    def _px(self, logical):
        return round(logical * self._scale)

    def _set_fonts(self):
        self._font = make_font(root=self, family=FONT, size=TYPE_CONTROL,
                               weight='bold')
        self._latin_font = make_font(root=self, family=FONT_NUM,
                                     size=TYPE_CONTROL, weight='bold')
        self._count_font = make_font(root=self, family=FONT_NUM,
                                     size=TYPE_CONTROL, weight='bold')
        self._note_font = make_font(root=self, family=FONT,
                                    size=TYPE_CONTROL)
        self._clock_font = make_font(root=self, family=FONT_NUM,
                                     size=TYPE_CONTROL, weight='bold')
        self._digit = max(self._count_font.measure(digit) for digit in '0123456789')

    def _label_font(self, text):
        return (self._latin_font if text_font_family(text) == FONT_NUM
                else self._font)

    def _icon_photo(self, kind, color, active=False):
        px = self._px
        key = (kind, color, bool(active), round(self._scale, 3))
        photo = self._icons.get(key)
        if photo is None:
            if kind == 'layers':
                photo = layers_icon_photo(max(14, px(16)), color)
            elif kind == 'diamond':
                photo = diamond_photo(max(9, px(10)),
                                      fill=color if active else '',
                                      outline=color, width=max(1.2, 1.35 * self._scale))
            elif kind == 'chevron':
                photo = chevron_photo(max(8, px(9)), color)
            else:
                photo = dot_photo(max(6.0, 7.5 * self._scale), color)
            self._icons[key] = photo
        return photo

    def _on_configure(self, event):
        scale = snap_scale(self.winfo_fpixels('1i') / 96.0)
        if scale != self._scale:
            self._scale = scale
            self.configure(height=self._px(SOURCE_BAR_HEIGHT))
            self._set_fonts()
            self._photos.clear()
            self._icons.clear()
            self._layout_key = None
        if event.width != self._width or self._layout_key is None:
            self._width = event.width
            self._render()

    def set_sources(self, sources, active, running, status=('', '')):
        choices = [_Choice('auto', '自动')]
        if running or active == 'run':
            choices.append(_Choice('run', '运行任务', dot=T.MONITOR['success']
                                   if running else T.SOURCE_INACTIVE_DOT))
        for source in sources:
            key = source.get('key')
            if not key:
                continue
            count = source.get('session_count')
            dot = (T.MONITOR['success'] if source.get('running_sessions') else
                   T.MONITOR['warning'] if source.get('running') else
                   T.SOURCE_INACTIVE_DOT)
            choices.append(_Choice(key, str(source.get('label') or key),
                                   '' if count is None else str(count), dot))
        data = (tuple(choices), active, status)
        if data == (self._choices, self._active, self._status):
            return
        changed = active != self._active
        self._choices, self._active, self._status = data
        self._menu_value.set(active)
        if changed and self._focused is not None:
            self._focused = active if self._focused is not _MORE else _MORE
        self._render(0)

    def _shape(self, w, h, radius, fill, border, matte=None):
        matte = T.SOURCE_SURFACE if matte is None else matte
        key = (w, h, radius, fill, border, matte)
        if key not in self._photos:
            self._photos[key] = surface_photo(w, h, radius, fill, border, matte)
            if len(self._photos) > 192:
                self._photos.popitem(last=False)
        self._photos.move_to_end(key)
        return self._photos[key]

    def _count_width(self, choice):
        if not choice.count:
            return 0
        min_w = round(self._digit * max(1.5, SOURCE_COUNT_DIGITS - 0.1))
        text_w = self._count_font.measure(choice.count)
        return max(min_w, text_w) + self._px(10)

    def _choice_width(self, choice):
        font = self._label_font(choice.label)
        return (font.measure(choice.label) + self._px(2 * SPACE_MD + 14)
                + (self._count_width(choice) + self._px(SPACE_SM)
                   if choice.count else 0))

    def _split_status(self, text):
        match = _CLOCK_TAIL.match(str(text or '').strip())
        if match:
            return match.group(1), match.group(2)
        return str(text or ''), ''

    def _status_width(self, text):
        if not text:
            return 0
        prefix, clock = self._split_status(text)
        w = self._px(22) + self._note_font.measure(prefix)
        if clock:
            w += self._px(6) + self._clock_font.measure(clock)
        return w + self._px(SPACE_MD)

    def _render(self, duration=0):
        if self._width <= 1:
            return
        px = self._px
        gap = px(SPACE_SM)
        pad = px(SPACE_MD if self._width < px(720) else SPACE_LG)
        right = self._width - pad
        start = pad + px(16 + SPACE_SM) + self._font.measure('数据源') + px(2 * SPACE_MD)
        more_w = self._choice_width(_Choice('', '更多'))
        widths = {c.key: self._choice_width(c) for c in self._choices}

        def total(choices):
            return sum(widths[c.key] + gap for c in choices) - gap

        visible = list(self._choices)
        if start + total(visible) > right:
            visible = []
            edge = start + more_w
            auto = self._choices[0]
            selected = next((c for c in self._choices if c.key == self._active), auto)
            for choice in dict.fromkeys((auto, selected, *self._choices)):
                if edge + widths[choice.key] + gap <= right:
                    visible.append(choice)
                    edge += widths[choice.key] + gap
            seen = {choice.key for choice in visible}
            visible = [choice for choice in self._choices if choice.key in seen]
        visible_keys = {c.key for c in visible}
        self._overflow = tuple(c for c in self._choices if c.key not in visible_keys)
        if self._focused not in visible_keys:
            self._focused = (_MORE if self._overflow and
                             (self._focused == self._active or self._focused is _MORE)
                             else self._active if self._active in visible_keys else
                             _MORE if self._overflow else 'auto')

        status, tone = self._status
        status_w = self._status_width(status)
        show_status = bool(status and not self._overflow and
                           start + total(visible) + px(2 * SPACE_MD) + status_w <= right)
        layout_key = (self._width, start,
                      tuple((c.key, c.label, bool(c.count), widths[c.key]) for c in visible),
                      bool(self._overflow), status_w if show_status else 0)
        if layout_key != self._layout_key:
            self._layout_key = layout_key
            self._rebuild(visible, widths, start, more_w, pad, gap,
                          status_w if show_status else 0)
        for choice in visible:
            items = self._items[choice.key]
            if choice.count:
                self.itemconfigure(items['count'], text=choice.count)
            if choice.dot:
                photo = self._icon_photo('dot', choice.dot)
                items['dot_photo'] = photo
                self.itemconfigure(items['dot'], image=photo)
        if show_status:
            prefix, clock = self._split_status(status)
            self._status_dot_photo = self._icon_photo('dot', tone or T.MONITOR['accent_text'])
            self.itemconfigure(self._status_dot, image=self._status_dot_photo)
            self.itemconfigure(self._status_prefix, text=prefix)
            if clock:
                px_start = self._status_x + px(22) + self._note_font.measure(prefix) + px(6)
                self.coords(self._status_clock, px_start, self._mid)
                self.itemconfigure(self._status_clock, text=clock, state='normal')
                self.itemconfigure(self._status_prefix, font=self._note_font,
                                   fill=T.SOURCE_STATUS_INK)
            else:
                self.itemconfigure(self._status_clock, text='', state='hidden')
                self.itemconfigure(self._status_prefix, font=self._font,
                                   fill=tone or T.SOURCE_STATUS_INK)
        self._update_styles(duration)

    def refresh_theme(self):
        """Rebind cached bitmaps and colours after a live season/weather switch."""
        self.configure(bg=T.BG)
        self._photos.clear()
        self._icons.clear()
        self._layout_key = None
        self._render(0)

    def _rebuild(self, visible, widths, x, more_w, pad, gap, status_w):
        self._cancel_transitions()
        self.delete('all')
        self._keys.clear()
        self._items.clear()
        self._painted.clear()
        px = self._px
        height, chip_height = px(SOURCE_BAR_HEIGHT), px(SOURCE_CHIP_HEIGHT)
        mid = height // 2
        self._mid = mid
        y = (height - chip_height) // 2
        self._outer_photo = surface_photo(self._width, height, px(SOURCE_BAR_RADIUS),
                                          T.SOURCE_SURFACE, T.BORDER, T.BG)
        self.create_image(0, 0, anchor='nw', image=self._outer_photo)
        self._header_icon_photo = self._icon_photo('layers', T.MONITOR['accent_text'])
        self.create_image(pad + px(8), mid, anchor='center',
                          image=self._header_icon_photo)
        self.create_text(pad + px(18 + SPACE_SM), mid, text='数据源',
                         anchor='w', font=self._font, fill=T.INK)
        self.create_line(x - px(SPACE_MD), y + px(5), x - px(SPACE_MD),
                         y + chip_height - px(5), fill=T.BORDER_STRONG)
        for choice in visible:
            w = widths[choice.key]
            self._add_chip(choice.key, choice.label, x, y, w, chip_height,
                           self._count_width(choice))
            x += w + gap
        if self._overflow:
            self._add_chip(_MORE, '更多', x, y, more_w, chip_height, 0)
        self._status_photo = None
        if status_w:
            sx = self._width - pad - status_w
            self._status_x = sx
            pill_h = px(28)
            self._status_photo = self._shape(status_w, pill_h, px(RADIUS_SM),
                                             T.SOURCE_STATUS_SURFACE,
                                             T.SOURCE_STATUS_BORDER)
            self.create_image(sx, mid - pill_h // 2, anchor='nw',
                              image=self._status_photo)
            self._status_dot = self.create_image(sx + px(12), mid, anchor='center')
            self._status_prefix = self.create_text(
                sx + px(22), mid, anchor='w', font=self._note_font,
                fill=T.SOURCE_STATUS_INK)
            self._status_clock = self.create_text(
                sx + px(22), mid, anchor='w', font=self._clock_font,
                fill=T.INK)

    def _add_chip(self, key, label, x, y, w, h, count_w):
        px = self._px
        cy = y + h // 2
        self._keys[key] = (x, y, x + w, y + h)
        items = {'surface': self.create_image(x, y, anchor='nw')}
        ix = x + px(SPACE_MD)
        if key is _MORE or key == 'auto':
            items['icon'] = self.create_image(ix + px(4), cy, anchor='center')
        else:
            items['dot'] = self.create_image(ix + px(3), cy, anchor='center')
        items['label'] = self.create_text(ix + px(13), cy, text=label, anchor='w',
                                           font=self._label_font(label))
        if count_w:
            end = x + w - px(SPACE_MD)
            cx = end - count_w
            items['count_surface'] = self.create_image(cx, cy - px(10),
                                                       anchor='nw')
            items['count'] = self.create_text(cx + count_w / 2, cy,
                                              anchor='center',
                                              font=self._count_font)
        self._items[key] = items

    def _target(self, key):
        selected = key == self._active or (key is _MORE and
                    any(c.key == self._active for c in self._overflow))
        focused = self._has_focus and key == self._focused
        hovered = key == self._hover
        fill = (T.SOURCE_CHIP_PRESSED if self._pressed == key else
                T.SOURCE_CHIP_SELECTED_HOVER if selected and hovered else
                T.SOURCE_CHIP_SELECTED if selected else
                T.SOURCE_CHIP_HOVER if hovered else T.SOURCE_CHIP)
        border = (T.SOURCE_FOCUS if focused else T.SOURCE_SELECTION_BORDER
                  if selected or hovered else T.SOURCE_CHIP_BORDER)
        ink = T.SOURCE_SELECTION_INK if selected else T.INK
        count = T.SOURCE_COUNT_SELECTED if selected else T.SOURCE_COUNT_SURFACE
        return fill, border, ink, count

    def _apply(self, key, style):
        items = self._items[key]
        fill, border, ink, count = style
        x, y, x1, y1 = self._keys[key]
        photo = self._shape(x1 - x, y1 - y, self._px(SOURCE_CHIP_RADIUS), fill, border)
        items['photo'] = photo
        self.itemconfigure(items['surface'], image=photo)
        self.itemconfigure(items['label'], fill=ink)
        if key == 'auto':
            icon = self._icon_photo('diamond', ink, active=self._active == 'auto')
            items['icon_photo'] = icon
            self.itemconfigure(items['icon'], image=icon)
        elif key is _MORE:
            icon = self._icon_photo('chevron', ink)
            items['icon_photo'] = icon
            self.itemconfigure(items['icon'], image=icon)
        if 'count' in items:
            cx, _cy = self.coords(items['count_surface'])
            w = x1 - self._px(SPACE_MD) - int(cx)
            pill_h = self._px(20)
            count_photo = self._shape(w, pill_h, self._px(7),
                                      count, blend(count, border, 0.25), matte=fill)
            items['count_photo'] = count_photo
            self.itemconfigure(items['count_surface'], image=count_photo)
            self.itemconfigure(items['count'], fill=ink)
        self._painted[key] = style

    def _update_styles(self, duration=0):
        now = time.monotonic()
        for key in self._keys:
            target = self._target(key)
            existing = self._transitions.get(key)
            if existing and existing[1] == target:
                continue
            prev = self._painted.get(key)
            if prev == target:
                self._transitions.pop(key, None)
                continue
            if duration and prev and not self._reduced:
                self._transitions[key] = (prev, target, now, duration / 1000)
            else:
                self._transitions.pop(key, None)
                self._apply(key, target)
        if self._transitions and self._after is None:
            self._after = self.after(SOURCE_FRAME_MS, self._frame)

    def _frame(self):
        self._after = None
        now = time.monotonic()
        for key, (start, end, began, duration) in tuple(self._transitions.items()):
            t = min(1.0, (now - began) / duration)
            eased = 1 - (1 - t) ** 3
            self._apply(key, tuple(blend(a, b, eased) for a, b in zip(start, end)))
            if t == 1:
                self._transitions.pop(key)
        if self._transitions:
            self._after = self.after(SOURCE_FRAME_MS, self._frame)

    def _cancel_transitions(self):
        if self._after is not None:
            self.after_cancel(self._after)
            self._after = None
        self._transitions.clear()

    def _unmap(self, _event=None):
        self._cancel_transitions()
        self._hover = self._pressed = None

    def _hit(self, event):
        return next((key for key, (x, y, x1, y1) in self._keys.items()
                     if x <= event.x < x1 and y <= event.y < y1), None)

    def _motion(self, event):
        key = self._hit(event)
        if key != self._hover:
            self._hover = key
            self.configure(cursor='hand2' if key is not None else '')
            self._update_styles(0)

    def _leave(self, _event):
        self._hover = None
        self.configure(cursor='')
        self._update_styles(0)

    def _focus(self, focused):
        self._has_focus = focused
        if focused and self._focused not in self._keys:
            self._focused = self._active if self._active in self._keys else _MORE
        self._update_styles(0)

    def _press(self, event):
        key = self._hit(event)
        if key is not None:
            self._focused = self._pressed = key
            self.focus_set()
            self._update_styles(0)

    def _release(self, event):
        key, self._pressed = self._pressed, None
        if key is not None and key == self._hit(event):
            self._activate(key)
        self._update_styles(0)

    def _keyboard(self, event):
        keys = tuple(self._keys)
        if not keys:
            return 'break'
        if event.keysym in ('Return', 'space', 'Down'):
            if event.keysym != 'Down' or self._focused is _MORE:
                self._activate(self._focused)
        else:
            index = keys.index(self._focused) if self._focused in keys else 0
            step = {'Home': 0, 'End': len(keys) - 1, 'Left': (index - 1) % len(keys),
                    'Right': (index + 1) % len(keys)}
            self._focused = keys[step[event.keysym]]
            self._update_styles(0)
        return 'break'

    def _activate(self, key):
        if key is _MORE:
            self._open_menu()
        elif key is not None:
            self._on_select(key)

    def _open_menu(self):
        if not self._overflow:
            return
        if self._menu is not None:
            self._menu.destroy()
        self._menu = tk.Menu(self, tearoff=False, font=self._font,
                             background=T.SOURCE_CHIP, foreground=T.INK,
                             activebackground=T.SOURCE_CHIP_SELECTED,
                             activeforeground=T.SOURCE_SELECTION_INK)
        for choice in self._overflow:
            self._menu.add_radiobutton(
                label=f'{choice.label}   {choice.count}' if choice.count else choice.label,
                variable=self._menu_value, value=choice.key,
                command=lambda key=choice.key: self._on_select(key))
        x, _y, _x1, y1 = self._keys[_MORE]
        try:
            self._menu.tk_popup(self.winfo_rootx() + x, self.winfo_rooty() + y1 + self._px(2),
                                next((i for i, c in enumerate(self._overflow)
                                      if c.key == self._active), 0))
        finally:
            self._menu.grab_release()
