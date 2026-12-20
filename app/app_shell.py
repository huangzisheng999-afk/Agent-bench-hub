"""Application shell: persistent sidebar navigation and a compact top bar."""
from __future__ import annotations

import os
import tkinter as tk
import tkinter.font as tkfont

from bench_core import AGENTS
from ui_bars import system_reduced_motion
from ui_precision import dot_photo, spinner_photo, surface_photo, ui_icon_photo
from ui_progress import _rounded_rect
import ui_theme as T
from ui_theme import (CONTROL_HEIGHT, FONT, FONT_NUM, TYPE_AUX, TYPE_BADGE,
                      TYPE_BODY, TYPE_CARD, TYPE_CONTROL, TYPE_PAGE,
                      make_font, snap_scale, text_font_family, ui_font)


def apply_window_chrome(window):
    """Colour the native Windows 11 caption to match the active theme.

    Uses the documented DWM attributes (caption / text / border colour); the
    standard drag, maximise, minimise and close behaviour is untouched.  On
    older Windows builds the calls simply fail and the system caption stays.
    """
    if os.name != 'nt':
        return
    try:
        import ctypes
        hwnd = int(window.winfo_id())
        parent = ctypes.windll.user32.GetParent(ctypes.c_void_p(hwnd))
        if parent:
            hwnd = parent

        def colorref(value):
            value = value.lstrip('#')
            red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
            return red | (green << 8) | (blue << 16)

        dwm = ctypes.windll.dwmapi
        for attribute, value in ((20, 0),                    # light mode caption
                                 (35, colorref(T.BG)),       # caption colour
                                 (36, colorref(T.INK)),      # caption text
                                 (34, colorref(T.BORDER)),   # 1px border
                                 (33, 2)):                   # rounded corners
            data = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attribute,
                                      ctypes.byref(data), ctypes.sizeof(data))
    except Exception:
        pass


_CLASS_BRUSH = None
_CLASS_BRUSH_COLOR = None


def theme_window_classes(window, color=None):
    """Erase freshly exposed Tk child windows with the active app background.

    Recreates the Win32 solid brush whenever the active theme canvas changes
    so minimising and restoring after a season/weather switch never flashes the
    previous palette.
    """
    color = (T.BG if color is None else color).lower()
    global _CLASS_BRUSH, _CLASS_BRUSH_COLOR
    if os.name != 'nt':
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        old_brush = None
        if _CLASS_BRUSH is None or _CLASS_BRUSH_COLOR != color:
            value = color.lstrip('#')
            red, green, blue = (int(value[index:index + 2], 16) for index in (0, 2, 4))
            new_brush = gdi32.CreateSolidBrush(red | (green << 8) | (blue << 16))
            if not new_brush:
                return
            old_brush = _CLASS_BRUSH
            _CLASS_BRUSH = new_brush
            _CLASS_BRUSH_COLOR = color
        user32.SetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                            ctypes.c_void_p]
        user32.SetClassLongPtrW.restype = ctypes.c_void_p
        hwnd = int(window.winfo_id())
        parent = user32.GetParent(ctypes.c_void_p(hwnd)) or hwnd
        seen = {}

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def collect(handle, _):
            buffer = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(handle, buffer, 128)
            if buffer.value:
                seen.setdefault(buffer.value, handle)
            return True

        collect(parent, None)
        user32.EnumChildWindows(ctypes.c_void_p(parent), collect, None)
        for name, handle in seen.items():
            if name.startswith('Tk') or name == 'Static':
                user32.SetClassLongPtrW(ctypes.c_void_p(handle), -10,
                                        ctypes.c_void_p(_CLASS_BRUSH))
        if old_brush:
            gdi32.DeleteObject(ctypes.c_void_p(old_brush))
    except Exception:
        pass


NAV_ITEMS = (
    ('monitor', '实时监控', 'gauge'),
    ('agent', 'Agent 监控', 'desktop'),
    ('collab', '多 Agent 协作', 'network'),
    ('models', '模型与 Agent', 'chip'),
    ('personalize', '个性化', 'palette'),
)

PAGE_META = {
    'monitor': ('实时监控', ''),
    'agent': ('Agent 监控', ''),
    'collab': ('多 Agent 协作', ''),
    'models': ('模型与 Agent', ''),
    'personalize': ('个性化', ''),
}


def _blend(first, second, amount):
    amount = max(0.0, min(1.0, amount))
    a = tuple(int(first[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(second[i:i + 2], 16) for i in (1, 3, 5))
    return '#%02X%02X%02X' % tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


class NavItem(tk.Canvas):
    def __init__(self, parent, key, label, icon, command, height=42):
        self.key = key
        self.label = label
        self.icon = icon
        self.command = command
        self.active = False
        self.hover = False
        self.focused = False
        self.font = make_font(family=FONT, size=TYPE_BODY)
        self.font_bold = make_font(family=FONT, size=TYPE_BODY, weight='bold')
        super().__init__(parent, height=height, background=T.SIDEBAR_BG,
                         highlightthickness=0, borderwidth=0, takefocus=1,
                         cursor='hand2')
        self.bind('<Configure>', lambda _: self._draw())
        self.bind('<Enter>', lambda _: self._state('hover', True))
        self.bind('<Leave>', lambda _: self._state('hover', False))
        self.bind('<FocusIn>', lambda _: self._state('focused', True))
        self.bind('<FocusOut>', lambda _: self._state('focused', False))
        self.bind('<Button-1>', lambda _: self._invoke())
        self.bind('<Return>', lambda _: self._invoke())
        self.bind('<space>', lambda _: self._invoke())
        self._draw()

    def _state(self, name, value):
        setattr(self, name, value)
        self._draw()

    def _invoke(self):
        self.focus_set()
        if callable(self.command):
            self.command(self.key)

    def set_active(self, active):
        self.active = bool(active)
        self._draw()

    def _draw(self):
        if not self.winfo_exists():
            return
        self.delete('all')
        width = max(self.winfo_width(), 180)
        height = max(self.winfo_height(), 36)
        if self.active:
            fill = T.NAV_ACTIVE
            border = T.SOURCE_FOCUS if self.focused else T.NAV_ACTIVE_BORDER
        elif self.hover or self.focused:
            fill = T.NAV_HOVER
            border = T.SOURCE_FOCUS if self.focused else T.NAV_HOVER
        else:
            fill, border = T.SIDEBAR_BG, T.SIDEBAR_BG
        # 10px radius pill, hairline seat; the indicator is a separate 3px
        # rounded bar so it never inherits the pill's corner curve.
        photo = surface_photo(max(2, width - 24), height - 4, 10, fill, border,
                              T.SIDEBAR_BG, None)
        self.create_image(12, 2, anchor='nw', image=photo)
        if self.active:
            _rounded_rect(self, 18, 11, 21, height - 11, 1.5,
                          fill=T.APP_ACCENT, outline='')
        self._photo = photo
        color = T.APP_TEXT if self.active else T.APP_MUTED
        self._icon(34, height / 2, T.APP_ACCENT if self.active else T.APP_MUTED)
        self.create_text(56, height / 2, text=self.label, anchor='w',
                         fill=color, font=self.font_bold if self.active
                         else self.font)

    def _icon(self, x, y, color):
        photo = ui_icon_photo(self.icon, 18, color)
        self._icon_photo = photo
        self.create_image(x, y, anchor='center', image=photo)


class SidebarButton(tk.Canvas):
    """32px pill button on the sidebar surface with full 5-state matrix."""

    def __init__(self, parent, text, command, height=32, disabled=False):
        self.text = text
        self.command = command
        self.hover = False
        self.focused = False
        self.pressed = False
        self.disabled = bool(disabled)
        self.font = make_font(family=FONT, size=TYPE_CONTROL)
        super().__init__(parent, height=height, background=T.SIDEBAR_BG,
                         highlightthickness=0, borderwidth=0,
                         takefocus=0 if self.disabled else 1,
                         cursor='arrow' if self.disabled else 'hand2')
        self.bind('<Configure>', lambda _: self._draw())
        self.bind('<Enter>', lambda _: self._set_state('hover', True))
        self.bind('<Leave>', lambda _: self._on_leave())
        self.bind('<FocusIn>', lambda _: self._set_state('focused', True))
        self.bind('<FocusOut>', lambda _: self._set_state('focused', False))
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<Return>', lambda _: self._invoke())
        self.bind('<space>', lambda _: self._invoke())
        self._draw()

    def set_disabled(self, value):
        self.disabled = bool(value)
        if self.disabled:
            self.hover = self.focused = self.pressed = False
        self.configure(takefocus=0 if self.disabled else 1,
                       cursor='arrow' if self.disabled else 'hand2')
        self._draw()

    def _set_state(self, name, value):
        if self.disabled:
            return
        setattr(self, name, bool(value))
        self._draw()

    def _on_leave(self):
        self.hover = False
        self.pressed = False
        self._draw()

    def _press(self, _event):
        if not self.disabled:
            self.pressed = True
            self.focus_set()
            self._draw()

    def _release(self, event):
        was = self.pressed
        self.pressed = False
        self._draw()
        if was and not self.disabled and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self._invoke()

    def _invoke(self):
        if self.disabled:
            return
        self.focus_set()
        if callable(self.command):
            self.command()

    def _draw(self):
        if not self.winfo_exists():
            return
        self.delete('all')
        width = max(self.winfo_width(), 120)
        height = max(self.winfo_height(), 28)
        if self.disabled:
            fill, border, fg = T.DISABLED_BG, T.APP_BORDER, T.DISABLED_TEXT
        elif self.pressed:
            fill, border, fg = T.SOURCE_CHIP_PRESSED, T.SOURCE_SELECTION_BORDER, T.SOURCE_SELECTION_INK
        elif self.hover or self.focused:
            fill = T.PRIMARY_SUBTLE
            border = T.SOURCE_FOCUS if self.focused else T.PRIMARY_SOFT
            fg = T.APP_TEXT
        else:
            fill, border, fg = T.APP_SURFACE_RAISED, T.APP_BORDER, T.APP_TEXT
        photo = surface_photo(width, height, height / 2, fill, border,
                              T.SIDEBAR_BG, None)
        self.create_image(0, 0, anchor='nw', image=photo)
        self._photo = photo
        self.create_text(width / 2, height / 2, text=self.text,
                         fill=fg, font=self.font)


class Sidebar(tk.Frame):
    def __init__(self, parent, app, command, width=224):
        super().__init__(parent, bg=T.SIDEBAR_BG, width=width)
        self.app = app
        self.pack_propagate(False)
        self.grid_propagate(False)
        self.items = {}
        self._build(width)

    def _build(self, width):
        scale = max(1.0, self.winfo_fpixels('1i') / 96.0)
        brand = tk.Frame(self, bg=T.SIDEBAR_BG, height=int(44 * scale))
        brand.pack(fill='x', padx=(16, 12), pady=(16, 14))
        brand.pack_propagate(False)
        logo = tk.Canvas(brand, width=38, height=38, bg=T.SIDEBAR_BG,
                         highlightthickness=0)
        logo.pack(side='left')
        logo_photo = surface_photo(38, 38, 10, T.SOURCE_CHIP_SELECTED,
                                   T.SOURCE_SELECTION_BORDER, T.SIDEBAR_BG, None)
        logo.create_image(0, 0, anchor='nw', image=logo_photo)
        logo.image = logo_photo
        logo.create_text(19, 19, text='RM', fill=T.SOURCE_SELECTION_INK,
                         font=ui_font(TYPE_CARD, 'bold', FONT_NUM))
        name = tk.Frame(brand, bg=T.SIDEBAR_BG)
        name.pack(side='left', padx=(10, 0), fill='both', expand=True)
        tk.Label(name, text='Agent Runtime', bg=T.SIDEBAR_BG, fg=T.APP_TEXT,
                 font=ui_font(TYPE_CARD, 'bold', FONT_NUM), anchor='w').pack(fill='x', pady=(2, 0))
        tk.Label(name, text='运行监控', bg=T.SIDEBAR_BG, fg=T.FAINT,
                 font=ui_font(TYPE_BADGE, 'bold'), anchor='w').pack(fill='x')

        nav = tk.Frame(self, bg=T.SIDEBAR_BG)
        nav.pack(fill='x', pady=(2, 0))
        for key, label, icon in NAV_ITEMS:
            item = NavItem(nav, key, label, icon, command=self._select,
                           height=int(42 * scale))
            item.pack(fill='x', pady=0)
            self.items[key] = item

        spacer = tk.Frame(self, bg=T.SIDEBAR_BG)
        spacer.pack(fill='both', expand=True)

        footer = tk.Frame(self, bg=T.SIDEBAR_BG)
        footer.pack(fill='x', padx=16, pady=(0, 16))
        tk.Frame(footer, bg=T.APP_BORDER, height=1).pack(fill='x', pady=(0, 12))
        status = tk.Frame(footer, bg=T.SIDEBAR_BG)
        status.pack(fill='x')
        self.status_dot = tk.Canvas(status, width=9, height=9, bg=T.SIDEBAR_BG,
                                    highlightthickness=0)
        self.status_dot.pack(side='left', pady=(2, 0))
        self._status_dot_photo = dot_photo(7.5, T.APP_SUCCESS)
        self.status_dot.create_image(4.5, 4.5, anchor='center',
                                     image=self._status_dot_photo)
        self.status_text = tk.StringVar(value='本机就绪')
        tk.Label(status, textvariable=self.status_text, bg=T.SIDEBAR_BG,
                 fg=T.APP_MUTED, font=ui_font(TYPE_AUX), anchor='w').pack(
            side='left', padx=(8, 0))
        self.refresh_var = tk.StringVar(value='')
        self.data_button = SidebarButton(footer, '打开数据目录', self._open_data)
        self.data_button.pack(fill='x', pady=(12, 0))

    def _select(self, key):
        if hasattr(self.app, 'select_page'):
            self.app.select_page(key)

    def _open_data(self):
        try:
            os.startfile(str(self.app.store.data))
        except OSError:
            pass

    def set_active(self, key):
        for item_key, item in self.items.items():
            item.set_active(item_key == key)

    def set_status(self, text, tone='ready'):
        colors = {'ready': T.APP_SUCCESS, 'live': T.APP_CYAN,
                  'warning': T.APP_WARNING, 'error': T.APP_ERROR}
        self.status_text.set(text)
        self.status_dot.delete('all')
        self._status_dot_photo = dot_photo(7.5, colors.get(tone, T.APP_SUCCESS))
        self.status_dot.create_image(4.5, 4.5, anchor='center',
                                     image=self._status_dot_photo)

    def note_refresh(self, text):
        # Single refresh timestamp lives in TopBar; keep attribute for callers.
        if self.refresh_var.get() != text:
            self.refresh_var.set(text)


class MiniChip(tk.Canvas):
    """A 30px capsule for status and identity, sized to its own text."""

    def __init__(self, parent, text='', *, dot=None, fill=None,
                 border=None, height=CONTROL_HEIGHT, size=TYPE_CONTROL, bold=True,
                 command=None, surface=None, family=FONT, fg=None, max_width=None):
        fill = T.APP_SURFACE if fill is None else fill
        border = T.APP_BORDER if border is None else border
        surface = T.APP_BG if surface is None else surface
        fg = T.APP_TEXT if fg is None else fg
        self._max_width = max_width
        self.text = text
        self.dot = dot
        self.fill = fill
        self.border = border
        self.chip_h = height
        self._scale = snap_scale(height / CONTROL_HEIGHT)
        self.command = command
        self.surface = surface
        self.fg = fg
        self.hover = False
        self.focused = False
        self.pressed = False
        self.disabled = False
        self.refreshing = False
        self._idle_text = text
        self._busy_text = None
        self._locked_width = None
        self._spin_phase = 0
        self._spin_after = None
        self._spin_photos = {}
        self._reduced = system_reduced_motion()
        self._font_size = size
        self._bold = bold
        weight = 'bold' if bold else 'normal'
        self._cjk_font = make_font(family=FONT, size=size, weight=weight)
        self._latin_font = make_font(family=FONT_NUM, size=size, weight=weight)
        self.font = self._pick_font(text)
        width = self._width_for(text)
        super().__init__(parent, width=width, height=height, background=surface,
                         highlightthickness=0, borderwidth=0,
                         takefocus=1 if command else 0,
                         cursor='hand2' if command else 'arrow')
        self.bind('<Configure>', lambda _: self._draw())
        self.bind('<Destroy>', lambda _: self._cancel_spin(), add='+')
        if command:
            self.bind('<Enter>', lambda _: self._set_state('hover', True))
            self.bind('<Leave>', lambda _: self._on_leave())
            self.bind('<FocusIn>', lambda _: self._set_state('focused', True))
            self.bind('<FocusOut>', lambda _: self._set_state('focused', False))
            self.bind('<ButtonPress-1>', self._press)
            self.bind('<ButtonRelease-1>', self._release)
            self.bind('<Return>', lambda _: self._invoke())
            self.bind('<space>', lambda _: self._invoke())
        self._draw()

    def set_disabled(self, value):
        self.disabled = bool(value)
        if self.disabled:
            self.hover = self.focused = self.pressed = False
        if self.command:
            self.configure(takefocus=0 if self.disabled else 1,
                           cursor='arrow' if self.disabled else 'hand2')
        self._draw()

    def _set_state(self, name, value):
        if self.disabled:
            return
        setattr(self, name, bool(value))
        self._draw()

    def _on_leave(self):
        self.hover = False
        self.pressed = False
        self._draw()

    def _press(self, _event):
        if not self.disabled:
            self.pressed = True
            self.focus_set()
            self._draw()

    def _release(self, event):
        was = self.pressed
        self.pressed = False
        self._draw()
        if was and not self.disabled and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self._invoke()

    def _invoke(self):
        if self.disabled:
            return
        self.focus_set()
        if callable(self.command):
            self.command()

    def _pick_font(self, text):
        return (self._latin_font if text_font_family(text) == FONT_NUM
                else self._cjk_font)

    def _width_for(self, text, *, with_spinner=False):
        self.font = self._pick_font(text)
        has_lead = bool(self.dot or with_spinner)
        left = round((23 if has_lead else 12) * self._scale)
        extra = left + round(12 * self._scale)
        width = max(round(40 * self._scale), self.font.measure(text) + extra)
        return min(width, self._max_width) if self._max_width else width

    def _cancel_spin(self):
        if self._spin_after is not None:
            try:
                self.after_cancel(self._spin_after)
            except tk.TclError:
                pass
            self._spin_after = None

    def _spin_tick(self):
        self._spin_after = None
        if not self.refreshing or not self.winfo_exists():
            return
        self._spin_phase = (self._spin_phase + 1) % 8
        self._draw()
        self._spin_after = self.after(62, self._spin_tick)

    def set_refreshing(self, refreshing, busy_text='刷新中…'):
        """Toggle non-shifting in-flight spinner feedback on action chips."""
        flag = bool(refreshing)
        if flag == self.refreshing and (not flag or busy_text == self._busy_text):
            return
        self.refreshing = flag
        if flag:
            if not self._busy_text:
                self._idle_text = self.text
            self._busy_text = busy_text or self._idle_text
            # Lock chip width across idle/busy labels so TopBar controls never jitter.
            self._locked_width = max(
                self._width_for(self._idle_text, with_spinner=False),
                self._width_for(self._busy_text, with_spinner=True),
            )
            self.text = self._busy_text
            self._spin_phase = 0
            if int(self.cget('width')) != self._locked_width:
                self.configure(width=self._locked_width)
            self._draw()
            if not self._reduced and self.winfo_ismapped():
                self._cancel_spin()
                self._spin_after = self.after(62, self._spin_tick)
        else:
            self._cancel_spin()
            self._busy_text = None
            self._locked_width = None
            self.text = self._idle_text
            width = self._width_for(self.text)
            if int(self.cget('width')) != width:
                self.configure(width=width)
            self._draw()

    def set_text(self, text, tone=None, fg=None):
        if not self.refreshing:
            self._idle_text = text
        if (text == self.text and (tone is None or tone == self.dot)
                and (fg is None or fg == self.fg)):
            return
        if tone is not None:
            self.dot = tone
        if fg is not None:
            self.fg = fg
        self.text = text
        width = self._locked_width or self._width_for(text, with_spinner=self.refreshing)
        if width != int(self.cget('width')):
            self.configure(width=width)
        self._draw()

    def _draw(self):
        if not self.winfo_exists():
            return
        self.delete('all')
        min_w = self._locked_width or self._width_for(self.text, with_spinner=self.refreshing)
        width = max(self.winfo_width(), min_w)
        height = max(self.winfo_height(), self.chip_h)
        if self.command and self.disabled:
            fill, border, text_fg = T.DISABLED_BG, T.APP_BORDER, T.DISABLED_TEXT
        elif self.refreshing:
            fill, border, text_fg = T.SOURCE_CHIP_SELECTED, T.SOURCE_SELECTION_BORDER, T.SOURCE_SELECTION_INK
        elif self.command and self.pressed:
            fill, border, text_fg = T.SOURCE_CHIP_PRESSED, T.SOURCE_SELECTION_BORDER, T.SOURCE_SELECTION_INK
        elif self.command and (self.hover or self.focused):
            fill = T.APP_SURFACE_RAISED
            border = T.SOURCE_FOCUS if self.focused else self.border
            text_fg = self.fg
        else:
            fill, border, text_fg = self.fill, self.border, self.fg
        photo = surface_photo(width, height, height / 2, fill,
                              border, self.surface, None)
        self._photo = photo
        self.create_image(0, 0, anchor='nw', image=photo)
        x = round(12 * self._scale)
        if self.refreshing:
            sp_size = max(12, round(13 * self._scale))
            sp_key = (sp_size, text_fg, T.BORDER_STRONG, self._spin_phase)
            sp_photo = self._spin_photos.get(sp_key)
            if sp_photo is None:
                sp_photo = spinner_photo(sp_size, text_fg, track_color=T.BORDER_STRONG,
                                         phase=self._spin_phase, steps=8)
                self._spin_photos[sp_key] = sp_photo
            self._dot_photo = sp_photo
            self.create_image(x + round(4.5 * self._scale), height / 2,
                              anchor='center', image=sp_photo)
            x = round(23 * self._scale)
        elif self.dot:
            dot = dot_photo(max(6.0, 7.0 * self._scale), self.dot)
            self._dot_photo = dot
            self.create_image(x + round(3.5 * self._scale), height / 2,
                              anchor='center', image=dot)
            x = round(23 * self._scale)
        label = self.text
        room = width - x - round(12 * self._scale)
        if self.font.measure(label) > room:
            while label and self.font.measure(label + '…') > room:
                label = label[:-1]
            label += '…'
        self.create_text(x, height / 2, text=label, anchor='w',
                         fill=text_fg, font=self.font)


class TopBar(tk.Frame):
    def __init__(self, parent, height=64, on_refresh=None):
        super().__init__(parent, bg=T.APP_BG, height=height)
        self.pack_propagate(False)
        self.on_refresh = on_refresh
        chip_h = round(CONTROL_HEIGHT * self.winfo_fpixels('1i') / 96.0)
        left = tk.Frame(self, bg=T.APP_BG)
        left.pack(side='left', padx=(24, 0), pady=12)
        self.title_var = tk.StringVar(value='实时监控')
        self.subtitle_var = tk.StringVar(value='')
        tk.Label(left, textvariable=self.title_var, bg=T.APP_BG, fg=T.APP_TEXT,
                 font=ui_font(TYPE_PAGE, 'bold'), anchor='w').pack(anchor='w')
        self.subtitle_label = tk.Label(left, textvariable=self.subtitle_var,
                                       bg=T.APP_BG, fg=T.FAINT, font=ui_font(TYPE_AUX),
                                       anchor='w')
        self.subtitle_label.pack(anchor='w', pady=(0, 0))
        right = tk.Frame(self, bg=T.APP_BG)
        right.pack(side='right', padx=(0, 20), pady=12)
        self.refresh_button = MiniChip(right, '立即刷新', fill=T.APP_SURFACE,
                                       border=T.BORDER_STRONG, height=chip_h,
                                       command=self._manual_refresh)
        self.refresh_button.pack(side='left', padx=(0, 10))
        self.refresh_label = MiniChip(right, '', family=FONT,
                                      size=TYPE_CONTROL, bold=False, fill=T.APP_BG,
                                      border=T.APP_BG, fg=T.APP_MUTED, height=chip_h)
        self.refresh_label.pack(side='left', padx=(0, 10))
        self.status_var = tk.StringVar(value='空闲')
        self.status_chip = MiniChip(right, '空闲', dot=T.APP_MUTED,
                                    fill=T.APP_SURFACE_RAISED,
                                    border=T.BORDER_STRONG, height=chip_h)
        self.status_chip.pack(side='left', padx=(0, 8))
        self._default_model = ''
        self._has_model = False
        self.model_label = MiniChip(right, '',
                                    fill=T.APP_SURFACE, border=T.BORDER_STRONG,
                                    height=chip_h,
                                    max_width=round(chip_h / CONTROL_HEIGHT * 218))
        self._cockpit = False
        self._compact = None
        self.bind('<Configure>', self._on_configure, add='+')

    # The bar is the only chrome that cannot wrap; below these widths it drops
    # its least important read-outs instead of clipping the window edge.
    def _on_configure(self, event):
        if event.widget is not self:
            return
        width = event.width / snap_scale(self.winfo_fpixels('1i') / 96.0)
        level = (0 if width >= 840 else 1 if width >= 700 else
                 2 if width >= 470 else 3)
        if level != self._compact:
            self._apply_compact(level)

    def _apply_compact(self, level):
        self._compact = level
        for widget in (self.refresh_button, self.refresh_label,
                       self.status_chip, self.model_label):
            widget.pack_forget()
        if level < 3:
            self.refresh_button.pack(side='left', padx=(0, 10))
            self.refresh_label.pack(side='left', padx=(0, 10))
        if level < 2:
            self.status_chip.pack(side='left', padx=(0, 8))
        if level < 1 and self._has_model:
            self.model_label.pack(side='left')

    def set_page(self, key):
        title, subtitle = PAGE_META.get(key, ('Agent Bench', ''))
        self.title_var.set(title)
        self.subtitle_var.set(subtitle)
        if subtitle:
            if not self.subtitle_label.winfo_manager():
                self.subtitle_label.pack(anchor='w', pady=(0, 0))
        else:
            self.subtitle_label.pack_forget()
        self._cockpit = key in ('monitor', 'agent')
        if key not in ('monitor', 'agent'):
            self.set_model('')
        self._apply_compact(self._compact if self._compact is not None else 0)

    def set_model(self, text):
        """Show the real observed model; hide the chip when no live model is active."""
        cleaned = (text or '').strip()
        show = bool(cleaned and cleaned != '—')
        changed_vis = (show != self._has_model)
        self._has_model = show
        if show:
            if cleaned != self.model_label.text or self.model_label.fg != T.APP_TEXT:
                self.model_label.set_text(cleaned, fg=T.APP_TEXT)
        elif self.model_label.text:
            self.model_label.set_text('', fg=T.APP_MUTED)
        if changed_vis:
            self._apply_compact(self._compact if self._compact is not None else 0)

    def _manual_refresh(self):
        if self.on_refresh is not None:
            self.on_refresh()

    def set_refreshing(self, refreshing):
        if hasattr(self, 'refresh_button') and self.refresh_button.winfo_exists():
            self.refresh_button.set_refreshing(refreshing, '刷新中…')

    def note_refresh(self, text):
        self.refresh_label.set_text(text)

    def set_run_status(self, text, tone='ready'):
        colors = {'ready': T.APP_MUTED, 'live': T.APP_CYAN,
                  'warning': T.APP_WARNING, 'error': T.APP_ERROR}
        fg = colors.get(tone, T.APP_MUTED)
        self.status_var.set(text)
        self.status_chip.set_text(text, fg)
