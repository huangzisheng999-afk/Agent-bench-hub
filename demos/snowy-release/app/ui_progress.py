"""Smooth progress and expandable metric rows for the native Tk UI.

The run bar shares the capsule grammar of ``ui_bars``: a full-radius track,
an eased fill whose caption percentage always matches the shown fill, a quiet
drifting light while a batch genuinely is in flight, and a one-shot tip pulse
at 100%.  The frame loop runs only while something moves, pauses when the bar
is hidden, and cancels on destroy.  Values are always labelled with text so
meaning never depends on colour alone.
"""
from __future__ import annotations

import math
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from ui_bars import (AnimatedBarMixin, BarAnimator, paint_track, paint_fill,
                     system_reduced_motion, capsule_rows, _row_span, _rect,
                     ROW_STEP_ROWS, BAR_SS)
import ui_theme as T
from ui_theme import (FONT, BAR_ENTRANCE_MS, BAR_UPDATE_MS,
                      BAR_PULSE_MS, BAR_SHEEN_PERIOD_MS)
from ui_vector import VectorSurface, blend


def _rounded_rect(canvas, x0, y0, x1, y1, radius, **kwargs):
    radius = max(0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    if radius <= 0:
        return canvas.create_rectangle(x0, y0, x1, y1, **kwargs)
    points = (x0 + radius, y0, x1 - radius, y0, x1, y0, x1, y0 + radius,
              x1, y1 - radius, x1, y1, x1 - radius, y1, x0 + radius, y1,
              x0, y1, x0, y1 - radius, x0, y0 + radius, x0, y0)
    return canvas.create_polygon(points, smooth=True, splinesteps=12, **kwargs)


class SmoothProgress(AnimatedBarMixin, tk.Canvas):
    """Determinate ease or indeterminate drift; never fabricates a percentage."""

    def __init__(self, parent, height=14, **kwargs):
        kwargs.setdefault('background', T.SURFACE)
        kwargs.setdefault('highlightthickness', 0)
        super().__init__(parent, height=height, **kwargs)
        self._target = 0.0
        self._mode = 'idle'
        self._phase = 0.0
        self._visible = True
        self._caption = ''
        self._anim = BarAnimator()
        self._anim.set_value('v', 0.0)
        self._entered = False
        self._pulse_start = None
        self._reduced = system_reduced_motion()
        self._vec = VectorSurface(self, self.cget('bg'), ss=BAR_SS)
        self._bar_loop_init()
        self.bind('<Configure>', lambda _: self.redraw())
        self.bind('<Destroy>', lambda _: (self._bar_stop(), self._vec.destroy()))

    def set_progress(self, fraction, caption=''):
        try:
            fraction = float(fraction)
        except (TypeError, ValueError):
            fraction = 0.0
        new_target = max(0.0, min(1.0, fraction))
        self._caption = caption or ''
        self._mode = 'done' if new_target >= 1.0 else 'determinate'
        if new_target < 1.0:
            self._pulse_start = None
        if new_target == self._target and self._entered:
            self.redraw()
            return
        self._target = new_target
        if not self._entered:
            self._entered = True
            if self._reduced:
                self._anim.set_value('v', new_target)
            else:
                self._anim.retarget('v', new_target, BAR_ENTRANCE_MS)
        else:
            if self._reduced:
                self._anim.set_value('v', new_target)
            else:
                self._anim.retarget('v', new_target, BAR_UPDATE_MS)
        self.redraw()
        self._bar_kick()

    def set_indeterminate(self, caption=''):
        self._caption = caption or ''
        self._mode = 'indeterminate'
        self._pulse_start = None
        self.redraw()
        self._bar_kick()

    def set_idle(self, caption=''):
        self._caption = caption or ''
        self._mode = 'idle'
        self._target = 0.0
        self._pulse_start = None
        self._anim.set_value('v', 0.0)
        self.redraw()

    def set_visible(self, visible):
        self._visible = bool(visible)
        if not self._visible:
            self._bar_stop()
        else:
            self._bar_kick()

    def _bar_map(self, mapped):
        super()._bar_map(mapped)
        if not mapped:
            return
        if self._mode == 'indeterminate' or self._anim.moving():
            self._bar_kick()

    def _bar_kick(self):
        if self._visible:
            super()._bar_kick()

    def _bar_frame(self):
        moving = self._anim.step()
        shown = self._anim.value('v')
        active = False
        if self._mode == 'indeterminate' and not self._reduced:
            self._phase = (self._phase
                           + self.BAR_FRAME_MS / BAR_SHEEN_PERIOD_MS) % 1.0
            active = True
        if self._mode == 'done' and shown >= 1.0 and not self._reduced:
            if self._pulse_start is None:
                self._pulse_start = time.monotonic()
            if time.monotonic() - self._pulse_start < BAR_PULSE_MS / 1000.0:
                active = True
            else:
                self._pulse_start = -1.0  # fired; stay static
        self.redraw()
        return moving or active

    def _pulse_strength(self):
        if not isinstance(self._pulse_start, float) or self._pulse_start <= 0:
            return 0.0
        t = (time.monotonic() - self._pulse_start) / (BAR_PULSE_MS / 1000.0)
        if t >= 1.0:
            return 0.0
        return math.sin(math.pi * t)

    def redraw(self):
        if not self.winfo_exists():
            return
        width = max(self.winfo_width(), 120)
        height = max(self.winfo_height(), 10)
        shown = self._anim.value('v')
        caption = self._caption
        if self._mode in ('determinate', 'done'):
            caption = f'{shown:.0%}' + (f' · {caption}' if caption else '')
        elif self._mode == 'indeterminate':
            caption = caption or '进行中'
        font = (FONT, 8, 'bold' if self._mode != 'idle' else 'normal')
        text_width = tkfont.Font(family=FONT, size=8).measure(caption) + 14 if caption else 0
        bar_x1 = max(40, width - text_width)
        y0, y1 = 1, height - 1
        phase = round(self._phase, 3) if (self._mode == 'indeterminate'
                                          and not self._reduced) else None
        pulse = self._pulse_strength()
        self._vec.sync(width, height, self.cget('bg'))
        # Track cached; fill / drift are the per-frame dynamic layer.
        self._vec.set_base((width, height, bar_x1, y0, y1, self._vec.ss),
                           lambda pen: paint_track(pen, 0, y0, bar_x1, y1))
        self._vec.present(lambda pen: self._paint_bar(pen, bar_x1, y0, y1,
                                                      shown, phase, pulse))
        self.delete('caption')
        if caption:
            self.create_text(width - 2, height / 2, text=caption, anchor='e',
                             fill=T.MUTED, font=font, tags='caption')

    def _paint_bar(self, pen, bar_x1, y0, y1, shown, phase, pulse):
        if self._mode in ('determinate', 'done') and shown > 0:
            paint_fill(pen, 0, y0, bar_x1, y1, shown, T.PRIMARY_ACTIVE,
                       pulse=pulse)
        elif self._mode == 'indeterminate' and phase is not None:
            # A quiet light drifts through the empty track while the batch is
            # genuinely queued/running; it never pretends to be progress.
            height = y1 - y0
            span = max(26.0, bar_x1 * 0.22)
            centre = (bar_x1 + span) * phase - span / 2.0
            step = ROW_STEP_ROWS / max(1, pen.ss)
            radius = min(height / 2.0, bar_x1 / 2.0)
            for y in capsule_rows(0, y0, bar_x1, y1, step):
                left, right = _row_span(0, bar_x1, y0, y1, radius, y)
                seg_left = max(left, centre - span / 2.0)
                seg_right = min(right, centre + span / 2.0)
                if seg_right - seg_left < 0.3:
                    continue
                offset = abs(y - (y0 + y1) / 2.0) / max(1e-6, height / 2.0)
                color = blend(T.CHART_GRID, T.BAR_SHEEN, 0.85 * (1.0 - offset * 0.5))
                _rect(pen, seg_left, y - step / 2.0, seg_right, y + step / 2.0,
                      color)


def _status_colors(status):
    return {
        'computed': (T.SUCCESS_TEXT, T.CHIP_SUCCESS_BG),
        'partial': (T.STATUS_WARN, T.CHIP_WARNING_BG),
        'missing': (T.MUTED, T.TABLE_HEAD),
        'not_collected': (T.MUTED, T.TABLE_HEAD),
        'not_set': (T.MUTED, T.TABLE_HEAD),
        'insufficient': (T.STATUS_WARN, T.CHIP_WARNING_BG),
        'not_applicable': (T.MUTED, T.TABLE_HEAD),
    }.get(status, (T.MUTED, T.SUBTLE_BG))


class MetricsAccordion(ttk.Frame):
    """Ten compact rows with explicit status and an expandable evidence line."""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self._rows = []
        self._empty = tk.Label(self, text='选择一个成绩组查看十类指标。', bg=T.SURFACE, fg=T.MUTED,
                               font=(FONT, 9), anchor='w')
        self._empty.pack(fill='x', pady=8)
        self._body = tk.Frame(self, bg=T.SURFACE)
        self._body.pack(fill='both', expand=True)

    def set_entries(self, entries):
        for child in self._body.winfo_children():
            child.destroy()
        self._rows = []
        if not entries:
            self._empty.pack(fill='x', pady=8)
            return
        self._empty.pack_forget()
        for entry in entries:
            self._add_row(entry)

    def _add_row(self, entry):
        color, background = _status_colors(entry.get('status'))
        card = tk.Frame(self._body, bg=T.SURFACE, highlightthickness=1, highlightbackground=T.CARD_BORDER)
        card.pack(fill='x', pady=(0, 6))
        header = tk.Frame(card, bg=T.SURFACE, cursor='hand2', takefocus=1,
                          highlightthickness=2, highlightbackground=T.SURFACE,
                          highlightcolor=T.SOURCE_FOCUS)
        header.pack(fill='x', padx=10, pady=(7, 5))
        chevron = tk.Label(header, text='▸', bg=T.SURFACE, fg=T.MUTED,
                           font=(FONT, 9, 'bold'), width=2)
        chevron.pack(side='left')
        tk.Label(header, text=entry.get('name', ''), bg=T.SURFACE, fg=T.INK,
                 font=(FONT, 10, 'bold')).pack(side='left')
        tk.Label(header, text=entry.get('status_text', ''), bg=background, fg=color,
                 font=(FONT, 8, 'bold'), padx=7, pady=1).pack(side='right')
        value_label = tk.Label(header, text=entry.get('display', '—'), bg=T.SURFACE, fg=T.INK,
                              font=(FONT, 9), anchor='e', justify='right', wraplength=600)
        value_label.pack(side='right', padx=(8, 10))
        header.bind('<Configure>', lambda event: value_label.configure(wraplength=max(120, event.width - 230)))
        detail = tk.Label(card, text=entry.get('detail', ''), bg=T.SUBTLE_BG, fg=T.MUTED,
                          font=(FONT, 9), justify='left', anchor='w', wraplength=860,
                          padx=12, pady=8)
        expanded = {'value': False}

        def toggle(_=None):
            expanded['value'] = not expanded['value']
            chevron.configure(text='▾' if expanded['value'] else '▸')
            if expanded['value']:
                detail.pack(fill='x')
            else:
                detail.pack_forget()

        def focus_in(_=None):
            header.configure(highlightbackground=T.SOURCE_FOCUS)

        def focus_out(_=None):
            header.configure(highlightbackground=T.SURFACE)

        header.bind('<Button-1>', toggle)
        header.bind('<Return>', toggle)
        header.bind('<space>', toggle)
        header.bind('<FocusIn>', focus_in)
        header.bind('<FocusOut>', focus_out)
        for child in header.winfo_children():
            child.bind('<Button-1>', toggle)
        self._rows.append((card, detail, toggle))

    def expand_all(self):
        for card, detail, toggle in self._rows:
            if not detail.winfo_manager():
                toggle()

    def collapse_all(self):
        for card, detail, toggle in self._rows:
            if detail.winfo_manager():
                toggle()

    def set_wraplength(self, width):
        for card, detail, _ in self._rows:
            detail.configure(wraplength=max(320, width - 60))
