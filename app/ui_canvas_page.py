"""One scroll Canvas for a page, with tag-based scene switching.

The old ``ScrollHost`` embedded a Frame inside a Canvas and packed every
section into that Frame, so a mode switch had to ``pack_forget`` a large tree
of native windows.  ``CanvasPage`` keeps one Canvas and places each scene as a
window item; switching is an item ``state`` change, never an unmap/remap of the
scene tree.  This is the P2b step before the remaining boards are merged into
the same Canvas item scene.
"""
from __future__ import annotations

import tkinter as tk

import ui_theme as T
from ui_theme import (SPACE_LG, snap_scale)
from ui_widgets import SoftScrollbar, WheelRouter


class CanvasPage(tk.Frame):
    """A page-sized Canvas with a scrollbar and tagged scene windows."""

    def __init__(self, parent, *, background=None):
        background = T.BG if background is None else background
        super().__init__(parent, bg=background)
        self.canvas = tk.Canvas(self, bg=background, highlightthickness=0,
                                borderwidth=0, yscrollincrement=26)
        self.scrollbar = SoftScrollbar(self, orient='vertical',
                                       command=self.canvas.yview,
                                       track=background)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.scrollbar.pack(side='right', fill='y')
        self._windows = {}
        self._widgets = {}
        self._heights = {}
        self._visible = set()
        self._scroll_memory = {}
        self._width = 0
        self._content_x = 0
        self._content_width = 0
        self._top_pad = 0
        self._bottom_pad = 0
        self._after = None
        self._sync_after = None
        self._syncing = False
        self._refresh_metrics()
        self.canvas.bind('<Configure>', self._on_canvas_configure)
        self.bind('<Destroy>', lambda _: self._cancel())
        self._router = WheelRouter.for_widget(self)
        self._router.add(self)
        self.bind('<Destroy>', lambda _: self._router.discard(self), add='+')

    # The page owns the horizontal rhythm: a responsive gutter keeps cards
    # away from the window edge without each section inventing its own inset.
    # Widths are physical pixels, while the breathing room is authored in
    # logical pixels so the layout stays proportional on high-DPI displays.
    def _scale_factor(self):
        try:
            return snap_scale(float(self.winfo_fpixels('1i')) / 96.0)
        except (tk.TclError, AttributeError):
            return 1.0

    def _refresh_metrics(self, width=None):
        width = self._width if width is None else width
        scale = self._scale = self._scale_factor()
        logical = width / scale if width > 1 else 0.0
        gutter = max(16.0, min(28.0, logical * 0.022)) if logical else 20.0
        self._content_x = int(round(gutter * scale))
        self._top_pad = round(SPACE_LG * scale)
        self._bottom_pad = int(round(16 * scale))
        self._content_width = (max(1, width - 2 * self._content_x)
                               if width > 1 else 0)

    @property
    def content_width(self):
        """Width available to the page content, excluding side gutters."""
        return self._content_width

    def _place(self, item, y):
        self.canvas.coords(item, self._content_x, self._top_pad + round(y * self._scale))
        if self._content_width > 1:
            self.canvas.itemconfigure(item, width=self._content_width)

    def add(self, tag, widget, y=0):
        self._widgets[tag] = widget
        self._heights[tag] = 0
        item = self.canvas.create_window(
            self._content_x, self._top_pad + round(y * self._scale), window=widget, anchor='nw',
            tags=(tag, 'page-window'))
        self._windows[tag] = (item, y)
        widget.bind('<Configure>',
                    lambda event, name=tag: self._on_widget_configure(name, event),
                    add='+')
        self._place(item, y)
        self._queue_sync()
        self._schedule()
        return item

    def show(self, tag):
        switched = tag not in self._visible
        if switched:
            prev_tags = [k for k in self._visible if k != 'source']
            try:
                pos = float(self.canvas.yview()[0])
            except (tk.TclError, IndexError, TypeError):
                pos = 0.0
            for prev_tag in prev_tags:
                self._scroll_memory[prev_tag] = pos
        self._visible = {tag, 'source'}
        for key, (item, y) in self._windows.items():
            visible = key in self._visible
            self.canvas.itemconfigure(
                item, state='normal' if visible else 'hidden')
            if not visible:
                continue
            self._place(item, y)
            widget = self._widgets.get(key)
            on_show = getattr(widget, 'on_show', None)
            if callable(on_show):
                on_show()
        if switched:
            target_scroll = float(self._scroll_memory.get(tag, 0.0) or 0.0)
            try:
                self.canvas.yview_moveto(target_scroll)
            except tk.TclError:
                pass
        self._queue_sync()
        self._schedule()

    def _is_visible(self, tag):
        return tag in self._visible

    def refresh_bindings(self):
        self._queue_sync()
        self._schedule()

    def _queue_sync(self):
        if self._sync_after is not None:
            try:
                self.after_cancel(self._sync_after)
            except tk.TclError:
                pass
        self._sync_after = self.after_idle(self._sync_heights)

    def _cancel(self):
        for attribute in ('_after', '_sync_after'):
            value = getattr(self, attribute, None)
            if value is not None:
                try:
                    self.after_cancel(value)
                except tk.TclError:
                    pass
                setattr(self, attribute, None)

    def _schedule(self):
        if self._after is None and self.canvas.winfo_exists():
            self._after = self.after_idle(self._update_region)

    def _on_widget_configure(self, tag, event):
        if not self._is_visible(tag):
            # Resizing a hidden scene costs a full re-layout and can leave its
            # native window out of sync; it is resized once when shown.
            return
        if int(event.height) != self._heights.get(tag):
            self._heights[tag] = int(event.height)
            self._schedule()
        # A Canvas window item defaults to the canvas viewport height; force
        # it to the widget's requested height so a long scene can scroll.
        self._queue_sync()

    def _sync_heights(self):
        self._sync_after = None
        if self._syncing or not self.canvas.winfo_exists():
            return
        self._syncing = True
        try:
            for tag, (item, _y) in self._windows.items():
                if not self._is_visible(tag):
                    continue
                widget = self._widgets.get(tag)
                if widget is None:
                    continue
                height = max(1, int(widget.winfo_reqheight()))
                self.canvas.itemconfigure(item, height=height)
        finally:
            self._syncing = False
        self._schedule()

    def _on_canvas_configure(self, event):
        if event.width == self._width and self._scale_factor() == self._scale:
            return
        self._width = event.width
        self._refresh_metrics(event.width)
        for tag, (item, y) in self._windows.items():
            if self._is_visible(tag):
                self._place(item, y)
        self._queue_sync()
        self._schedule()

    def _update_region(self):
        self._after = None
        if not self.canvas.winfo_exists():
            return
        width = self._width or max(1, self.canvas.winfo_width())
        height = self._bottom_pad + 1
        for tag, (item, y) in self._windows.items():
            if self.canvas.itemcget(item, 'state') == 'hidden':
                continue
            widget = self._widgets.get(tag)
            measured = 0
            if widget is not None:
                measured = int(widget.winfo_reqheight())
            measured = max(measured, self._heights.get(tag) or 0)
            height = max(height, self._top_pad + round(y * self._scale) +
                         max(1, measured) + self._bottom_pad)
        self.canvas.configure(scrollregion=(0, 0, max(1, width),
                                            max(1, height)))
        try:
            first, _last = self.canvas.yview()
            if first > 0:
                # Shrinking a scene can leave the viewport past the new end;
                # re-applying the offset clamps it without a visual jump.
                self.canvas.yview_moveto(first)
        except tk.TclError:
            pass
