"""Small native Tk buttons with rounded surfaces and keyboard focus."""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import ui_theme as T
from ui_theme import (BUTTON_HEIGHT, RADIUS_BUTTON, FOCUS_STROKE, TYPE_CONTROL,
                      make_font, text_font_family)
from ui_vector import VectorSurface, tk_hex


class RoundButton(tk.Canvas):
    """Shared rounded button supporting full Default / Hover / Pressed / Focus / Disabled states."""

    def __init__(self, master=None, *, text='', command=None, style='', state='normal',
                 width=None, takefocus=True, surface=None, **kwargs):
        self._text, self._command = str(text), command
        self._button_style, self._button_state = style, state
        self._hover = self._focused = self._pressed = False
        self._font = make_font(family=text_font_family(self._text),
                               size=TYPE_CONTROL)
        try:
            dpi = master.winfo_fpixels('1i') if master is not None else 96.0
        except (tk.TclError, AttributeError):
            dpi = 96.0
        self._scale = max(1.0, dpi / 96.0)
        if surface is not None:
            # Embedded on a surface that differs from the master's background
            # (e.g. a button drawn on a white card canvas).
            self._surface = surface
        else:
            try:
                self._surface = master.cget('background')
            except (tk.TclError, AttributeError):
                self._surface = ttk.Style(master).lookup('TFrame', 'background') or T.SURFACE
        self._surface = tk_hex(self, self._surface)
        pixels = max(int(68 * self._scale), self._font.measure(self._text) + int(28 * self._scale))
        if width:
            pixels = max(pixels, self._font.measure('0') * int(width) + int(24 * self._scale))
        super().__init__(master, width=pixels, height=int(BUTTON_HEIGHT * self._scale),
                         bg=self._surface,
                         highlightthickness=0, borderwidth=0, takefocus=takefocus,
                         cursor='arrow' if state == 'disabled' else 'hand2', **kwargs)
        self._vec = VectorSurface(self, self._surface)
        self.bind('<Configure>', lambda event: self._draw())
        self.bind('<Destroy>', lambda _: self._vec.destroy())
        self.bind('<Enter>', lambda event: self._set_hover(True))
        self.bind('<Leave>', lambda event: self._on_leave())
        self.bind('<FocusIn>', lambda event: self._set_focus(True))
        self.bind('<FocusOut>', lambda event: self._set_focus(False))
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<Return>', lambda event: self.invoke())
        self.bind('<space>', lambda event: self.invoke())
        self._draw()

    def _set_hover(self, value):
        self._hover = bool(value)
        self._draw()

    def _on_leave(self):
        self._hover = False
        self._pressed = False
        self._draw()

    def _set_focus(self, value):
        self._focused = bool(value)
        self._draw()

    def _press(self, _event):
        if self._button_state != 'disabled':
            self._pressed = True
            self.focus_set()
            self._draw()

    def _release(self, event):
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        if was_pressed and self._button_state != 'disabled':
            w = self.winfo_width() or int(super().cget('width'))
            h = self.winfo_height() or int(BUTTON_HEIGHT * self._scale)
            if 0 <= event.x <= w and 0 <= event.y <= h:
                return self.invoke()

    def invoke(self):
        if self._button_state != 'disabled' and callable(self._command):
            return self._command()

    def _draw(self):
        if not self.winfo_exists():
            return
        disabled = self._button_state == 'disabled'
        accent = 'Accent' in self._button_style
        if disabled:
            fill = T.APP_SURFACE_ALT if not accent else T.DISABLED_BG
        elif self._pressed:
            fill = T.SOURCE_CHIP_PRESSED
        elif accent:
            fill = T.ACCENT_HOVER if self._hover else T.PRIMARY
        else:
            fill = T.BUTTON_HOVER if self._hover else T.BUTTON_BG
        if disabled:
            foreground = T.DISABLED_TEXT
        elif self._pressed:
            foreground = T.SOURCE_SELECTION_INK
        elif accent:
            foreground = T.ON_ACCENT
        else:
            foreground = T.INK
        width = self.winfo_width() if self.winfo_width() > 1 else int(super().cget('width'))
        height = max(self.winfo_height(), int(BUTTON_HEIGHT * self._scale))
        outline = (T.SOURCE_FOCUS if self._focused and not disabled else
                   T.SOURCE_SELECTION_BORDER if self._pressed and not disabled else
                   None if accent or disabled else T.BORDER_STRONG)
        radius = int(RADIUS_BUTTON * self._scale)
        stroke = (FOCUS_STROKE if self._focused and not disabled else 1.0) * self._scale if outline else 0
        self.delete('btntext')
        self._vec.sync(width, height, self._surface)
        self._vec.set_base((width, height, fill, outline, radius, self._vec.ss),
                           lambda pen: pen.rounded(1, 1, width - 1, height - 1, radius,
                                                   fill=fill, outline=outline, width=stroke))
        self._vec.present()
        self.create_text(width / 2, height / 2, text=self._text, fill=foreground,
                         font=self._font, tags='btntext')

    def configure(self, cnf=None, **kwargs):
        if cnf is not None:
            if not isinstance(cnf, dict):
                return super().configure(cnf, **kwargs)
            kwargs = {**cnf, **kwargs}
        resize = False
        for name in ('text', 'command', 'style', 'state'):
            if name not in kwargs:
                continue
            value = kwargs.pop(name)
            if name == 'text':
                self._text = str(value)
                resize = True
            elif name == 'command':
                self._command = value
            elif name == 'style':
                self._button_style = value
            else:
                self._button_state = value
        if resize:
            kwargs['width'] = max(int(68 * self._scale),
                                 self._font.measure(self._text) + int(28 * self._scale))
        if kwargs:
            super().configure(**kwargs)
        self._draw()

    config = configure

    def cget(self, key):
        return {'text': self._text, 'state': self._button_state,
                'style': self._button_style, 'command': self._command}.get(key) if key in (
                    'text', 'state', 'style', 'command') else super().cget(key)

    def state(self, statespec=None):
        if statespec is None:
            return ('disabled',) if self._button_state == 'disabled' else ()
        self.configure(state='disabled' if 'disabled' in statespec else 'normal')

    def instate(self, statespec, callback=None, *args):
        result = all((self._button_state == 'disabled') == (state == 'disabled')
                     for state in statespec if state in ('disabled', '!disabled'))
        return callback(*args) if result and callback else result
