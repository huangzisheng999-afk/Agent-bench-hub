"""Small accessible Tk data-visualisation widgets.

Native Tk has no chart widgets, so these canvases draw labelled bars with
value text, a legend and an empty state. Colour is reinforced by stipple
patterns and text, which keeps the charts usable for colour-blind readers.
"""
from __future__ import annotations

import math
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from ui_bars import (AnimatedBarMixin, BarAnimator, CapsuleTooltip, dpi_scale,
                     ease_drawer, ease_out_ui, paint_track, paint_fill,
                     system_reduced_motion, capsule_rows, _row_span, _rect,
                     ROW_STEP_ROWS, BAR_SS)
import ui_theme as T
from ui_theme import (CHART_PASS, CHART_SCORING, CHART_UNSCORED, CHART_SYSTEM,
                      CHART_PENDING, FONT, CARD_SHADOW_DY, SCROLL_WIDTH, SCROLL_TRANSITION_MS,
                      SCROLL_THUMB_WIDTH, SCROLL_THUMB_HOVER_WIDTH, SCROLL_MIN_THUMB,
                      RADIUS_CARD, BAR_ENTRANCE_MS, BAR_UPDATE_MS, BAR_SHEEN_PERIOD_MS,
                      BAR_HEIGHT_BENCH, BAR_HEIGHT_ROW)
from ui_vector import VectorSurface, blend, tk_hex


def _scroll_track(master):
    """A transparent track is the host surface colour, so the bar blends in."""
    if master is not None:
        for option in ('bg', 'background'):
            try:
                value = master.cget(option)
            except (tk.TclError, AttributeError):
                continue
            if value:
                return tk_hex(master, value)
    return T.BG


def _rgb(color):
    color = color.lstrip('#')
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def _hex(rgb):
    return '#%02X%02X%02X' % tuple(max(0, min(255, int(c))) for c in rgb)


class SoftScrollbar(tk.Canvas):
    """Capsule scrollbar: 13px gutter, 9px thumb, 11px on hover/drag.

    The whole 13px column is the hit area, the thumb is a true antialiased pill
    (supersampled vector raster, not a Tk polygon), and the gutter stays reserved
    when the content fits so revealing or hiding the thumb never shifts layout.
    Drag, trough paging, wheel and keyboard scrolling are unchanged.  A brief
    hold keeps the thumb alive across content rebuilds that momentarily report a
    full-range viewport.
    """

    def __init__(self, master=None, *, orient='vertical', command=None,
                 thickness=None, thumb=None, thumb_hover=None, thumb_active=None,
                 track=None, **kwargs):
        self.vertical = str(orient).startswith('v')
        try:
            dpi = master.winfo_fpixels('1i') if master is not None else 96.0
        except (tk.TclError, AttributeError):
            dpi = 96.0
        self._scale = max(1.0, dpi / 96.0)
        self._gutter = int(thickness or max(12, round(SCROLL_WIDTH * self._scale)))
        self._rest_w = max(6.0, SCROLL_THUMB_WIDTH * self._scale)
        self._hot_w = max(self._rest_w + 1, SCROLL_THUMB_HOVER_WIDTH * self._scale)
        self._thumb_color = thumb or T.SCROLL_THUMB
        self._hover_color = thumb_hover or T.SCROLL_THUMB_HOVER
        self._active_color = thumb_active or T.SCROLL_THUMB_ACTIVE
        self._track_bg = track or _scroll_track(master)
        kwargs.setdefault('background', self._track_bg)
        kwargs.setdefault('highlightthickness', 0)
        kwargs.setdefault('borderwidth', 0)
        super().__init__(master, width=self._gutter if self.vertical else 2,
                         height=2 if self.vertical else self._gutter,
                         takefocus=1, cursor='arrow', **kwargs)
        self._command = command
        self._lo, self._hi = 0.0, 1.0
        self._hover = False
        self._drag = None
        self._color = _rgb(self._thumb_color)
        self._width_now = self._rest_w
        self._anim_after = None
        self._hide_after = None
        self._thumb_visible = False
        self._surface = VectorSurface(self, self._track_bg)
        self.bind('<Configure>', lambda _: self._draw())
        self.bind('<Enter>', lambda _: self._set_hover(True))
        self.bind('<Leave>', lambda _: self._set_hover(False))
        self.bind('<Button-1>', self._press)
        self.bind('<B1-Motion>', self._motion)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<Up>', lambda _: self._scroll(-1))
        self.bind('<Down>', lambda _: self._scroll(1))
        self.bind('<Prior>', lambda _: self._page(-1))
        self.bind('<Next>', lambda _: self._page(1))
        self.bind('<Home>', lambda _: self._moveto(0.0))
        self.bind('<End>', lambda _: self._moveto(1.0))
        self.bind('<Destroy>', lambda _: (self._cancel_anim(), self._cancel_hide(),
                                          self._surface.destroy()))
        self._draw()

    # ttk-compatible API -----------------------------------------------------
    def set(self, lo, hi):
        try:
            lo, hi = float(lo), float(hi)
        except (TypeError, ValueError):
            return
        if (lo, hi) == (self._lo, self._hi):
            return
        self._lo, self._hi = lo, hi
        if self._scrollable():
            self._cancel_hide()
            self._thumb_visible = True
            self._draw()
        elif self._thumb_visible:
            # Content rebuilds emit a transient full-range viewport; hold the
            # pill for a beat instead of letting it blink out mid-refresh.
            self._cancel_hide()
            self._hide_after = self.after(220, self._hide_thumb)
        else:
            self._draw()

    def _hide_thumb(self):
        self._hide_after = None
        if not self._scrollable():
            self._thumb_visible = False
            self._draw()

    def _cancel_hide(self):
        if self._hide_after is not None:
            try:
                self.after_cancel(self._hide_after)
            except tk.TclError:
                pass
            self._hide_after = None

    def configure(self, cnf=None, **kwargs):
        if cnf:
            if not isinstance(cnf, dict):
                return super().configure(cnf, **kwargs)
            kwargs = {**cnf, **kwargs}
        command = kwargs.pop('command', None)
        if command is not None:
            self._command = command
            self._draw()
        if kwargs:
            return super().configure(**kwargs)

    config = configure

    # geometry ---------------------------------------------------------------
    @property
    def dragging(self):
        return self._drag is not None

    def _span(self):
        width = max(2, self.winfo_width())
        height = max(2, self.winfo_height())
        length = height if self.vertical else width
        pad = max(2, round(3 * self._scale))
        return width, height, max(8, length - pad * 2), pad

    def _scrollable(self):
        return (self._hi - self._lo) < 0.999

    def _thumb_box(self):
        width, height, span, pad = self._span()
        extent = max(SCROLL_MIN_THUMB * self._scale, span * max(0.04, self._hi - self._lo))
        extent = min(extent, span)
        travel = max(0.0, span - extent)
        share = self._lo / max(1e-9, 1.0 - (self._hi - self._lo))
        offset = pad + travel * max(0.0, min(1.0, share))
        if self.vertical:
            return (0, offset, width, offset + extent)
        return (offset, 0, offset + extent, height)

    def _paint_track(self, pen):
        width, height, span, pad = self._span()
        inset = max(1.0, 1.5 * self._scale)
        color = _hex(_rgb(blend(self._track_bg, T.SCROLL_TRACK, 0.55)))
        if self.vertical:
            pen.rounded(inset, pad - 1, width - inset, height - pad + 1,
                        (width - 2 * inset) / 2, fill=color)
        else:
            pen.rounded(pad - 1, inset, width - pad + 1, height - inset,
                        (height - 2 * inset) / 2, fill=color)

    def _paint_thumb(self, pen):
        if not self._thumb_visible or not self._scrollable():
            return
        x0, y0, x1, y1 = self._thumb_box()
        w = self._width_now
        if self.vertical:
            cx = (x0 + x1) / 2
            pen.rounded(cx - w / 2, y0, cx + w / 2, y1, w / 2, fill=_hex(self._color))
        else:
            cy = (y0 + y1) / 2
            pen.rounded(x0, cy - w / 2, x1, cy + w / 2, w / 2, fill=_hex(self._color))

    def _draw(self):
        if not self.winfo_exists():
            return
        self._sync_dpi()
        width, height = max(2, self.winfo_width()), max(2, self.winfo_height())
        self._surface.sync(width, height, self._track_bg)
        self._surface.set_base((width, height, self._track_bg, self._scale),
                               self._paint_track)
        self._surface.present(self._paint_thumb)

    def _sync_dpi(self):
        try:
            dpi = self.winfo_fpixels('1i')
        except tk.TclError:
            return
        factor = max(1.0, dpi / 96.0)
        if abs(factor - self._scale) <= 0.01:
            return
        self._scale = factor
        self._gutter = max(12, round(SCROLL_WIDTH * factor))
        self._rest_w = max(6.0, SCROLL_THUMB_WIDTH * factor)
        self._hot_w = max(self._rest_w + 1, SCROLL_THUMB_HOVER_WIDTH * factor)
        self.configure(width=self._gutter if self.vertical else 2,
                       height=2 if self.vertical else self._gutter)
        self._surface.invalidate()

    # colour + width cross-fade (180ms) --------------------------------------
    def _state_color(self):
        if self._drag:
            return self._active_color
        if self._hover:
            return self._hover_color
        return self._thumb_color

    def _state_width(self):
        return self._hot_w if (self._hover or self._drag) else self._rest_w

    def _cancel_anim(self):
        if self._anim_after is not None:
            try:
                self.after_cancel(self._anim_after)
            except tk.TclError:
                pass
            self._anim_after = None

    def _sync_color(self):
        target = _rgb(self._state_color())
        reduced = system_reduced_motion()
        target_w = self._rest_w if reduced else self._state_width()
        self._cancel_anim()
        if reduced or (self._color == target and abs(self._width_now - target_w) < 0.05):
            self._color, self._width_now = target, target_w
            self._draw()
            return
        start, start_w = self._color, self._width_now
        began = time.monotonic()
        duration = max(1.0, float(SCROLL_TRANSITION_MS))

        def step():
            elapsed_ms = (time.monotonic() - began) * 1000.0
            progress = min(1.0, elapsed_ms / duration)
            eased = ease_out_ui(progress)
            self._color = tuple(round(a + (b - a) * eased)
                                for a, b in zip(start, target))
            self._width_now = start_w + (target_w - start_w) * eased
            self._draw()
            if progress < 1.0 and self.winfo_exists():
                self._anim_after = self.after(16, step)
            else:
                self._anim_after = None
                self._color, self._width_now = target, target_w
                self._draw()

        self._anim_after = self.after(16, step)

    def _set_hover(self, value):
        self._hover = bool(value)
        self._sync_color()

    def _inside_thumb(self, x, y):
        x0, y0, x1, y1 = self._thumb_box()
        return x0 <= x <= x1 and y0 <= y <= y1

    # interaction ------------------------------------------------------------
    def _press(self, event):
        self.focus_set()
        if not self._scrollable() or not self._thumb_visible:
            return
        if self._inside_thumb(event.x, event.y):
            span = self._span()[2]
            extent = min(span, max(SCROLL_MIN_THUMB * self._scale,
                                   span * max(0.04, self._hi - self._lo)))
            self._drag = (event.x, event.y, self._lo,
                          max(1.0, span - extent), self._hi - self._lo)
            self._sync_color()
        else:
            self._page(-1 if ((event.y if self.vertical else event.x) <
                              (self._thumb_box()[1] if self.vertical
                               else self._thumb_box()[0])) else 1)

    def _motion(self, event):
        if not self._drag:
            return
        x0, y0, lo, travel, visible = self._drag
        delta = (event.y - y0) if self.vertical else (event.x - x0)
        amount = delta / travel * (1.0 - visible)
        self._moveto(lo + amount)

    def _release(self, _=None):
        self._drag = None
        self._sync_color()

    def _moveto(self, value):
        if callable(self._command):
            self._command('moveto', max(0.0, min(1.0, value)))

    def _scroll(self, steps):
        if callable(self._command):
            self._command('scroll', steps, 'units')

    def _page(self, direction):
        amount = max(0.1, (self._hi - self._lo) * 0.9)
        self._moveto(self._lo + direction * amount)


class SoftScrolledText(ScrolledText):
    """ScrolledText with the ultra-thin sage scrollbar (no native arrows)."""

    def __init__(self, master=None, **kwargs):
        super().__init__(master, **kwargs)
        bg = self.cget('bg')
        self.frame.configure(bg=bg)
        self.vbar.destroy()
        self.vbar = SoftScrollbar(self.frame, orient='vertical', command=self.yview, track=bg)
        self.vbar.pack(side='right', fill='y')
        self.configure(yscrollcommand=self.vbar.set)


class SideDrawer(tk.Frame):
    """Right-side overlay drawer that never reflows the page underneath.

    The panel slides in over the current page (``place``), hosts its own
    scrollable body, closes on the X or Escape, and cancels its animation on
    destroy.  It is used for Agent configuration details.
    """

    def __init__(self, parent, *, title='', subtitle='', width=None,
                 on_close=None, background=None):
        background = T.BG if background is None else background
        super().__init__(parent, bg=background, highlightthickness=0, borderwidth=0)
        self.parent = parent
        self.on_close = on_close
        self._scale = max(1.0, parent.winfo_fpixels('1i') / 96.0)
        self._width = width or int(430 * self._scale)
        self._open = False
        self._after = None
        self._target = 0
        self.card = RoundedCard(self, height=400, padding=18, background=background,
                                fill=T.SURFACE, border=T.CARD_BORDER, radius=RADIUS_CARD,
                                fill_height=True)
        self.card.pack(fill='both', expand=True)
        body = self.card.body
        header = tk.Frame(body, bg=T.SURFACE)
        header.pack(fill='x')
        titles = tk.Frame(header, bg=T.SURFACE)
        titles.pack(side='left', fill='x', expand=True)
        self.title_var = tk.StringVar(value=title)
        self.subtitle_var = tk.StringVar(value=subtitle)
        tk.Label(titles, textvariable=self.title_var, bg=T.SURFACE, fg=T.INK,
                 font=(FONT, 12, 'bold'), anchor='w').pack(fill='x')
        tk.Label(titles, textvariable=self.subtitle_var, bg=T.SURFACE, fg=T.MUTED,
                 font=(FONT, 8), anchor='w').pack(fill='x', pady=(1, 0))
        close = tk.Label(header, text='×', bg=T.SURFACE, fg=T.MUTED,
                         font=(FONT, 14, 'bold'), padx=8, cursor='hand2')
        close.pack(side='right', anchor='n')
        close.bind('<Button-1>', lambda _: self.hide())
        close.bind('<Enter>', lambda _: close.configure(fg=T.INK, bg=T.SELECTED))
        close.bind('<Leave>', lambda _: close.configure(fg=T.MUTED, bg=T.SURFACE))
        tk.Frame(body, bg=T.BORDER, height=1).pack(fill='x', pady=(10, 8))
        self.scroll = ScrollHost(body, background=T.SURFACE)
        self.scroll.pack(fill='both', expand=True)
        self.inner = self.scroll.inner
        tk.Label(body, text='敏感密钥不会在此显示。', bg=T.SURFACE, fg=T.FAINT,
                 font=(FONT, 8), anchor='w').pack(fill='x', pady=(8, 0))
        self.bind('<Destroy>', lambda _: self._cancel(), add='+')
        parent.bind('<Configure>', self._on_parent_configure, add='+')

    def _cancel(self):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _on_parent_configure(self, event):
        if not self._open or event.widget is not self.parent:
            return
        width = self.parent.winfo_width()
        height = self.parent.winfo_height()
        if width > 2 and height > 2:
            self._width = min(self._width, max(300, width - 48))
            self.place_configure(x=max(0, width - self._width), y=0,
                                 width=self._width, height=height)

    def show(self):
        parent = self.parent
        width = max(320, parent.winfo_width())
        height = max(240, parent.winfo_height())
        self._width = min(int(430 * self._scale), max(300, width - 48))
        self._open = True
        self.place(x=width, y=0, width=self._width, height=height, anchor='nw')
        self.lift()
        self._slide_to(width - self._width)

    def hide(self):
        if not self._open:
            return
        self._open = False
        self._slide_to(self.parent.winfo_width(), done=self._hide_done)

    def _hide_done(self):
        self.place_forget()
        if callable(self.on_close):
            self.on_close()

    def _slide_to(self, target, done=None):
        self._cancel()
        if system_reduced_motion():
            try:
                self.place_configure(x=int(target))
            except tk.TclError:
                pass
            if done:
                done()
            return
        start = self.winfo_x() if self.winfo_ismapped() else self.parent.winfo_width()
        closing = target > start
        duration = float(T.DRAWER_CLOSE_MS if closing else T.DRAWER_OPEN_MS)
        began = time.monotonic()

        def step():
            elapsed_ms = (time.monotonic() - began) * 1000.0
            progress = min(1.0, elapsed_ms / duration)
            eased = ease_drawer(progress)
            x = int(start + (target - start) * eased)
            try:
                self.place_configure(x=x)
            except tk.TclError:
                self._after = None
                return
            if progress < 1.0:
                self._after = self.after(16, step)
            else:
                self._after = None
                if done:
                    done()

        self._after = self.after(16, step)


class RoundedCard(tk.Canvas):
    """Rounded surface that hosts ordinary Tk widgets.

    The background shape is only rebuilt when the canvas geometry actually
    changes and the height fit is coalesced through ``after_idle`` so a
    Configure -> configure(height) -> Configure chain cannot loop.  Both keep
    resize/scroll repaint work proportional to real changes.
    """

    def __init__(self, parent, height=120, padding=14, radius=RADIUS_CARD,
                 background=None, fill=None, border=None, fill_height=False,
                 shadow=True, **kwargs):
        background = T.BG if background is None else background
        fill = T.SURFACE if fill is None else fill
        border = T.CARD_BORDER if border is None else border
        super().__init__(parent, height=height, background=background, highlightthickness=0,
                         borderwidth=0, **kwargs)
        self._padding, self._radius = padding, radius
        self._min_height = height
        self._fill_height = bool(fill_height)
        self._fill, self._border = fill, border
        self._shadow = bool(shadow)
        self._background = background
        self._shape_key = None
        self._shape_size = (0, 0)
        self._shape_after = None
        self._win_size = None
        self._fit_after = None
        self._surface = VectorSurface(self, background, ss=2)
        self.body = tk.Frame(self, bg=fill)
        self._window = self.create_window(padding, padding, window=self.body, anchor='nw')
        self.bind('<Configure>', self._redraw)
        self.bind('<Destroy>', lambda _: (self._cancel_fit(), self._cancel_shape(),
                                          self._surface.destroy()))
        self.body.bind('<Configure>', self._schedule_fit)

    def _cancel_shape(self):
        if self._shape_after is not None:
            try:
                self.after_cancel(self._shape_after)
            except tk.TclError:
                pass
            self._shape_after = None

    def _cancel_fit(self):
        if self._fit_after is not None:
            try:
                self.after_cancel(self._fit_after)
            except tk.TclError:
                pass
            self._fit_after = None

    def _schedule_fit(self, _=None):
        if self._fit_after is None and self.winfo_exists():
            self._fit_after = self.after_idle(self._fit_body)

    def _fit_body(self):
        self._fit_after = None
        if not self.winfo_exists() or self._fill_height:
            return
        width = max(1, self.body.winfo_width())
        for child in self.body.winfo_children():
            if isinstance(child, tk.Label) and int(child.cget('wraplength')):
                if int(child.cget('wraplength')) != width:
                    child.configure(wraplength=width)
        needed = max(self._min_height, self.body.winfo_reqheight() + self._padding * 2)
        current = int(self.cget('height'))
        if abs(current - needed) > 2:
            self.configure(height=needed)

    def _redraw(self, _=None):
        width, height = max(2, self.winfo_width()), max(2, self.winfo_height())
        # Re-setting an unchanged window size still invalidates the embedded
        # frame and flashes the canvas background for one paint; skip it.
        win_size = (max(20, width - 2 * self._padding),
                    max(20, height - 2 * self._padding) if self._fill_height else None)
        if win_size != self._win_size:
            self._win_size = win_size
            self.itemconfigure(self._window, width=win_size[0])
            if self._fill_height:
                self.itemconfigure(self._window, height=win_size[1])
        key = (width, height, self._radius, self._fill, self._border, self._shadow)
        if key == self._shape_key:
            return
        self._shape_key = key
        self._shape_size = (width, height)
        # Coalesce resize bursts: one supersampled raster per settled geometry,
        # not one per Configure event during a window drag.
        if self._shape_after is None and self.winfo_exists():
            self._shape_after = self.after(24, self._render_shape)

    def _render_shape(self):
        self._shape_after = None
        if not self.winfo_exists():
            return
        width, height = self._shape_size
        self._surface.sync(width, height, self._background)
        self._surface.set_base((width, height, self._radius, self._fill, self._border,
                                self._shadow, self._surface.ss), self._paint_card)
        self._surface.present()

    def _paint_card(self, pen):
        width, height = self._shape_size
        if self._shadow:
            pen.rounded(1, CARD_SHADOW_DY, width - 1, height, self._radius + 1,
                        fill=T.CARD_SHADOW)
        pen.rounded(1, 1, width - 1, height - CARD_SHADOW_DY, self._radius,
                    fill=self._fill, outline=self._border, width=1)

OUTCOME_KEYS = ('passed', 'scoring', 'unscored', 'system', 'pending')
OUTCOME_TEXT = {'passed': '已通过', 'scoring': '评分未通过', 'unscored': '评分缺失',
                'system': '执行异常', 'pending': '待完成'}
OUTCOME_FILL = {'passed': CHART_PASS, 'scoring': CHART_SCORING, 'unscored': CHART_UNSCORED,
                'system': CHART_SYSTEM, 'pending': CHART_PENDING}
OUTCOME_STIPPLE = {'passed': '', 'scoring': 'gray50', 'unscored': 'gray25',
                   'system': 'gray75', 'pending': 'gray12'}
OUTCOME_PATTERN_TEXT = {'passed': '', 'scoring': '（斜纹）', 'unscored': '（竖纹）',
                        'system': '（密纹）', 'pending': '（浅色）'}


class WheelRouter:
    """One toplevel wheel binding per root that scrolls the nearest host.

    Binding every descendant at build time loses coverage whenever a page
    rebuilds its children (metrics rows, comparison cards, logs) and double
    scrolls nested areas.  This router resolves the nearest ``ScrollHost`` at
    event time instead, so dynamically created widgets work without rebinding
    and nested hosts keep ownership.  Native scrollables (Text/Treeview/
    Listbox/Combobox) are left to their own class bindings.
    """

    NATIVE_SCROLLABLE = {'Text', 'Treeview', 'Listbox', 'TCombobox', 'TSpinbox', 'Menu'}
    _roots = {}

    def __init__(self, root):
        self.root = root
        self.hosts = set()
        self._remainder = 0

    @classmethod
    def for_widget(cls, widget):
        root = widget.winfo_toplevel()
        router = cls._roots.get(str(root))
        if router is None or router.root is not root:
            router = cls(root)
            cls._roots[str(root)] = router
            root.bind('<MouseWheel>', router._on_wheel, add='+')
        return router

    def add(self, host):
        self.hosts.add(host)

    def discard(self, host):
        self.hosts.discard(host)

    def _on_wheel(self, event):
        widget = event.widget
        host = None
        while widget is not None:
            if isinstance(widget, ScrollHost):
                host = widget
                break
            try:
                widget_class = widget.winfo_class()
            except tk.TclError:
                return
            if widget_class in self.NATIVE_SCROLLABLE:
                self._remainder = 0
                return
            widget = getattr(widget, 'master', None)
        if host is None or host not in self.hosts or not host.canvas.winfo_exists():
            return
        delta = int(getattr(event, 'delta', 0) or 0)
        if not delta:
            return
        # Precision touchpads send fractions of a notch; accumulate them so a
        # slow gesture moves by lines instead of jumping a third of a page.
        self._remainder += delta
        steps = int(self._remainder / 120)
        if not steps:
            return 'break'
        self._remainder -= steps * 120
        host.canvas.yview_scroll(-steps * 3, 'units')
        return 'break'


class ScrollHost(tk.Frame):
    """The single vertical scroll area of a page.

    Layout stability contract (this is what keeps the page from distorting
    while the right scrollbar is dragged):

    * the scroll region width is *pinned* to the viewport width — a transient
      wide child can never create horizontal overflow, so content is never
      squeezed, clipped or jittered sideways;
    * the region height is applied only when it actually changed, and never
      while the scrollbar thumb is being dragged — remapping the drag
      fraction mid-gesture is what made cards jump and the thumb slip;
    * the inner window width follows the canvas exactly (the capsule
      scrollbar gutter is reserved at all times, so showing or hiding the
      thumb never changes the content width);
    * region updates are coalesced through one idle callback, so 4 Hz live
      data cannot trigger a layout storm.
    """

    def __init__(self, parent, background=None, height=None):
        background = T.BG if background is None else background
        super().__init__(parent, bg=background)
        self.canvas = tk.Canvas(self, bg=background, highlightthickness=0, borderwidth=0)
        if height:
            self.canvas.configure(height=height)
        # Whole-line wheel scrolling.  With yscrollincrement=0 Tk moves a tenth
        # of the viewport per unit, so the old three-units-per-notch jumped ~30%
        # of the page and read as content smearing while scrolling.
        try:
            scale = max(1.0, self.winfo_fpixels('1i') / 96.0)
        except tk.TclError:
            scale = 1.0
        self._scroll_unit = max(8, int(round(26 * scale)))
        self.canvas.configure(yscrollincrement=self._scroll_unit)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.scrollbar = SoftScrollbar(self, orient='vertical',
                                       command=self.canvas.yview,
                                       track=background)
        self.scrollbar.pack(side='right', fill='y')
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.inner = tk.Frame(self.canvas, bg=background)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self._inner_w = None
        self._inner_size = None
        self._region_after = None
        self._region = None
        self.inner.bind('<Configure>', self._schedule_region)
        self.canvas.bind('<Configure>', self._on_canvas_configure)
        self.bind('<Destroy>', lambda _: self._cancel_region())
        self._router = WheelRouter.for_widget(self)
        self._router.add(self)
        self.bind('<Destroy>', lambda _: self._router.discard(self), add='+')
        self.refresh_bindings()

    def _on_canvas_configure(self, event):
        if event.width != self._inner_w:
            self._inner_w = event.width
            self.canvas.itemconfigure(self._window, width=event.width)
            # A viewport width change invalidates the pinned region width.
            self._region = None
        self._schedule_region()

    def _cancel_region(self):
        if self._region_after is not None:
            try:
                self.after_cancel(self._region_after)
            except tk.TclError:
                pass
            self._region_after = None

    def _schedule_region(self, event=None):
        if event is not None and event.widget is self.inner:
            size = (int(event.width), int(event.height))
            if size == self._inner_size:
                # Scrolling only moves the inner frame; its size does not change,
                # so the scroll region must not be recomputed on every wheel tick.
                return
            self._inner_size = size
        if self._region_after is None and self.canvas.winfo_exists():
            self._region_after = self.after_idle(self._update_region)

    def _update_region(self):
        self._region_after = None
        if not self.canvas.winfo_exists():
            return
        bbox = self.canvas.bbox('all')
        width = self._inner_w or (bbox[2] - bbox[0] if bbox else 1)
        height = (bbox[3] - bbox[1]) if bbox else 1
        region = (0, 0, max(1, int(width)), max(1, int(height)))
        if region == self._region:
            return
        if self.scrollbar.dragging:
            # Never remap the drag fraction mid-gesture; retry shortly so the
            # new height lands as soon as the thumb is released.
            self._region_after = self.after(120, self._update_region)
            return
        self._region = region
        self.canvas.configure(scrollregion=region)

    def _wheel(self, event):
        self.canvas.yview_scroll(-int(event.delta / 120) * 3, 'units')

    def refresh_bindings(self):
        """Compatibility hook.

        Wheel routing is resolved at event time by ``WheelRouter``; existing
        callers keep working and newly created children need no rebinding.
        """
        self._schedule_region()


class SegmentedProgress(AnimatedBarMixin, tk.Canvas):
    """Benchmark outcome composition: one continuous capsule, true ratios.

    Segments are the mutually exclusive outcome counts over their shared
    total; widths are the exact shares, boundaries glide when data updates,
    and a quiet sheen drifts inside the pending segment while — and only
    while — runs are actually in flight.  Hovering reports name, count and
    percentage straight from the counts, never from the animation state.
    """

    def __init__(self, parent, height=66, **kwargs):
        kwargs.setdefault('background', T.SURFACE)
        kwargs.setdefault('highlightthickness', 0)
        super().__init__(parent, height=height, **kwargs)
        self._counts = {}
        self._anim = BarAnimator()
        for key in OUTCOME_KEYS:
            self._anim.set_value(key, 0.0)
        self._entered = False
        self._phase = 0.0
        self._empty = '暂无运行记录'
        self._hover_key = None
        self._bar_hover = False
        self._tooltip = None
        self._reduced = system_reduced_motion()
        self._scale = dpi_scale(self)
        self._vec = VectorSurface(self, self.cget('bg'), ss=BAR_SS)
        self._bar_loop_init()
        self.bind('<Configure>', lambda _: self.redraw())
        self.bind('<Motion>', self._on_motion)
        self.bind('<Leave>', self._on_leave)
        self.bind('<Destroy>', lambda _: (self._bar_stop(), self._vec.destroy(),
                                          self._tooltip.destroy() if self._tooltip else None))

    # ------------------------------------------------------------------ data
    def set_data(self, counts, empty_text=None):
        new_counts = {key: int((counts or {}).get(key, 0)) for key in OUTCOME_KEYS}
        if empty_text:
            self._empty = empty_text
        if new_counts == self._counts and self._entered:
            return
        self._counts = new_counts
        total = sum(new_counts.values())
        shares = {key: new_counts[key] / total if total else 0.0
                  for key in OUTCOME_KEYS}
        if not total:
            for key in OUTCOME_KEYS:
                self._anim.retarget(key, 0.0, BAR_UPDATE_MS)
            self._entered = True
        elif not self._entered:
            if self.winfo_ismapped():
                self._play_entrance(shares)
            # Unmapped: keep channels at 0; entrance plays on first <Map>.
        else:
            for key in OUTCOME_KEYS:
                self._anim.retarget(key, shares[key], BAR_UPDATE_MS)
        self.redraw()
        self._bar_kick()

    def _play_entrance(self, shares):
        self._entered = True
        if self._reduced:
            for key in OUTCOME_KEYS:
                self._anim.set_value(key, shares[key])
            return
        for key in OUTCOME_KEYS:
            self._anim.retarget(key, shares[key], BAR_ENTRANCE_MS)

    def _bar_map(self, mapped):
        super()._bar_map(mapped)
        if mapped and not self._entered and sum(self._counts.values()):
            total = sum(self._counts.values())
            self._play_entrance({key: self._counts[key] / total
                                 for key in OUTCOME_KEYS})
            self.redraw()

    # ----------------------------------------------------------------- frame
    def _bar_frame(self):
        moving = self._anim.step()
        sheen_active = (self._counts.get('pending', 0) > 0
                        and not self._reduced and self._entered)
        if sheen_active:
            self._phase = (self._phase
                           + self.BAR_FRAME_MS / BAR_SHEEN_PERIOD_MS) % 1.0
        self.redraw()
        return moving or sheen_active

    # ----------------------------------------------------------------- hover
    def _bar_box(self):
        width = max(self.winfo_width(), 240)
        bar_h = self._bar_height()
        y0 = int(4 * self._scale)
        return 1, y0, width - 1, y0 + bar_h

    def _bar_height(self):
        height = max(self.winfo_height(), 40)
        return max(10, min(int(BAR_HEIGHT_BENCH * self._scale),
                           height - int(30 * self._scale)))

    def _segment_at(self, x):
        total = sum(self._counts.values())
        if not total:
            return None
        x0, _, x1, _ = self._bar_box()
        frac = (x - x0) / max(1, (x1 - x0))
        if not 0.0 <= frac <= 1.0:
            return None
        cursor = 0.0
        for key in OUTCOME_KEYS:
            cursor += self._counts[key] / total
            if frac <= cursor:
                return key
        return OUTCOME_KEYS[-1]

    def _on_motion(self, event):
        x0, y0, x1, y1 = self._bar_box()
        inside = x0 <= event.x <= x1 and y0 - 2 <= event.y <= y1 + 2
        key = self._segment_at(event.x) if inside else None
        over_bar = inside and sum(self._counts.values()) > 0
        if key != self._hover_key or over_bar != self._bar_hover:
            self._hover_key, self._bar_hover = key, over_bar
            self.redraw()
        if key is not None:
            total = sum(self._counts.values())
            count = self._counts.get(key, 0)
            text = (f'{OUTCOME_TEXT[key]} {count} · {count / total:.0%}\n'
                    f'共 {total} 场 · 各状态互斥计数')
            if self._tooltip is None:
                self._tooltip = CapsuleTooltip(self.winfo_toplevel())
            self._tooltip.show(text, event.x_root, event.y_root)
        elif self._tooltip is not None:
            self._tooltip.hide()

    def _on_leave(self, _event=None):
        if self._hover_key is not None or self._bar_hover:
            self._hover_key, self._bar_hover = None, False
            self.redraw()
        if self._tooltip is not None:
            self._tooltip.hide()

    # ----------------------------------------------------------------- paint
    @property
    def text_summary(self):
        total = sum(self._counts.values())
        if not total:
            return self._empty
        return '，'.join(f'{OUTCOME_TEXT[key]} {self._counts[key]}' for key in OUTCOME_KEYS)

    def redraw(self):
        if not self.winfo_exists():
            return
        width = max(self.winfo_width(), 240)
        height = max(self.winfo_height(), 40)
        total = sum(self._counts.values())
        self.delete('legend')
        self._vec.sync(width, height, self.cget('bg'))
        x0, bar_y0, x1, bar_y1 = self._bar_box()
        if not total:
            self._vec.set_base((width, height, 'empty', self._bar_hover,
                                self._vec.ss),
                               lambda pen: paint_track(pen, x0, bar_y0, x1, bar_y1,
                                                       hover=self._bar_hover))
            self._vec.present()
            self.create_text(width / 2, (bar_y0 + bar_y1) / 2, text=self._empty,
                             fill=T.MUTED, font=(FONT, 9), tags='legend')
            return
        spans = []
        x = float(x0)
        usable = x1 - x0
        for key in OUTCOME_KEYS:
            share = max(0.0, self._anim.value(key))
            span = usable * share
            if self._counts.get(key, 0) > 0 and span > 0.05:
                spans.append((key, x, span))
            x += span
        phase = round(self._phase, 3) if (self._counts.get('pending', 0)
                                          and not self._reduced) else None
        hover = self._hover_key if self._bar_hover else None
        # The track is static: rasterised once per size/hover.  Segments move,
        # so they are the per-frame dynamic layer on top of the cached base.
        self._vec.set_base((width, height, self._bar_hover, self._vec.ss),
                           lambda pen: paint_track(pen, x0, bar_y0, x1, bar_y1,
                                                   hover=self._bar_hover))
        self._vec.present(lambda pen: self._paint_segments(pen, x0, x1, bar_y0,
                                                           bar_y1, spans, phase,
                                                           hover))
        self._draw_chips(spans, bar_y0, bar_y1, width)
        self._draw_legend(width, height, bar_y1)

    def _paint_segments(self, pen, x0, x1, y0, y1, spans, phase, hover_key):
        bar_span = x1 - x0
        for key, seg_x, span in spans:
            frac0 = (seg_x - x0) / bar_span
            frac1 = (seg_x + span - x0) / bar_span
            sheen_phase = strength = None
            if key == 'pending' and phase is not None and span > 8:
                sheen_phase, strength = phase, 0.5
            fill = OUTCOME_FILL[key]
            if hover_key == key:
                fill = blend(fill, '#FFFFFF', 0.09)
            self._paint_segment(pen, x0, y0, x1, y1, frac0, frac1, fill,
                                sheen_phase, strength)

    @staticmethod
    def _paint_segment(pen, x0, y0, x1, y1, frac0, frac1, color,
                       sheen_phase, sheen_strength):
        """One slice of the continuous capsule.

        The outer silhouette stays one unbroken capsule: the first visible
        segment owns the rounded left cap, the last owns the rounded right
        cap, and interior boundaries are exact straight joins — no gaps, no
        double rounding, widths strictly proportional to the counts.
        """
        if frac1 - frac0 < 0.0004:
            return
        height = y1 - y0
        track_radius = min(height / 2.0, (x1 - x0) / 2.0)
        step = ROW_STEP_ROWS / max(1, pen.ss)
        top = blend(color, '#FFFFFF', 0.16)
        seg_left = x0 + (x1 - x0) * frac0
        seg_right = x0 + (x1 - x0) * frac1
        cap_right = frac1 >= 0.9996
        lead = track_radius if cap_right else 0.0
        for y in capsule_rows(x0, y0, x1, y1, step):
            # The track's own row span provides the rounded left cap for the
            # first segment and keeps every slice inside the capsule.
            tl, tr = _row_span(x0, x1, y0, y1, track_radius, y)
            left = max(seg_left, tl)
            right = min(seg_right, tr)
            if cap_right:
                straight = height / 2.0 - lead
                dy = abs(y - (y0 + y1) / 2.0)
                if dy > straight:
                    offset = dy - straight
                    right = min(right, seg_right - lead
                                + math.sqrt(max(0.0, lead * lead - offset * offset)))
            if right - left < 0.25:
                continue
            row_color = blend(top, color, (y - y0) / height)
            half = step / 2.0
            if sheen_phase is not None and sheen_strength:
                band_half = max(6.0, min(24.0, (seg_right - seg_left) * 0.24))
                centre = seg_left + (seg_right - seg_left) * sheen_phase
                steps = 6
                cursor = left
                for index in range(steps):
                    offset = (index + 0.5) / steps * 2.0 - 1.0
                    weight = math.exp(-2.6 * offset * offset) * sheen_strength
                    c_left = max(left, centre + offset * band_half - band_half / steps)
                    c_right = min(right, centre + offset * band_half + band_half / steps)
                    if cursor < c_left:
                        _rect(pen, cursor, y - half, c_left, y + half, row_color)
                    if c_right > c_left and weight > 0.02:
                        _rect(pen, c_left, y - half, c_right, y + half,
                              blend(row_color, T.BAR_SHEEN, weight))
                    cursor = max(cursor, c_right)
                if cursor < right:
                    _rect(pen, cursor, y - half, right, y + half, row_color)
            else:
                _rect(pen, left, y - half, right, y + half, row_color)

    def _draw_chips(self, spans, bar_y0, bar_y1, width):
        chip_font = tkfont.Font(family=FONT, size=max(7, int(8 * self._scale)),
                                weight='bold')
        mid_y = (bar_y0 + bar_y1) / 2
        for key, seg_x, span in spans:
            if span <= 56 * self._scale:
                continue
            text = f'{OUTCOME_TEXT[key]} {self._counts.get(key, 0)}'
            text_width = chip_font.measure(text)
            center = seg_x + span / 2
            # Only label a segment when the chip fits fully inside the bar;
            # otherwise the right-edge chip was clipped in half.
            if (center - text_width / 2 - 5 > 2
                    and center + text_width / 2 + 5 < width - 2):
                pad = 5 * self._scale
                chip_h = min(bar_y1 - bar_y0 - 4, 16 * self._scale)
                self.create_rectangle(center - text_width / 2 - pad, mid_y - chip_h / 2,
                                      center + text_width / 2 + pad, mid_y + chip_h / 2,
                                      fill=T.SURFACE, outline='', tags='legend')
                self.create_text(center, mid_y, text=text, fill=T.INK, font=chip_font,
                                 tags='legend')

    def _draw_legend(self, width, height, bar_y1):
        font = tkfont.Font(family=FONT, size=max(7, int(9 * self._scale)))
        legend_x, legend_y = 2, bar_y1 + int(8 * self._scale)
        swatch_w, swatch_h = int(13 * self._scale), int(8 * self._scale)
        for key in OUTCOME_KEYS:
            value = self._counts.get(key, 0)
            text = f'{OUTCOME_TEXT[key]} {value}'
            text_width = font.measure(text) + int(30 * self._scale)
            if legend_x + text_width > width and legend_x > 2:
                legend_x, legend_y = 2, legend_y + int(18 * self._scale)
            if legend_y + int(12 * self._scale) > height:
                break
            swatch_x = legend_x
            cy = legend_y + int(5 * self._scale)
            points = _capsule_points(swatch_x, cy - swatch_h / 2,
                                     swatch_x + swatch_w, cy + swatch_h / 2)
            self.create_polygon(points, smooth=True, splinesteps=12,
                                fill=OUTCOME_FILL[key], outline='', tags='legend')
            self.create_text(swatch_x + swatch_w + int(5 * self._scale), cy,
                             text=text, anchor='w', fill=T.INK, font=font,
                             tags='legend')
            legend_x += text_width


def _capsule_points(x0, y0, x1, y1):
    """Polygon points for a small capsule (legend swatches)."""
    radius = max(0.0, min((y1 - y0) / 2.0, (x1 - x0) / 2.0))
    if radius <= 0.01:
        return [x0, y0, x1, y0, x1, y1, x0, y1]
    points = []
    steps = 6
    for cx, cy, start, end in ((x1 - radius, y0 + radius, -90.0, 0.0),
                               (x1 - radius, y1 - radius, 0.0, 90.0),
                               (x0 + radius, y1 - radius, 90.0, 180.0),
                               (x0 + radius, y0 + radius, 180.0, 270.0)):
        for index in range(steps + 1):
            angle = math.radians(start + (end - start) * index / steps)
            points.extend((cx + radius * math.cos(angle),
                           cy + radius * math.sin(angle)))
    return points


class BarChart(AnimatedBarMixin, tk.Canvas):
    """Horizontal capsule bars; every row keeps its own denominator.

    Ratios arrive fully decided by the caller (passed/scoring over scored,
    unscored/system/pending over all runs) and are drawn as-is — the fill
    eases toward the true ratio and the value text states it exactly.
    """

    ROW_PITCH = 30

    def __init__(self, parent, height=120, **kwargs):
        kwargs.setdefault('background', T.SURFACE)
        kwargs.setdefault('highlightthickness', 0)
        super().__init__(parent, height=height, **kwargs)
        self._rows = []
        self._empty = '暂无结果'
        self._anim = BarAnimator()
        self._entered = False
        self._hover_row = None
        self._reduced = system_reduced_motion()
        self._scale = dpi_scale(self)
        self._vec = VectorSurface(self, self.cget('bg'), ss=BAR_SS)
        self._bar_loop_init()
        self.bind('<Configure>', lambda _: self.redraw())
        self.bind('<Motion>', self._on_motion)
        self.bind('<Leave>', lambda _: self._set_hover(None))
        self.bind('<Destroy>', lambda _: (self._bar_stop(), self._vec.destroy()))

    def set_rows(self, rows, empty_text=None):
        self._rows = list(rows or [])
        if empty_text:
            self._empty = empty_text
        needed = max(64, 12 + self.ROW_PITCH * max(1, len(self._rows)))
        if int(self.cget('height')) != needed:
            self.configure(height=needed)
        ratios = [self._row_ratio(row) for row in self._rows]
        if self._rows and not self._entered:
            self._entered = True
            for index, ratio in enumerate(ratios):
                if self._reduced or not self.winfo_ismapped():
                    self._anim.set_value(index, ratio)
                else:
                    self._anim.set_value(index, 0.0)
                    self._anim.retarget(index, ratio, BAR_ENTRANCE_MS)
        else:
            for index, ratio in enumerate(ratios):
                self._anim.retarget(index, ratio, BAR_UPDATE_MS)
        self.redraw()
        self._bar_kick()

    @staticmethod
    def _row_ratio(row):
        value = max(0, int(row.get('value', 0) or 0))
        total = max(0, int(row.get('total', 0) or 0))
        ratio = row.get('ratio')
        if ratio is None:
            ratio = (value / total) if total else 0
        return max(0.0, min(1.0, float(ratio)))

    def _bar_frame(self):
        moving = self._anim.step()
        self.redraw()
        return moving

    def _set_hover(self, index):
        if index != self._hover_row:
            self._hover_row = index
            self.redraw()

    def _on_motion(self, event):
        if not self._rows:
            return self._set_hover(None)
        top = 6
        index = int((event.y - top) // self.ROW_PITCH)
        if 0 <= index < len(self._rows):
            row = self._row_geometry(index)
            if row and row[0] <= event.x <= row[1] + 160:
                return self._set_hover(index)
        self._set_hover(None)

    def _row_geometry(self, index):
        width = max(self.winfo_width(), 320)
        label_width = min(210, max(120, int(width * 0.26)))
        value_width = 150
        x0 = label_width + 8
        x1 = max(label_width + 60, width - value_width)
        return x0, x1

    @property
    def text_summary(self):
        if not self._rows:
            return self._empty
        return '，'.join(f'{row.get("label")} {row.get("value", 0)}/{row.get("total", 0)}'
                        for row in self._rows)

    def redraw(self):
        if not self.winfo_exists():
            return
        self.delete('labels')
        width = max(self.winfo_width(), 320)
        height = max(self.winfo_height(), 24)
        self._vec.sync(width, height, self.cget('bg'))
        if not self._rows:
            self._vec.set_base((width, height, 'empty', self._vec.ss),
                               lambda pen: None)
            self._vec.present()
            self.create_text(width / 2, 34, text=self._empty, fill=T.MUTED,
                             font=(FONT, 9), tags='labels')
            return
        bar_h = max(8, min(int(BAR_HEIGHT_ROW * self._scale), 16))
        spans = []
        for index, row in enumerate(self._rows):
            x0, x1 = self._row_geometry(index)
            y = 6 + index * self.ROW_PITCH
            ratio = max(0.0, self._anim.value(index, self._row_ratio(row)))
            fill = row.get('fill', CHART_PASS)
            if self._hover_row == index:
                fill = blend(fill, '#FFFFFF', 0.07)
            spans.append((x0, y, x1, y + bar_h, ratio, fill,
                          self._hover_row == index))
        # Tracks are the cached static layer; fills are the dynamic layer.
        self._vec.set_base((width, height,
                            tuple((x0, y0, hovered)
                                  for x0, y0, _, _, _, _, hovered in spans),
                            self._vec.ss),
                           lambda pen: self._paint_tracks(pen, spans))
        self._vec.present(lambda pen: self._paint_fills(pen, spans))
        for index, row in enumerate(self._rows):
            x0, x1 = spans[index][0], spans[index][2]
            y = 6 + index * self.ROW_PITCH
            self.create_text(2, y + 3, text=str(row.get('label', '')), anchor='w',
                             fill=T.INK, font=(FONT, 9, 'bold'), tags='labels')
            note = row.get('note')
            if note:
                self.create_text(2, y + 18, text=str(note), anchor='w', fill=T.MUTED,
                                 font=(FONT, 8), tags='labels')
            value = max(0, int(row.get('value', 0) or 0))
            total = max(0, int(row.get('total', 0) or 0))
            value_text = row.get('value_text')
            if value_text is None:
                value_text = f'{value}/{total}' if total else '—'
                if total:
                    value_text += f'（{self._row_ratio(row):.0%}）'
            self.create_text(x1 + 8, y + 7, text=str(value_text), anchor='w',
                             fill=T.INK, font=(FONT, 9), tags='labels')

    @staticmethod
    def _paint_tracks(pen, spans):
        for x0, y0, x1, y1, _, _, hovered in spans:
            paint_track(pen, x0, y0, x1, y1, hover=hovered)

    @staticmethod
    def _paint_fills(pen, spans):
        for x0, y0, x1, y1, ratio, fill, _ in spans:
            if ratio > 0:
                paint_fill(pen, x0, y0, x1, y1, ratio, fill)
