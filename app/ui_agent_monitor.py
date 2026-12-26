"""Unified Agent Monitor page: agent overview + task list + task drawer.

The page replaces the separate live-run, desktop-agent and task-summary
pages.  One agent selector scopes every number, the task table is the entry
point and a right-hand drawer shows one task without leaving the page.  All
values come from ``agent_overview`` (persisted runs, monitor summaries,
journals and read-only desktop snapshots).
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox

import agent_overview as AO
import live_monitor as LM
import presentation as P
import runtime_monitor as RM
from agent_overview import STATUS_GROUPS
from bench_core import AGENTS
from ui_live_scene import LiveScene
from ui_monitor_shared import (PALETTE, ToolCallDialog, fmt_money as _fmt_money)
from ui_precision import (dot_photo, downsample_series, outline_photo,
                          sparkline_photo, surface_photo)
from rounded_controls import RoundButton
import ui_theme as T
from ui_theme import (FONT, FONT_NUM, FONT_TIMER, RADIUS_CARD,
                      TYPE_AUX, TYPE_BADGE, TYPE_BODY, TYPE_CARD, TYPE_CONTROL,
                      make_font, text_font_family, ui_font)
from ui_vector import blend
from ui_widgets import RoundedCard, ScrollHost, SoftScrollbar
from ui_agent_controls import CapsuleRail, line_icon
from ui_bars import CapsuleTooltip, ease_drawer, system_reduced_motion as _reduced_motion

from collections.abc import Mapping


class _DynamicStatusMap(Mapping):
    """Resolve status colours from live theme tokens on every read."""

    def __init__(self, resolvers):
        self._resolvers = resolvers

    def __getitem__(self, key):
        return self._resolvers[key]()

    def __iter__(self):
        return iter(self._resolvers)

    def __len__(self):
        return len(self._resolvers)


LOG = logging.getLogger(__name__)
STATUS_FILL = _DynamicStatusMap({
    'queued': lambda: T.INFO,
    'running': lambda: T.MONITOR['success'],
    'completed': lambda: T.MONITOR['accent_text'],
    'failed': lambda: T.MONITOR['error'],
    'interrupted': lambda: T.MONITOR['warning'],
    'other': lambda: T.MONITOR['faint'],
})
STATUS_ROW_BG = _DynamicStatusMap({
    'queued': lambda: T.MONITOR['violet_wash'],
    'running': lambda: T.MONITOR['success_wash'],
    'failed': lambda: T.MONITOR['error_wash'],
    'interrupted': lambda: T.MONITOR['warning_wash'],
})

def fmt_latency(value):
    return RM.latency_text(value)


def fmt_pct(value, places=1):
    return f'{value:.{places}f}%' if RM.is_number(value) else '—'


def fmt_tps(value, places=1):
    return f'{value:,.{places}f}' if RM.is_number(value) else '—'


def fmt_count(value):
    return f'{int(value):,}' if RM.is_number(value) else '—'


def fmt_seconds(value):
    return RM.duration_text(value)


def fmt_money(value):
    return _fmt_money(value)


def _smooth_points(points, samples=10):
    """Catmull-Rom interpolation; rounded curves without overshoot spikes."""
    if len(points) < 3:
        return list(points)
    out = [points[0]]
    for index in range(len(points) - 1):
        p0 = points[index - 1] if index else points[index]
        p1, p2 = points[index], points[index + 1]
        p3 = points[index + 2] if index + 2 < len(points) else points[index + 1]
        for step in range(1, samples + 1):
            t = step / samples
            t2, t3 = t * t, t * t * t
            x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t +
                       (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 +
                       (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
            y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t +
                       (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 +
                       (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            out.append((x, y))
    return out


def _overview_signature(view):
    if not view:
        return None
    return (view.get('scope_label'), view.get('window'), view.get('task_count'),
            view.get('live'), view.get('live_run_id'),
            *(view.get(key) for key in
              ('first_response', 'time', 'speed', 'cost', 'tools', 'health')))


def _trend_points(x, y, width, height, values):
    if len(values) == 1:
        return [(x + width - 4, y + height / 2)]
    start, end = values[0][0], values[-1][0]
    lo = min(value for _t, value in values)
    hi = max(value for _t, value in values)
    return [(x + 3 + (stamp - start) / (end - start) * (width - 6)
             if end > start else x + width / 2,
             y + height / 2 if hi == lo else
             y + 3 + (hi - value) / (hi - lo) * (height - 6))
            for stamp, value in values]


class ConnectionChip(tk.Canvas):
    """One scope-specific status, with a fixed footprint and no idle animation."""

    def __init__(self, parent, scale):
        self.text = '正在采样'
        self.tone = PALETTE['muted']
        self._wash = PALETTE['chip']
        self._motion = None
        self._scale = scale
        self._reduced = _reduced_motion()
        self._font = make_font(root=parent, family=FONT, size=TYPE_CONTROL, weight='bold')
        super().__init__(parent, width=round(138 * scale), height=round(34 * scale),
                         bg=T.BG, highlightthickness=0, borderwidth=0)
        self._surface = self.create_image(0, 0, anchor='nw')
        self._dot = self.create_image(0, 0, anchor='center')
        self._dot_photo = None
        self._label = self.create_text(0, 0, anchor='w', font=self._font)
        self.bind('<Configure>', lambda _: self._paint())
        self.bind('<Destroy>', lambda _: self._stop(), add='+')

    def set_state(self, text, tone, live=False):
        wash = (PALETTE['success_wash'] if live else
                PALETTE['error_wash'] if tone == PALETTE['error'] else
                PALETTE['warning_wash'] if tone == PALETTE['warning'] else
                PALETTE['chip'])
        if (text, tone, wash) == (self.text, self.tone, self._wash):
            return
        source = getattr(self, '_shown_wash', self._wash)
        self.text, self.tone, self._wash = text, tone, wash
        self._stop()
        if self._reduced or not self.winfo_ismapped() or source == wash:
            self._paint()
        else:
            self._fade(time.monotonic(), source)

    def _fade(self, start, source):
        t = min(1, (time.monotonic() - start) / .2)
        self._paint(blend(source, self._wash, 1 - (1 - t) ** 2))
        self._motion = self.after(25, self._fade, start, source) if t < 1 else None

    def _stop(self):
        if self._motion is not None:
            self.after_cancel(self._motion)
            self._motion = None

    def _paint(self, wash=None):
        w, h = int(self.cget('width')), int(self.cget('height'))
        self._shown_wash = wash or self._wash
        self._photo = surface_photo(w, h, h / 2, self._shown_wash, T.BORDER_STRONG, T.BG)
        self.itemconfigure(self._surface, image=self._photo)
        s = self._scale
        self._dot_photo = dot_photo(max(6.0, 7.5 * s), self.tone)
        self.coords(self._dot, 16 * s, h / 2)
        self.itemconfigure(self._dot, image=self._dot_photo)
        self.coords(self._label, 27 * s, h / 2)
        self.itemconfigure(self._label, text=self.text, fill=self.tone)


# ---------------------------------------------------------------- overview
SAMPLE_NOTE = {'loading': '正在采样…', 'failed': '采样失败', 'ready': '暂无采样'}


class OverviewScene(LiveScene):
    """Four fixed-height cards using the original aggregate view model."""

    CARD_HEIGHT = 252
    GAP = 15
    PAD = 16
    TITLES = (('时间效率', 'time'), ('Token 与成本速度', 'speed'),
              ('工具调用', 'tools'), ('运行健康', 'health'))

    def __init__(self, parent, app, on_filter_status=None):
        super().__init__(parent, app)
        self.view = {'_sample_state': 'loading'}
        self.on_filter_status = on_filter_status
        self._card_boxes = []
        self._edge_items = []
        self._hover_card = None
        self._edge_mix = [0.0] * 4
        self._edge_fades = {}
        self.animate = lambda: None
        self._chart_hits = []
        self._tooltip = []
        self._speed_text = {}
        self._speed_colors = {}
        self._speed_fades = {}
        self._speed_items = {}
        self._scope_key = None
        self._rendered_state = None
        self.bind('<Leave>', self._leave, add='+')
        self.bind('<Map>', self._on_map, add='+')

    def _on_map(self, _event=None):
        state = (self._signature, round(self._width, 2), round(self._scale, 3))
        if state != self._rendered_state:
            self.on_show()

    def set_view(self, view):
        scope = (view.get('_scope_key'), view.get('window'))
        if scope != self._scope_key:
            self._scope_key = scope
            self._speed_text.clear()
            self._speed_colors.clear()
            self._speed_fades.clear()
        self.view = view
        signature = (_overview_signature(view), view.get('_sample_state'),
                     view.get('_tool_total_known'))
        if signature != self._signature:
            self._signature = signature
            self.on_show()

    def on_show(self, force=False):
        if self._width > 1 and self.winfo_ismapped():
            state = (self._signature, round(self._width, 2), round(self._scale, 3))
            if not force and state == self._rendered_state and self.find_withtag('content'):
                return
            # A refresh can arrive between a resize and its coalesced repaint.
            # Do not schedule a second redraw of the same canvas geometry.
            self._cancel()
            self._render()

    def _leave(self, _event):
        self._clear_tooltip()
        self._set_hover(None)

    def _set_hover(self, index):
        if index == self._hover_card:
            return
        old, self._hover_card = self._hover_card, index
        # Instant discrete hover outline: caches one crisp 4x outline per card size, zero frame churn.
        for i, target in ((old, 0.0), (index, 1.0)):
            if i is None:
                continue
            self._edge_mix[i] = target
            self._edge_fades.pop(i, None)
            self._paint_edge(i)

    def _paint_edge(self, index):
        if index < len(self._edge_items):
            amount = self._edge_mix[index]
            item = self._edge_items[index]
            if amount <= 0.01:
                self.itemconfigure(item, state='hidden')
                return
            _cx, _cy, w, h = self._card_boxes[index]
            color = PALETTE['accent_soft']
            key = ('edge', round(w * self._scale), round(h * self._scale), color)
            photo = self._photos.get(key)
            if photo is None:
                photo = outline_photo(w * self._scale, h * self._scale,
                                      RADIUS_CARD * self._scale, color,
                                      width_px=max(1.1, 1.2 * self._scale))
                self._photos[key] = photo
            self.itemconfigure(item, image=photo, state='normal')

    def advance(self):
        now = time.monotonic()
        for index, (start, old, goal) in list(self._edge_fades.items()):
            t = min(1.0, (now - start) / .18)
            self._edge_mix[index] = old + (goal - old) * (1 - (1 - t) ** 2)
            self._paint_edge(index)
            if t >= 1:
                del self._edge_fades[index]
        for key, start in list(self._speed_fades.items()):
            t = min(1.0, (now - start) / .20)
            self._speed_colors[key] = blend(PALETTE['success'], PALETTE['text'], t)
            if key in self._speed_items:
                self.itemconfigure(self._speed_items[key], fill=self._speed_colors[key])
            if t >= 1:
                del self._speed_fades[key]
        return bool(self._edge_fades or self._speed_fades)

    def _render(self):
        self._after = None
        if self._width <= 1:
            return
        self._last_render = time.monotonic()
        self._rendered_state = (self._signature, round(self._width, 2), round(self._scale, 3))
        self.delete('content')
        self._buttons = []
        self._head_hints.clear()
        self._chart_hits.clear()
        self._tooltip.clear()
        self._card_boxes.clear()
        self._edge_items.clear()
        self._speed_items.clear()
        width = self._width
        if width != self._photo_width:
            self._photos.clear()
            self._photo_width = width
        columns = 4 if width >= 1040 else 2 if width >= 456 else 1
        h, gap = self.CARD_HEIGHT, self.GAP
        w = (width - (columns - 1) * gap) / columns
        for i, (title, icon) in enumerate(self.TITLES):
            row, col = divmod(i, columns)
            x, y = col * (w + gap), row * (h + gap)
            self._card_boxes.append((x, y, w, h))
            self._card(x, y, w, h, radius=RADIUS_CARD, shadow=False)
            self._edge_items.append(self._outline(x, y, w, h))
            self._paint_edge(i)
            self._card(x + self.PAD, y + 16, 30, 30, radius=9,
                       fill=PALETTE['accent_wash'], outline=PALETTE['accent_wash'],
                       shadow=False, matte=PALETTE['panel'])
            s = self._scale
            line_icon(self, icon, (x + self.PAD + 6) * s, (y + 22) * s,
                      18 * s, PALETTE['accent_text'], 'content')
            self._text(x + self.PAD + 40, y + 31, title,
                       self._font('overview-title', FONT, 11, 'bold'), anchor='w')
            getattr(self, f'_card_{i}')(x + self.PAD, y, w - self.PAD * 2, self.view)
        rows = 4 // columns
        height = round((rows * h + (rows - 1) * gap) * self._scale)
        if str(self.cget('height')) != str(height):
            self.configure(height=height)

    def _outline(self, x, y, w, h):
        # Antialiased supersampled overlay image so hover edges match card crispness.
        return tk.Canvas.create_image(
            self, round(x * self._scale), round(y * self._scale),
            anchor='nw', state='hidden', tags=('content', 'fixed'))

    def _metric(self, x, y, width, label, value, formatter=fmt_count, *,
                hero=False, tone=None, motion=None, detail=None):
        label_font = self._font('overview-label', text_font_family(label), 9)
        self._hint_text(x, y, width, label, label_font, PALETTE['muted'], detail=detail)
        known = value is not None
        text = (formatter(value) if formatter else str(value)) if known else '—'
        size = 17 if hero else 11
        family = FONT if formatter is None else FONT_NUM
        font = self._font('overview-value', family, size, 'bold')
        while size > 9 and self._measure(font, text) > width:
            size -= 1
            font = self._font('overview-value', family, size, 'bold')
        color = tone or PALETTE['text']
        if motion:
            previous = self._speed_text.get(motion)
            if known and previous not in (None, '—', text) and not self._reduced_motion:
                self._speed_fades[motion] = time.monotonic()
                self._speed_colors[motion] = PALETTE['success']
                self.animate()
            elif not known:
                self._speed_fades.pop(motion, None)
                self._speed_colors.pop(motion, None)
            self._speed_text[motion] = text
            color = self._speed_colors.get(motion, color)
        value_item = self._text(x, y + (23 if hero else 18), text, font,
                                color if known else PALETTE['faint'], anchor='w')
        if motion:
            self._speed_items[motion] = value_item

    def _note(self, x, y, w, view, has_data, note='', *, detail=None):
        state = view.get('_sample_state', 'ready')
        text = SAMPLE_NOTE[state] if state != 'ready' or not has_data else note
        if not text:
            return
        if state == 'failed' and has_data:
            text += ' · 上次可用数据'
        self._hint_text(x, y + 231, w, text, self._font('overview-note', FONT, 9),
                        PALETTE['error'] if state == 'failed' else PALETTE['muted'],
                        detail=detail if state == 'ready' else None)

    @staticmethod
    def _available(data, name, flag):
        value = data.get(name)
        return value if data.get(flag) and RM.is_number(value) else None

    def _card_0(self, x, y, w, view):
        first, timing = view.get('first_response') or {}, view.get('time') or {}
        value = self._available(first, 'median', 'available')
        self._metric(x, y + 61, w, '首次响应延迟 · 中位数', value, fmt_latency,
                     hero=True, detail=first.get('note') if value is not None else None)
        trend = self._chart(x, y + 102, w, 36, first.get('series'),
                            PALETTE['accent'], axis='time', formatter=fmt_latency)
        ratios = (
            ('模型等待占比', self._available(timing, 'model_ratio', 'model_available'),
             PALETTE['gauge_primary']),
            ('工具执行占比', self._available(timing, 'tool_ratio', 'tool_available'),
             PALETTE['gauge_secondary']),
        )
        for i, (label, ratio, color) in enumerate(ratios):
            cy = y + 152 + i * 36
            self._text(x, cy, label, self._font('overview-label', FONT, 9),
                       PALETTE['muted'], anchor='w')
            self._text(x + w, cy, fmt_pct(ratio),
                       self._font('overview-value', FONT_NUM, 11, 'bold'),
                       PALETTE['text'] if ratio is not None else PALETTE['faint'], anchor='e')
            if ratio is not None:
                self._bar(x, cy + 12, w, 5, PALETTE['track'])
                fill = w * max(0, min(100, ratio)) / 100
                if fill > 0:
                    self._bar(x, cy + 12, fill, min(fill, 5), color)
        has_ratios = any(ratio is not None for _label, ratio, _color in ratios)
        self._note(x, y, w, view, value is not None or trend or has_ratios, '')

    def _card_1(self, x, y, w, view):
        speed, cost = view.get('speed') or {}, view.get('cost') or {}
        tps = self._available(speed, 'tokens_per_second', 'available')
        usd = self._available(cost, 'usd_per_minute', 'available')
        mid = (w + 12) / 2
        cell = mid - 12
        self._metric(x, y + 65, cell, 'Token/s', tps, fmt_tps, hero=True,
                     motion='tps', detail=speed.get('note'))
        self._metric(x + mid, y + 65, cell, 'USD/min', usd, fmt_money, hero=True,
                     motion='cost', detail=cost.get('note'))
        tps_trend = self._chart(x, y + 111, cell, 34, speed.get('series'),
                                 PALETTE['accent'], axis=speed.get('axis'),
                                 formatter=lambda v: f'{fmt_tps(v)} Token/s')
        cost_trend = self._chart(x + mid, y + 111, cell, 34, cost.get('series'),
                                  PALETTE['gauge_secondary'], axis=cost.get('axis'),
                                  formatter=lambda v: f'{fmt_money(v)}/min')
        font = self._font('overview-label', FONT, 9)
        if tps is not None:
            live_note = ('会话估算' if view.get('scope') == 'desktop' else
                         '流式估算' if speed.get('estimated') else
                         '实时实测' if speed.get('basis') == 'live' else '历史加权')
            self._hint_text(x, y + 159, cell, live_note, font, PALETTE['accent_text'],
                            detail=speed.get('note'))
        if usd is not None:
            self._hint_text(x + mid, y + 159, cell,
                            '按价格估算' if cost.get('estimated') else
                            '实时实报' if cost.get('basis') == 'live' else '历史加权',
                            font, PALETTE['muted'], detail=cost.get('note'))
        total, credits = cost.get('total'), cost.get('credits')
        if RM.is_number(total):
            note = f"{'估算累计' if cost.get('total_estimated') else '累计成本'} {fmt_money(total)}"
        elif RM.is_number(credits):
            note = f'订阅额度 {credits:,.4f}'
        else:
            note = ''
        self._note(x, y, w, view, any((tps is not None, usd is not None,
                                      tps_trend, cost_trend, note)), note)

    def _card_2(self, x, y, w, view):
        tools = view.get('tools') or {}
        total = tools.get('total')
        total_known = view.get('_tool_total_known') or (RM.is_number(total) and total > 0)
        mid = (w + 12) / 2
        cell = mid - 12
        outcome = ' · '.join(f'{label} {fmt_count(tools.get(key))}'
                             for key, label in (('success', '成功'), ('failed', '失败'),
                                                ('in_flight', '进行中'), ('interrupted', '中断'),
                                                ('unknown', '未知'))
                             if RM.is_number(tools.get(key)))
        self._metric(x, y + 61, cell, '调用次数', total if total_known else None, hero=True,
                     detail=outcome if total_known else None)
        rates = (('成功率', 'success_rate', 'success'), ('失败率', 'failure_rate', 'error'),
                 ('重复率', 'repeat_rate', 'warning'), ('无效率', 'no_effect_rate', 'warning'),
                 ('超时率', 'timeout_rate', 'error'))
        rate_known = False
        for i, (label, key, tone) in enumerate(rates):
            rate = tools.get(key)
            rate = rate if RM.is_number(rate) else None
            rate_known |= rate is not None
            cx, cy = ((x + mid, 61) if i == 0 else
                      (x + (mid if i % 2 == 0 else 0), 109 + 39 * ((i - 1) // 2)))
            unknown = tools.get({'无效率': 'no_effect_unknown',
                                 '超时率': 'timeout_unknown'}.get(label))
            detail = f'{fmt_count(unknown)} 次调用不可判定，不纳入该指标分母' if unknown else None
            if key == 'failure_rate' and rate and callable(self.on_filter_status):
                detail = '点击筛选失败任务'
                self._buttons.append((cx, y + cy - 6, cx + cell, y + cy + 28,
                                      lambda: self.on_filter_status('failed')))
            elif key == 'success_rate' and rate is not None and callable(self.on_filter_status):
                detail = '点击查看全部任务'
                self._buttons.append((cx, y + cy - 6, cx + cell, y + cy + 32,
                                      lambda: self.on_filter_status('all')))
            self._metric(cx, y + cy, cell, label, rate, fmt_pct, hero=i == 0,
                         tone=PALETTE[tone] if rate else None, detail=detail)
        categories = [row for row in tools.get('by_category') or [] if (row.get('count') or 0) > 0]
        categories.sort(key=lambda row: -row['count'])
        if categories and total:
            colors = ('accent', 'gauge_secondary', 'secondary', 'gauge_cost', 'accent_soft', 'grid_strong')
            full = ' · '.join(f"{row['label']} {fmt_count(row['count'])}" for row in categories)
            names = {'terminal': '终端', 'browser': '浏览器', 'mcp': 'MCP',
                     'filesystem': '文件', 'github': 'GitHub', 'other': '其他'}
            font = self._font('overview-label', FONT, 9)
            self._hint_text(x, y + 189, w, '依赖分布', font, PALETTE['muted'], detail=full)
            self._bar(x, y + 203, w, 6, PALETTE['track'])
            cursor = x
            for row, color in zip(categories, colors):
                span = min(x + w - cursor, w * row['count'] / total)
                if span > 0:
                    self._bar(cursor, y + 203, span, min(6, span), PALETTE[color])
                    pct = row['count'] / total * 100.0
                    self._head_hints.append((
                        cursor, y + 199, cursor + span, y + 213,
                        f"{row['label']} · {fmt_count(row['count'])} 次（{pct:.1f}%）",
                    ))
                    cursor += span
            if view.get('_sample_state', 'ready') == 'ready':
                # Color-keyed direct legend tying each top category name to its bar color.
                lx = x
                ly = y + 231
                for idx_c, (row, color) in enumerate(zip(categories[:2], colors[:2])):
                    short = f"{names.get(row.get('key'), row['label'])} {fmt_count(row['count'])}"
                    dot = dot_photo(max(5.5, 6.2 * self._scale), PALETTE[color])
                    self._photos[('dist-dot', idx_c, color, round(self._scale, 2))] = dot
                    tk.Canvas.create_image(
                        self, round((lx + 3.5) * self._scale), round(ly * self._scale),
                        anchor='center', image=dot, tags=('content', 'fixed'))
                    lx += 10
                    room = max(32.0, x + w - lx - (42 if idx_c == 0 and len(categories) > 1 else 0))
                    shown = self._fit(font, short, room)
                    self._text(lx, ly, shown, font, PALETTE['muted'], anchor='w')
                    lx += self._measure(font, shown) + 10
                if len(categories) > 2 and lx < x + w - 28:
                    extra = f'+{len(categories) - 2} 类'
                    self._hint_text(lx, ly, x + w - lx, extra, font, PALETTE['faint'], detail=full)
            else:
                self._note(x, y, w, view, True)
        else:
            self._note(x, y, w, view, total_known or rate_known,
                       '尚无工具调用' if total_known and total == 0 else '')

    def _card_3(self, x, y, w, view):
        health = view.get('health') or {}
        state = health.get('loop_state')
        loop = {'normal': '正常', 'suspected': '疑似', 'high': '高风险'}.get(state)
        progress, rate = health.get('no_progress_seconds'), health.get('error_rate')
        mid = (w + 12) / 2
        self._metric(x, y + 61, mid - 12, '无进展时长', progress, fmt_seconds, hero=True,
                     detail=health.get('no_progress_note'))
        if rate and callable(self.on_filter_status):
            self._buttons.append((x + mid, y + 54, x + w, y + 96,
                                  lambda: self.on_filter_status('failed')))
        self._metric(x + mid, y + 61, mid - 12, '错误率', rate, fmt_pct, hero=True,
                     tone=PALETTE['error'] if rate else None,
                     detail='点击筛选失败任务' if rate else None)
        cells = (
            ('异常次数', health.get('anomalies'), fmt_count, 'error', 'failed'),
            ('停滞次数', health.get('stalls'), fmt_count, 'warning', None),
            ('恢复次数', health.get('recoveries'), fmt_count, None, None),
            ('循环嫌疑', loop, None, {'suspected': 'warning', 'high': 'error'}.get(state), None),
            ('中断次数', health.get('interruptions'), fmt_count, 'warning', 'interrupted'),
        )
        cell = (w + 8) / 3
        for i, (label, v, formatter, tone, target_status) in enumerate(cells):
            cx_i = x + i % 3 * cell
            cy_i = y + 109 + i // 3 * 39
            tip = None
            if target_status and v and callable(self.on_filter_status):
                tip = f"点击筛选{'失败' if target_status == 'failed' else '中断'}任务"
                self._buttons.append((cx_i, cy_i - 6, cx_i + cell - 6, cy_i + 26,
                                      lambda s=target_status: self.on_filter_status(s)))
            self._metric(cx_i, cy_i, cell - 8,
                         label, v, formatter, tone=PALETTE[tone] if tone and v else None,
                         detail=tip)
        series = self._chart(x, y + 188, w, 33, health.get('series'),
                             PALETTE['gauge_primary'], axis='time',
                             formatter=lambda v: f'{fmt_count(v)} 次异常')
        detail = health.get('no_progress_note') or ''
        note = '' if progress is None else (
            '当前任务停滞' if '当前任务停滞' in detail else
            '模型生成中' if '模型生成中' in detail else
            '工具执行中' if '工具执行中' in detail else '')
        self._note(x, y, w, view, series or progress is not None or rate is not None
                   or any(v is not None for _label, v, _fmt, _tone, _st in cells), note,
                   detail=detail if progress is not None else None)

    def _chart(self, x, y, w, h, points, color, axis, formatter):
        values = downsample_series(points, max_points=48)
        if not values:
            return False
        if len(values) == 1:
            chip_h = min(22, max(18, h - 4))
            cy = y + (h - chip_h) / 2.0
            self._card(x, cy, w, chip_h, chip_h / 2.0, PALETTE['raised'],
                       PALETTE['border'], shadow=False, matte=PALETTE['panel'])
            font = self._font('overview-single', FONT, TYPE_BADGE)
            label = '单次采样 · 暂无趋势' if w >= 145 else '单次采样'
            self._text(x + w / 2.0, cy + chip_h / 2.0, self._fit(font, label, w - 12),
                       font, PALETTE['muted'], anchor='center')
            mapped = [(x + w / 2.0, y + h / 2.0)]
            self._chart_hits.append(((x, y, x + w, y + h), mapped, values, axis, formatter))
            return True
        scale = self._scale
        # Reserve dedicated header headroom for inline scale range so text never collides with curve.
        header_h = 0.0
        if w >= 155:
            r_font = self._font('overview-range', FONT_NUM, 7)
            lo_v = min(v for _t, v in values)
            hi_v = max(v for _t, v in values)
            range_txt = (formatter(hi_v) if abs(hi_v - lo_v) < 1e-6
                         else f'{formatter(lo_v)} ~ {formatter(hi_v)}')
            self._text(x, y, self._fit(r_font, range_txt, w - 4),
                       r_font, PALETTE['faint'], anchor='nw')
            header_h = min(max(12.0, math.ceil(r_font.metrics('linespace') / scale) + 1.0),
                           max(10.0, h - 14.0))
        chart_y = y + header_h
        chart_h = max(12.0, h - header_h)
        mapped = _trend_points(x, chart_y, w, chart_h, values)
        photo = sparkline_photo(
            max(16, int(round(w * scale))), max(10, int(round(chart_h * scale))),
            values, color, PALETTE['accent_wash'],
            ss=4, line_width=max(1.2, 1.45 * scale), show_dot=True)
        if photo is not None:
            key = ('spark', round(x), round(chart_y), len(values), values[0][1], values[-1][1], color)
            self._photos[key] = photo
            tk.Canvas.create_image(
                self, round(x * scale), round(chart_y * scale),
                anchor='nw', image=photo, tags=('content', 'fixed'))
        self._chart_hits.append(((x, chart_y, x + w, chart_y + chart_h), mapped, values, axis, formatter))
        return True

    def _clear_tooltip(self):
        for item in self._tooltip:
            self.delete(item)
        self._tooltip.clear()

    def _motion(self, event):
        super()._motion(event)
        scale = self._scale
        x, y = self.canvasx(event.x) / scale, self.canvasy(event.y) / scale
        index = next((i for i, (cx, cy, w, h) in enumerate(self._card_boxes)
                      if cx <= x < cx + w and cy <= y < cy + h), None)
        self._set_hover(index)
        self._clear_tooltip()
        for (left, top, right, bottom), coords, values, axis, formatter in self._chart_hits:
            if left <= x <= right and top <= y <= bottom:
                i = min(range(len(coords)), key=lambda p: abs(coords[p][0] - x))
                stamp, value = values[i]
                when = (time.strftime('%m-%d %H:%M:%S', time.localtime(stamp))
                        if axis == 'time' else fmt_seconds(stamp))
                font = self._font('overview-label', FONT, 9)
                text = f'{when} · {formatter(value)}'
                width = self._measure(font, text) + 18
                tx = max(1, min(x - width / 2, self._width - width - 1))
                self._tooltip.append(self._card(tx, top - 25, width, 23, 9,
                                   PALETTE['panel'], PALETTE['accent_soft'], shadow=False,
                                   matte=PALETTE['panel']))
                self._tooltip.append(self._text(tx + width / 2, top - 13, text,
                                                font, anchor='center'))
                break


# ---------------------------------------------------------------- detail
class DetailScene(LiveScene):
    """One task inside the drawer, same metric grammar as the overview."""

    def __init__(self, parent, app, on_action=None):
        super().__init__(parent, app)
        self.detail = None
        self.on_action = on_action
        self._signature = None
        self._links = []
        self._shown = {}
        self._targets = {}
        self._value_items = {}
        self._expanded_events = set()
        self._expanded_calls = set()
        self._call_positions = {}
        self._timeline_all = False
        self._tools_all = False
        self._identity = None
        self._snap_values = False
        self._last_timeline_len = 0
        self._flash_newest = False
        self._flash_after = None
        self._flash_target = None
        self.bind('<Destroy>', lambda _: self._cancel_flash(), add='+')

    def _cancel_flash(self):
        if self._flash_after is not None:
            try:
                self.after_cancel(self._flash_after)
            except tk.TclError:
                pass
            self._flash_after = None

    def _clear_timeline_flash(self):
        self._flash_after = None
        self._flash_newest = False
        target = self._flash_target
        self._flash_target = None
        if not target:
            return
        item, w, h = target
        try:
            if self.winfo_exists():
                scale = self._scale
                pw, ph = max(2, int(round(w * scale))), max(2, int(round(h * scale)))
                key = (pw, ph, round(9 * scale, 1), PALETTE['panel_alt'],
                       PALETTE['panel_alt'], False, None, round(scale, 3))
                photo = self._photos.get(key)
                if photo is None:
                    photo = surface_photo(
                        pw, ph, 9 * scale, PALETTE['panel_alt'],
                        PALETTE['panel_alt'], PALETTE['bg'], None, dy=2 * scale)
                    self._photos[key] = photo
                self.itemconfigure(item, image=photo)
        except tk.TclError:
            pass

    def set_detail(self, detail, force=False):
        length = len((detail or {}).get('timeline') or [])
        if detail and length > self._last_timeline_len and self._last_timeline_len:
            self._flash_newest = True
            self._cancel_flash()
        identity = (detail or {}).get('run_id')
        if identity != self._identity:
            self._identity = identity
            self._snap_values = True
            self._expanded_events.clear()
            self._expanded_calls.clear()
            self._timeline_all = False
            self._tools_all = False
            self._last_timeline_len = 0
            self._flash_newest = False
            self._cancel_flash()
        signature = (repr(detail.get('_signature')) if detail else None,
                     self._timeline_all, self._tools_all,
                     frozenset(self._expanded_events))
        if not force and signature == self._signature:
            return
        self._signature = signature
        self.detail = detail
        if self._width > 1 and self.winfo_ismapped():
            self._render()
        else:
            self.after_idle(self._render_when_mapped)

    def _render_when_mapped(self):
        if self.detail is not None and self._width > 1 and self.winfo_ismapped():
            self._render()

    def on_show(self):
        if self.detail is not None and self._width > 1:
            self._render()
        else:
            self.after_idle(self._render_when_mapped)

    def _num(self, key, x, y, target, formatter, font, fill=None,
             anchor='nw'):
        self._targets[key] = target
        shown = self._shown.get(key)
        if not RM.is_number(target):
            self._shown[key] = None
            text = '—'
        elif not RM.is_number(shown) or self._snap_values or _reduced_motion():
            self._shown[key] = float(target)
            text = formatter(float(target))
        else:
            text = formatter(shown)
        item = self._text(x, y, text, font, fill or PALETTE['text'],
                          anchor=anchor)
        self._value_items[key] = (item, formatter)
        return item

    def advance(self):
        active = False
        for key, (item, formatter) in list(self._value_items.items()):
            target = self._targets.get(key)
            shown = self._shown.get(key)
            if not RM.is_number(target) or not RM.is_number(shown):
                continue
            gap = float(target) - shown
            if abs(gap) < max(0.0004, abs(float(target)) * 0.0012):
                continue
            self._shown[key] = shown + gap * 0.34
            try:
                self.itemconfigure(item, text=formatter(self._shown[key]))
            except tk.TclError:
                self._value_items.pop(key, None)
                continue
            active = True
        return active

    # ------------------------------------------------------------------ render
    def _render(self):
        self._after = None
        if self._width <= 1:
            return
        detail = self.detail
        self.delete('content')
        self.delete('clock')
        self._buttons = []
        self._links = []
        self._rows = []
        self._value_items = {}
        if not detail:
            self.configure(height=1)
            return
        width = self._width
        if width != self._photo_width:
            self._photos.clear()
            self._photo_width = width
        pad = 14
        y = 0
        y = self._head(y, width, detail)
        y = self._metrics(y + 12, width, detail)
        y = self._timeline(y + 20, width, detail)
        y = self._tool_rows(y + 20, width, detail)
        y = self._tokens(y + 20, width, detail)
        self.configure(height=max(1, int(round((y + 10) * self._scale))))
        self._snap_values = False

    def _section(self, y, title, subtitle=''):
        sec_font = self._font('d-section', FONT, TYPE_CARD, 'bold')
        self._text(0, y, title, sec_font)
        if subtitle:
            sub_font = self._font('d-sub', FONT, 9)
            self._text(self._measure(sec_font, title) + 8, y + 2,
                       self._fit(sub_font, subtitle, max(40, self._width - 160)),
                       sub_font, PALETTE['faint'])
        return y + 24

    def _head(self, y, width, detail):
        pad = 14
        h = 138
        self._card(0, y, width, h)
        status = detail.get('status') or ''
        group = AO.status_group(status) if detail.get('kind') == 'run' else (
            'running' if detail.get('live') else
            'completed' if detail.get('finished') else 'other')
        color = STATUS_FILL.get(group, PALETTE['muted'])
        pill_font = self._font('d-pill', FONT, TYPE_BADGE, 'bold')
        pill_w = self._pill(
            pad, y + 12, detail.get('status_text') or '—', pill_font,
            blend(PALETTE['panel'], color, 0.12),
            blend(PALETTE['panel'], color, 0.28), color)
        self._text(pad + pill_w + 10, y + 12,
                   detail.get('agent_label') or '—',
                   self._font('d-agent', FONT, TYPE_CARD, 'bold'))
        live = detail.get('live')
        if live:
            self._badge(width - pad, y + 20, '实时', 'success')
        title_font = self._font('d-title', FONT, TYPE_BODY, 'bold')
        self._text(pad, y + 40,
                   self._fit(title_font, detail.get('title') or '未命名任务',
                             max(80, width - pad * 2 - 8)),
                   title_font)
        meta_font = self._font('d-meta', FONT_TIMER, 9)
        meta = f"{detail.get('display_id') or detail.get('run_id') or '—'} · {detail.get('model') or '模型未记录'}"
        self._text(pad, y + 61, self._fit(meta_font, meta, width - pad * 2),
                   meta_font, PALETTE['muted'])
        started = detail.get('started_at')
        started_text = (P.time_label(started) if started else '—')
        self._text(pad, y + 80, f"开始 {started_text} · 历时 {fmt_seconds(detail.get('elapsed_seconds'))}",
                   self._font('d-meta2', FONT, 9), PALETTE['muted'])
        button_y = y + 101
        actions = (('复制 ID', 'copy_id', True),
                   ('打开目录', 'open_dir', detail.get('kind') == 'run'),
                   ('导出 JSON', 'export', detail.get('kind') == 'run' and detail.get('finished')),
                   ('工具记录', 'calls', bool(detail.get('calls'))))
        bx = pad
        for text, action, enabled in actions:
            f = self._font('d-btn', FONT, 9, 'bold')
            bw = self._measure(f, text) + 14
            self._card(bx, button_y, bw, 28, 9,
                       PALETTE['raised'] if enabled else PALETTE['chip'],
                       PALETTE['raised'] if enabled else PALETTE['chip'],
                       shadow=False)
            self._text(bx + bw / 2, button_y + 14, text, f,
                       PALETTE['text'] if enabled else PALETTE['faint'],
                       anchor='center')
            if enabled:
                self._buttons.append((bx, button_y, bx + bw, button_y + 28,
                                      lambda name=action: self._action(name)))
            bx += bw + 5
        return y + h

    def _action(self, name):
        if callable(self.on_action) and self.detail:
            self.on_action(name, self.detail)

    def _metrics(self, y, width, detail):
        metrics = detail.get('metrics') or {}
        y = self._section(y, '本次任务指标')
        first = metrics.get('first_response') or {}
        time_data = metrics.get('time') or {}
        speed = metrics.get('speed') or {}
        cost = metrics.get('cost') or {}
        tools = metrics.get('tools') or {}
        health = metrics.get('health') or {}
        pad = 10
        label_font = self._font('m-label', FONT, 9)
        value_font = self._font('m-value', FONT_NUM, 12, 'bold')
        note_font = self._font('m-note', FONT, 9)

        def tiles(start_y, columns, cells):
            gap = 6
            cell_w = (width - (columns - 1) * gap) / columns
            for index, (key, label, value, formatter, tone) in enumerate(cells):
                x, cy = index % columns * (cell_w + gap), start_y + index // columns * 58
                self._card(x, cy, cell_w, 52, 9, PALETTE['raised'],
                           PALETTE['raised'], shadow=False)
                self._text(x + pad, cy + 6, self._fit(label_font, label, cell_w - pad * 2),
                           label_font, PALETTE['muted'])
                if formatter is None:
                    self._text(x + pad, cy + 24, str(value or '—'), value_font, tone)
                else:
                    self._num(key, x + pad, cy + 23, value, formatter, value_font, tone)
            return start_y + math.ceil(len(cells) / columns) * 58

        ink = PALETTE['text']
        y = tiles(y, 3, (
            ('d.first', '首次响应', first.get('median'), fmt_latency, ink),
            ('d.wait', '模型等待占比', time_data.get('model_ratio'), fmt_pct, ink),
            ('d.tool', '工具执行占比', time_data.get('tool_ratio'), fmt_pct, ink),
        ))
        y = tiles(y, 2, (
            ('d.tps', 'Token/s' + (' · 流式估算' if speed.get('estimated') else ''),
             speed.get('tokens_per_second'), fmt_tps, PALETTE['accent_text']),
            ('d.cost', 'USD/min' + (' · 估算' if cost.get('estimated') else ''),
             cost.get('usd_per_minute'), fmt_money, ink),
        ))
        scope_note = speed.get('note') if speed.get('available') else cost.get('note')
        self._text(2, y + 1, self._fit(note_font, scope_note or '未采集', width - 4),
                   note_font, PALETTE['faint'])
        y += 20

        def grid(title, cells, columns, note=None):
            nonlocal y
            rows = math.ceil(len(cells) / columns)
            row_step = 38
            height = 36 + rows * row_step + (20 if note else 0)
            self._card(0, y, width, height)
            self._text(pad, y + 8, title, self._font('m-group', FONT, TYPE_AUX, 'bold'))
            cell_w = (width - 2 * pad) / columns
            for index, (label, value, formatter, tone) in enumerate(cells):
                x = pad + index % columns * cell_w
                cy = y + 30 + index // columns * row_step
                self._text(x, cy, label, note_font, PALETTE['faint'])
                if formatter is None:
                    self._text(x, cy + 17, value, self._font('m-cell', FONT_NUM, TYPE_BODY, 'bold'), tone)
                else:
                    self._num(f'd.{title}.{label}', x, cy + 17, value, formatter,
                              self._font('m-cell', FONT_NUM, TYPE_BODY, 'bold'), tone)
            if note:
                self._text(pad, y + height - 18, self._fit(note_font, note, width - pad * 2),
                           note_font, PALETTE['faint'])
            y += height + 8

        grid('工具调用', [
            (label, tools.get(key), fmt_pct, PALETTE[tone] if tools.get(key) else ink)
            for label, key, tone in (('成功率', 'success_rate', 'success'),
                                     ('失败率', 'failure_rate', 'error'),
                                     ('重复率', 'repeat_rate', 'warning'),
                                     ('无效率', 'no_effect_rate', 'warning'),
                                     ('超时率', 'timeout_rate', 'error'))
        ], 3)
        loop = health.get('loop_state')
        health_cells = [
            ('无进展', health.get('no_progress_seconds'), fmt_seconds, ink),
            ('异常', health.get('anomalies'), fmt_count,
             PALETTE['error'] if health.get('anomalies') else ink),
            ('错误率', health.get('error_rate'), fmt_pct, ink),
            ('循环风险', {'normal': '未发现', 'suspected': '疑似',
                           'high': '高风险'}.get(loop, '—'), None,
             PALETTE['warning'] if loop in ('suspected', 'high') else ink),
            ('停滞', health.get('stalls'), fmt_count, ink),
            ('恢复', health.get('recoveries'), fmt_count, ink),
            ('中断', health.get('interruptions'), fmt_count, ink),
        ]
        grid('运行健康', health_cells, 4, health.get('no_progress_note'))
        return y

    def _timeline(self, y, width, detail):
        rows = detail.get('timeline') or []
        shown = rows if self._timeline_all else rows[-10:]
        hidden = max(0, len(rows) - len(shown))
        y = self._section(y, '执行时间线')
        pad = 14
        if not rows:
            h = 46
            self._card(0, y, width, h)
            self._text(pad, y + 15, '暂无事件记录',
                       self._font('tl-empty', FONT, 9), PALETTE['muted'])
            return y + h
        if hidden or (self._timeline_all and len(rows) > 10):
            f = self._font('tl-more', FONT, 9, 'bold')
            text = '收起较早事件' if self._timeline_all else f'显示更早的 {hidden} 条'
            bw = self._measure(f, text) + 22
            self._card(0, y, bw, 26, 8, PALETTE['raised'], PALETTE['raised'],
                       shadow=False)
            self._text(bw / 2, y + 13, text, f, PALETTE['text'],
                       anchor='center')
            self._buttons.append((0, y, bw, y + 26, self._toggle_timeline))
            y += 32
        for index, row in enumerate(reversed(shown)):
            real_index = len(rows) - 1 - index
            event_key = row.get('key') or real_index
            expanded = event_key in self._expanded_events
            row_h = 40
            detail_h = 0
            call_id = row.get('call_id')
            can_locate = expanded and call_id and any(
                call.get('id') == call_id for call in detail.get('calls') or [])
            if expanded:
                detail_h = 12 + len(row.get('detail') or []) * 17 + (24 if can_locate else 0)
            h = row_h + detail_h
            fresh = (self._flash_newest and index == 0)
            card_item = self._card(
                0, y, width, h, 9,
                PALETTE['accent_wash'] if fresh else PALETTE['panel_alt'],
                PALETTE['accent_wash'] if fresh else PALETTE['panel_alt'],
                shadow=False)
            if fresh:
                self._flash_target = (card_item, width, h)
            tone = PALETTE.get(row.get('tone') or 'normal', PALETTE['muted'])
            dot = dot_photo(max(6.0, 7.0 * self._scale), tone)
            self._photos[('tl-dot', index, tone)] = dot
            tk.Canvas.create_image(self, round((pad + 6) * self._scale),
                                   round((y + 16) * self._scale),
                                   image=dot, anchor='center', tags='content')
            if real_index:
                self.create_line(pad + 6, y - 1, pad + 6, y + 10,
                                 fill=PALETTE['grid'], tags='content')
            self._text(pad + 18, y + 6,
                       self._fit(self._font('tl-title', FONT, 9, 'bold'),
                                 row.get('title') or '', max(80, width - 150)),
                       self._font('tl-title', FONT, 9, 'bold'))
            self._text(width - pad, y + 6,
                       (f"{RM.latency_text(row['duration'])}"
                        if RM.is_number(row.get('duration')) else
                        (f"+{float(row['t']):.2f}s" if RM.is_number(row.get('t')) else '—')),
                       self._font('tl-time', FONT_TIMER, TYPE_BADGE), PALETTE['muted'],
                       anchor='ne')
            self._text(pad + 18, y + 23,
                       str(row.get('ts') or '').replace('T', ' ')[:19],
                       self._font('tl-ts', FONT_TIMER, TYPE_BADGE), PALETTE['faint'])
            chevron = '▾' if expanded else '▸'
            self._text(width - pad, y + 23, chevron,
                       self._font('tl-chev', FONT, 9), PALETTE['faint'],
                       anchor='ne')
            if expanded and row.get('detail'):
                dy = y + 40
                for label, value in row.get('detail'):
                    self._text(pad + 20, dy, f'{label}：',
                               self._font('tl-dl', FONT, 9), PALETTE['faint'])
                    font = self._font('tl-dv', FONT, 9)
                    self._text(pad + 20 + 48, dy, self._fit(font, str(value), width - 102),
                               font, PALETTE['muted'])
                    dy += 17
            if can_locate:
                link_y = y + h - 24
                self._text(pad + 20, link_y + 3, '定位关联工具调用 →',
                           self._font('tl-link', FONT, 9, 'bold'), PALETTE['accent_text'])
                self._buttons.append((pad + 16, link_y, width, y + h,
                                      lambda ident=call_id: self._locate_call(ident)))
            self._links.append((0, y, width, y + h,
                                lambda idx=event_key: self._toggle_event(idx)))
            y += h + 6
        self._last_timeline_len = len(rows)
        if self._flash_newest and self._flash_after is None:
            self._flash_after = self.after(240, self._clear_timeline_flash)
        return y

    def _toggle_timeline(self):
        self._timeline_all = not self._timeline_all
        self._render()

    def _toggle_event(self, index):
        if index in self._expanded_events:
            self._expanded_events.discard(index)
        else:
            self._expanded_events.add(index)
        self._render()

    def _tool_rows(self, y, width, detail):
        self._call_positions.clear()
        calls = detail.get('calls') or []
        shown = calls if self._tools_all else calls[-6:]
        y = self._section(y, '工具调用记录',
                          f'{len(calls)} 次真实调用 · 可打开完整表格'
                          if calls else '该任务没有工具调用记录')
        pad = 14
        if not calls:
            h = 46
            self._card(0, y, width, h)
            self._text(pad, y + 14, '暂无真实工具调用记录',
                       self._font('tool-empty', FONT, 9), PALETTE['faint'])
            return y + h
        if len(calls) > 6:
            f = self._font('tool-more', FONT, 9, 'bold')
            text = '收起较早调用' if self._tools_all else f'展开已采集的 {len(calls)} 条'
            bw = self._measure(f, text) + 22
            self._card(0, y, bw, 26, 8, PALETTE['raised'], PALETTE['raised'],
                       shadow=False)
            self._text(bw / 2, y + 13, text, f, PALETTE['text'],
                       anchor='center')
            self._buttons.append((0, y, bw, y + 26, self._toggle_tools))
            y += 32
        head_h = 24
        row_h = 44
        display = []
        for index, call in enumerate(reversed(shown)):
            key = call.get('id') or (call.get('started'), call.get('name'), index)
            detail_rows = call.get('detail')
            if isinstance(detail_rows, str):
                detail_rows = [('说明', detail_rows)]
            if not detail_rows:
                detail_rows = [('说明', '日志未提供错误详情' if call.get('status') == 'failed'
                                else '没有更多采集信息')]
            expanded = key in self._expanded_calls
            display.append((call, key, detail_rows if expanded else [], expanded))
        h = head_h + sum(row_h + 16 * len(lines) for _call, _key, lines, _expanded in display) + 6
        self._card(0, y, width, h)
        self._text(pad, y + 5, '工具', self._font('th', FONT, 9, 'bold'),
                   PALETTE['faint'])
        self._text(width - pad - 96, y + 5, '状态',
                   self._font('th2', FONT, 9, 'bold'), PALETTE['faint'],
                   anchor='ne')
        self._text(width - pad, y + 5, '耗时',
                   self._font('th3', FONT, 9, 'bold'), PALETTE['faint'],
                   anchor='ne')
        cy = y + head_h
        for index, (call, key, detail_rows, expanded) in enumerate(display):
            self._call_positions[key] = cy
            if index:
                self.create_line(pad, cy - 1, width - pad, cy - 1,
                                 fill=PALETTE['grid'], tags='content')
            status = call.get('status') or 'running'
            status_text = {'success': '成功', 'completed': '成功',
                           'failed': '失败', 'running': '进行中',
                           'interrupted': '中断'}.get(status, status)
            tone = {'success': 'success', 'completed': 'success',
                    'failed': 'error', 'running': 'muted',
                    'interrupted': 'warning'}.get(status, 'muted')
            flags = []
            if call.get('repeat'):
                flags.append('重复')
            if call.get('no_effect') is True:
                flags.append('无效')
            if call.get('timeout'):
                flags.append('超时')
            name = ('▾ ' if expanded else '▸ ') + (call.get('name') or '未命名工具')
            self._text(pad, cy + 5,
                       self._fit(self._font('tc-name', FONT, 9, 'bold'), name,
                                 max(60, width - 170)),
                       self._font('tc-name', FONT, 9, 'bold'))
            meta = call.get('category_label') or call.get('category') or ''
            if RM.is_number(call.get('started')):
                meta += f" · 开始 +{RM.duration_text(call.get('started'))}"
            if flags:
                meta += ' · ' + ' / '.join(flags)
            self._text(pad, cy + 23,
                       self._fit(self._font('tc-meta', FONT, 9), meta,
                                 max(60, width - 170)),
                       self._font('tc-meta', FONT, 9), PALETTE['faint'])
            self._text(width - pad - 96, cy + 12, status_text,
                       self._font('tc-status', FONT, 9, 'bold'),
                       PALETTE.get(tone, PALETTE['muted']), anchor='ne')
            self._text(width - pad, cy + 12,
                       fmt_latency(call.get('duration')),
                       self._font('tc-dur', FONT_NUM, 9), PALETTE['muted'],
                       anchor='ne')
            for line_no, (label, value) in enumerate(detail_rows):
                font = self._font('tc-meta', FONT, 9)
                self._text(pad, cy + row_h + line_no * 16,
                           self._fit(font, f'{label}：{value}', width - pad * 2),
                           font, PALETTE['muted'])
            dy = cy + row_h + len(detail_rows) * 16
            self._links.append((0, cy, width, dy, lambda ident=key: self._toggle_call(ident)))
            cy = dy
        return y + h

    def _toggle_tools(self):
        self._tools_all = not self._tools_all
        self._render()

    def _locate_call(self, key):
        calls = (self.detail or {}).get('calls') or []
        self._tools_all = self._tools_all or not any(call.get('id') == key for call in calls[-6:])
        self._expanded_calls.add(key)
        self._render()

        def scroll_to_call():
            st = self.master.master
            position = self._call_positions.get(key)
            if position is None:
                return
            height = st.inner.winfo_height()
            st.canvas.yview_moveto(max(0, (position * self._scale - 42) / max(1, height)))

        self.after_idle(scroll_to_call)

    def _toggle_call(self, key):
        if key in self._expanded_calls:
            self._expanded_calls.remove(key)
        else:
            self._expanded_calls.add(key)
        self._render()

    def _tokens(self, y, width, detail):
        tokens = detail.get('tokens') or {}
        finished = detail.get('finished')
        y = self._section(y, 'Token 总结',
                          '任务结束后生成 · 字段存在包含关系，不重复相加'
                          if finished else '运行中只显示实时速率，不提前生成总结')
        pad = 14
        if not finished:
            h = 60
            self._card(0, y, width, h)
            note = ('会话日志未确认结束' if detail.get('kind') == 'session'
                    else '任务尚未结束')
            self._text(pad, y + 14, note,
                       self._font('tk-wait', FONT, 9, 'bold'))
            self._text(pad, y + 34,
                       '完成后显示输入 / 输出 / 推理 / 缓存 / 无效 Token 总结',
                       self._font('tk-wait2', FONT, 9), PALETTE['faint'])
            return y + h
        rows = (
            ('输入 Token', fmt_count(tokens.get('input')),
             '含缓存输入' if (tokens.get('cache_read') or tokens.get('cache_write'))
             else '服务端输入用量'),
            ('输出 Token', fmt_count(tokens.get('output')),
             '含推理输出' if tokens.get('reasoning_available') else '服务端输出用量'),
            ('推理 Token', fmt_count(tokens.get('reasoning'))
             if tokens.get('reasoning_available') else '—',
             '输出子集' if tokens.get('reasoning_available') else '模型未返回'),
            ('缓存 Token', (f"{fmt_count(tokens.get('cache_read'))} / "
                            f"{fmt_count(tokens.get('cache_write'))}")
             if (tokens.get('cache_read') is not None or
                 tokens.get('cache_write') is not None) else '—',
             '读取 / 写入 · 输入子集'),
            ('无效 Token', fmt_count(tokens.get('invalid'))
             if tokens.get('invalid') is not None else '不可归因',
             tokens.get('invalid_basis') or ''),
        )
        costs = detail.get('cost_rows') or {}
        if RM.is_number(costs.get('allowance')):
            allowance_text = fmt_money(costs.get('allowance'))
        elif RM.is_number(costs.get('credits')):
            allowance_text = f"{costs['credits']:.4f} 额度"
        else:
            allowance_text = '—'
        cost_rows = (
            ('实际扣费', fmt_money(costs.get('actual'))
             if costs.get('actual') is not None else '不可用'),
            ('订阅额度', allowance_text),
            ('目录参考价', (fmt_money(costs.get('list')) + '（估算）')
             if RM.is_number(costs.get('list')) else '—'),
            ('本地价格估算', (fmt_money(costs.get('configured')) + '（估算）')
             if RM.is_number(costs.get('configured')) else '—'),
            ('结算口径', (costs.get('primary') or '不可用') +
             (f" · {fmt_money(costs.get('primary_amount'))}"
              if RM.is_number(costs.get('primary_amount')) else '')),
        )
        row_h = 36 if any(note for _label, _value, note in rows) else 22
        h = 28 + len(rows) * row_h + 8 + len(cost_rows) * 22 + 32
        self._card(0, y, width, h)
        cy = y + 10
        for label, value, note in rows:
            self._text(pad, cy, label, self._font('tk-l', FONT, 9),
                       PALETTE['muted'])
            self._text(width - pad, cy, str(value),
                       self._font('tk-v', FONT_NUM, 10, 'bold'),
                       PALETTE['text'], anchor='ne')
            if note:
                self._text(pad, cy + 16,
                           self._fit(self._font('tk-n', FONT, 9), note,
                                     max(60, width - pad * 2 - 80)),
                           self._font('tk-n', FONT, 9), PALETTE['faint'])
            cy += row_h
        cy += 4
        self.create_line(pad, cy, width - pad, cy, fill=PALETTE['grid'],
                         tags='content')
        cy += 8
        for label, value in cost_rows:
            self._text(pad, cy, label, self._font('tk-c2', FONT, 9),
                       PALETTE['muted'])
            self._text(width - pad, cy, str(value),
                       self._font('tk-v2', FONT, 9, 'bold'), PALETTE['text'],
                       anchor='ne')
            cy += 22
        complete = '完整' if tokens.get('usage_complete') else '部分缺失'
        self._text(pad, y + h - 18,
                   f'用量完整性：{complete} · 推理默认是输出子集，不重复相加',
                   self._font('tk-c', FONT, 9), PALETTE['faint'])
        return y + h

    # ---------------------------------------------------------------- input
    def _click(self, event):
        x = self.canvasx(event.x) / self._scale
        y = self.canvasy(event.y) / self._scale
        for x0, y0, x1, y1, callback in self._buttons:
            if x0 <= x <= x1 and y0 <= y <= y1 and callable(callback):
                callback()
                return
        for x0, y0, x1, y1, callback in self._links:
            if x0 <= x <= x1 and y0 <= y <= y1 and callable(callback):
                callback()
                return

    def _motion(self, event):
        x = self.canvasx(event.x) / self._scale
        y = self.canvasy(event.y) / self._scale
        hit = any(x0 <= x <= x1 and y0 <= y <= y1
                  for x0, y0, x1, y1, _cb in self._buttons)
        hit = hit or any(x0 <= x <= x1 and y0 <= y <= y1
                         for x0, y0, x1, y1, _cb in self._links)
        self.configure(cursor='hand2' if hit else '')


# ---------------------------------------------------------------- drawer
class TaskDrawer(tk.Frame):
    SLIDE_MS = 220

    def __init__(self, parent, app, on_close=None, on_action=None):
        super().__init__(parent, bg=PALETTE['panel'], bd=0,
                         highlightthickness=1,
                         highlightbackground=PALETTE['border'])
        self.app = app
        self.on_close = on_close
        self.on_action = on_action
        self.visible = False
        self.on_hidden = None
        self._offset = 0
        self._after = None
        self._last_run = None
        self.scale = max(1.0, float(getattr(app, 'ui_scale', 1.0) or 1.0))
        header = tk.Frame(self, bg=PALETTE['panel'],
                          height=int(52 * self.scale))
        header.pack(fill='x', padx=14, pady=(8, 0))
        header.pack_propagate(False)
        left = tk.Frame(header, bg=PALETTE['panel'])
        left.pack(side='left', fill='x', expand=True)
        tk.Label(left, text='任务详情', bg=PALETTE['panel'],
                 fg=PALETTE['text'], font=ui_font(TYPE_CARD, 'bold'),
                 anchor='w').pack(fill='x')
        self.subtitle = tk.StringVar(value='选择任务查看真实运行指标')
        tk.Label(left, textvariable=self.subtitle, bg=PALETTE['panel'],
                 fg=PALETTE['faint'], font=ui_font(TYPE_AUX), anchor='w').pack(fill='x')
        self.close_chip = ttk.Button(header, text='关闭 ×', width=8,
                                     command=self._request_close)
        self.close_chip.pack(side='right', pady=(8, 0))
        tk.Frame(self, bg=PALETTE['border'], height=1).pack(fill='x',
                                                            padx=14, pady=(8, 0))
        self.page = ScrollHost(self, background=PALETTE['panel'])
        self.page.pack(fill='both', expand=True)
        self.scene = DetailScene(self.page.inner, app, on_action=on_action)
        self.scene.pack(fill='x', padx=14, pady=14)
        self.bind('<Destroy>', lambda _: self._cancel())

    def _cancel(self):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def width_px(self):
        host = self.master
        return max(1, min(int(404 * self.scale), host.winfo_width() - 16))

    def _place(self, offset):
        self._offset = int(round(offset))
        self.place(relx=1.0, x=self._offset, y=0, relheight=1.0,
                   width=self.width_px(), anchor='ne')
        self.lift()

    def _hide(self):
        self.place_forget()
        self._offset = self.width_px()
        if callable(self.on_hidden):
            self.on_hidden()

    def open(self):
        was_moving = self._after is not None
        self.visible = True
        if _reduced_motion():
            self._cancel()
            self._place(0)
            self.after_idle(self.scene.on_show)
            return
        self._animate(self._offset if was_moving else self.width_px(), 0)

    def close(self):
        if not self.visible:
            return
        self.visible = False
        if _reduced_motion():
            self._cancel()
            self._hide()
            return
        self._animate(self._offset, self.width_px())

    def _request_close(self):
        if callable(self.on_close):
            self.on_close()

    def _animate(self, start, end):
        self._cancel()
        width = self.width_px()
        start = max(0, min(start, width))
        end = max(0, min(end, width))
        closing = end > start
        duration = float(T.DRAWER_CLOSE_MS if closing else T.DRAWER_OPEN_MS)
        begin = time.monotonic()

        def step():
            self._after = None
            elapsed = (time.monotonic() - begin) * 1000.0
            progress = min(1.0, elapsed / duration)
            eased = ease_drawer(progress)
            offset = start + (end - start) * eased
            if progress >= 1.0:
                if end >= width:
                    self._hide()
                else:
                    self._place(0)
                    self.after_idle(self.scene.on_show)
                return
            self._place(offset)
            self._after = self.after(16, step)

        self._place(start)
        step()

    def set_detail(self, detail):
        if not detail:
            self.subtitle.set('选择任务查看真实运行指标')
            self.scene.set_detail(None, force=True)
            return
        run_id = detail.get('run_id')
        if run_id != self._last_run:
            try:
                self.page.canvas.yview_moveto(0)
            except tk.TclError:
                pass
        self._last_run = run_id
        self.subtitle.set(f"{(detail.get('display_id') or run_id or '')[:16]} · "
                          f"{detail.get('agent_label') or ''}")
        self.scene.set_detail(detail)


# ---------------------------------------------------------------- page
class AgentMonitorPage(tk.Frame):
    DATA_LIVE_MS = 400
    DATA_IDLE_MS = 1200
    ANIM_MS = 45
    SEARCH_MS = 220
    PAGE_SIZE = 100

    def __init__(self, parent, app):
        super().__init__(parent, bg=T.BG)
        self.app = app
        self.scale = max(1.0, float(getattr(app, 'ui_scale', 1.0) or 1.0))
        self.visible = False
        self._closing = False
        self._refreshing = False
        self._data_after = None
        self._anim_after = None
        self._search_after = None
        self._last_db_check = 0.0
        self._scope = 'all'
        self._range = '24h'
        self._status = 'all'
        self._sort_key = 'updated'
        self._sort_desc = True
        self._search = ''
        self._base_rows = []
        self._row_map = {}
        self._row_models = {}
        self._sampled_runs = {}
        self._pagination = 0
        self._page_count = 1
        self._detached_detail = None
        self._detail = None
        self._desktop_error = None
        self._manual_thread = None
        self._db_unavailable = False
        self._next_expiry = math.inf
        self._dock_width = None
        self._last_columns = None
        self._last_data_sig = None
        self._live_fetched = 0.0
        self._selected_key = None
        self._drawer_open = False
        self._syncing_selection = False
        self._history = {}
        self._history_stamp = object()
        self._summaries = {}
        self._row_cache = {}
        self._detail_signature = None
        self._live_snapshot = None
        self._scope_options = {}
        self._sample_state = 'loading'
        self._layout_wide = None
        self._build()
        self._escape_binding = self.winfo_toplevel().bind('<Escape>', self._on_escape, add='+')

    # ------------------------------------------------------------------ build
    def _build(self):
        px = lambda n: round(n * self.scale)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.main = tk.Frame(self, bg=T.BG)
        self.main.grid(row=0, column=0, sticky='nsew')
        self.main.columnconfigure(0, weight=1)
        self.main.rowconfigure(1, weight=1)
        self.scroller = ScrollHost(self.main, background=T.BG)
        self.scroller.grid(row=1, column=0, sticky='nsew')
        self.control = tk.Frame(self.main, bg=T.BG)
        self.control.grid(row=0, column=0, sticky='ew',
                          padx=(0, self.scroller.scrollbar._gutter), pady=(px(10), px(15)))
        self._build_control()
        self.scroller.canvas.bind('<Configure>', self._fit_board, add='+')
        content = self.scroller.inner
        content.columnconfigure(0, weight=1)
        self.overview = OverviewScene(content, self.app,
                                      on_filter_status=self._drill_status)
        self.overview.grid(row=0, column=0, sticky='ew', pady=(0, px(14)))
        self.overview.bind('<Configure>', self._fit_board, add='+')
        self.overview.animate = self._wake_animation
        self.board = RoundedCard(
            content, height=px(246), padding=px(14), background=T.BG,
            fill=PALETTE['panel'], border=PALETTE['border'],
            radius=px(RADIUS_CARD), fill_height=True, shadow=False)
        self.board.grid(row=1, column=0, sticky='ew', pady=(0, px(2)))
        body = self.board.body
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        head = tk.Frame(body, bg=PALETTE['panel'])
        head.grid(row=0, column=0, sticky='ew', pady=(0, px(8)))
        tk.Label(head, text='任务列表', bg=PALETTE['panel'],
                 fg=PALETTE['text'], font=ui_font(TYPE_CARD, 'bold'),
                 anchor='w', padx=0, pady=0).pack(side='left')
        self.count_var = tk.StringVar(value='—')
        tk.Label(head, textvariable=self.count_var, bg=PALETTE['panel'],
                 fg=PALETTE['muted'], font=ui_font(TYPE_AUX), anchor='w',
                 padx=0, pady=0).pack(side='left', padx=(px(10), 0))
        self.reset_filter_btn = RoundButton(head, text='重置筛选',
                                            surface=PALETTE['panel'],
                                            command=self.reset_filters)
        self.status_rail = CapsuleRail(body, self._set_status, self.scale,
                                       surface=PALETTE['panel'], height=32, size=10, counted=True)
        self.status_rail.grid(row=1, column=0, sticky='ew', pady=(0, px(6)))
        self._update_status_chips()
        self.table_host = tk.Frame(body, bg=PALETTE['panel'])
        self.table_host.grid(row=2, column=0, sticky='nsew')
        self.table_host.rowconfigure(0, weight=1)
        self.table_host.columnconfigure(0, weight=1)
        self.columns = (
            ('task', '任务 / ID', 282, 230, 'w', True),
            ('agent', 'Agent', 122, 106, 'w', False),
            ('status', '状态', 101, 84, 'center', False),
            ('first', '首次响应', 101, 84, 'e', False),
            ('tps', 'Token/s', 85, 72, 'e', False),
            ('tools', '工具成功率', 106, 94, 'e', False),
            ('health', '运行健康', 105, 94, 'w', False),
            ('updated', '更新时间', 123, 114, 'e', False),
        )
        style = ttk.Style(self)
        style.configure('AgentMonitor.Treeview', rowheight=px(34), font=ui_font(TYPE_BODY))
        style.configure('AgentMonitor.Treeview.Cell', padding=(px(8), 0))
        style.configure('AgentMonitor.Treeview.Heading', padding=(px(8), px(7)),
                        font=ui_font(TYPE_AUX, 'bold'))
        self.tree = ttk.Treeview(
            self.table_host, columns=[column[0] for column in self.columns],
            show='headings', selectmode='browse', style='AgentMonitor.Treeview')
        for key, title, width, minwidth, anchor, _stretch in self.columns:
            self.tree.heading(key, text=title, anchor=anchor,
                              command=lambda name=key: self._sort_by(name))
            self.tree.column(key, width=px(width), minwidth=px(minwidth),
                             anchor=anchor, stretch=False)
        self.tree.heading('updated', text='更新时间 ▼', anchor='e')
        for key in STATUS_FILL:
            bg = STATUS_ROW_BG.get(key, PALETTE['panel'])
            self.tree.tag_configure(key, background=bg)
            self.tree.tag_configure(f'hover:{key}',
                                    background=blend(bg, PALETTE['accent_soft'], .25))
        self.tree.grid(row=0, column=0, sticky='nsew')
        self.vbar = SoftScrollbar(self.table_host, orient='vertical',
                                  command=self.tree.yview, track=PALETTE['panel'])
        self.vbar.grid(row=0, column=1, sticky='ns')
        self.hbar = SoftScrollbar(self.table_host, orient='horizontal',
                                  command=self.tree.xview, track=PALETTE['panel'])
        self.hbar.grid(row=1, column=0, sticky='ew')
        self.table_host.rowconfigure(1, minsize=self.hbar.winfo_reqheight())
        self.table_host.columnconfigure(1, minsize=self.vbar.winfo_reqwidth())
        self.hbar.grid_remove()
        self.vbar.grid_remove()
        self.tree.configure(yscrollcommand=lambda lo, hi: self._table_scroll(self.vbar, lo, hi),
                            xscrollcommand=lambda lo, hi: self._table_scroll(self.hbar, lo, hi))
        self.empty_label = tk.Frame(self.tree, bg=PALETTE['panel'])
        empty_icon = tk.Canvas(self.empty_label, width=px(40), height=px(40),
                               bg=PALETTE['panel'], highlightthickness=0, borderwidth=0)
        empty_icon.pack(pady=(0, px(8)))
        self._empty_photo = surface_photo(px(40), px(40), px(12), PALETTE['accent_wash'],
                                          PALETTE['accent_wash'], PALETTE['panel'])
        empty_icon.create_image(0, 0, image=self._empty_photo, anchor='nw')
        line_icon(empty_icon, 'tasks', px(10), px(10), px(20), PALETTE['accent_text'])
        self.empty_var = tk.StringVar(value='正在读取任务…')
        tk.Label(self.empty_label, textvariable=self.empty_var, bg=PALETTE['panel'],
                 fg=PALETTE['muted'], font=ui_font(TYPE_BODY), padx=0, pady=0).pack()
        self.empty_reset_btn = RoundButton(self.empty_label, text='重置筛选',
                                           surface=PALETTE['panel'],
                                           command=self.reset_filters)
        self.empty_label.place(relx=.5, rely=.5, anchor='center')
        self._hovered_row = None
        self._row_hint = CapsuleTooltip(self.winfo_toplevel(), animated=False)
        self._row_hint_after = None
        self._row_hint_key = None
        self._table_font = make_font(root=self, family=FONT, size=TYPE_BODY)
        self.tree.bind('<<TreeviewSelect>>', self._on_select)
        self.tree.bind('<ButtonPress-1>', self._on_tree_press)
        self.tree.bind('<ButtonRelease-1>', self._on_tree_click)
        self.tree.bind('<Return>', lambda _e: self.open_detail())
        self.tree.bind('<MouseWheel>', self._tree_wheel_at_edge, add='+')
        self.tree.bind('<Shift-MouseWheel>', self._tree_horizontal)
        self.tree.bind('<Configure>', lambda e: self._apply_columns(e.width), add='+')
        self.tree.bind('<Motion>', self._tree_motion)
        self.tree.bind('<Leave>', lambda _: self._clear_row_hover(), add='+')
        self.tree.bind('<Unmap>', lambda _: self._clear_row_hover(), add='+')
        pager = tk.Frame(body, bg=PALETTE['panel'])
        pager.grid(row=3, column=0, sticky='e', pady=(px(4), 0))
        self.next_page = ttk.Button(pager, text='下一页', width=7,
                                    command=lambda: self._change_page(1))
        self.next_page.pack(side='right')
        self.page_var = tk.StringVar(value='1 / 1')
        tk.Label(pager, textvariable=self.page_var, width=9, bg=PALETTE['panel'],
                 fg=PALETTE['muted'], font=ui_font(TYPE_AUX, family=FONT_TIMER)).pack(side='right')
        self.prev_page = ttk.Button(pager, text='上一页', width=7,
                                    command=lambda: self._change_page(-1))
        self.prev_page.pack(side='right')
        self.pager = pager
        self.pager.grid_remove()
        self.drawer = TaskDrawer(self, self.app, on_close=self.close_drawer,
                                 on_action=self._drawer_action)
        self.drawer.on_hidden = self._sync_dock
        self.bind('<Configure>', self._on_configure, add='+')

    def _build_control(self):
        px = lambda n: round(n * self.scale)
        control = self.control
        control.columnconfigure(0, weight=1)
        header = tk.Frame(control, bg=T.BG)
        header.grid(row=0, column=0, sticky='ew', pady=(0, px(13)))
        title = tk.Frame(header, bg=T.BG)
        title.pack(side='left', fill='x', expand=True)
        tk.Label(title, text='Agent 监控', bg=T.BG, fg=PALETTE['text'],
                 font=ui_font(T.TYPE_PAGE, 'bold'), anchor='w', padx=0, pady=0).pack(anchor='w')
        status_box = tk.Frame(header, bg=T.BG)
        status_box.pack(side='right', padx=(px(12), 0))
        self.refresh_stamp_var = tk.StringVar(value='')
        tk.Label(status_box, textvariable=self.refresh_stamp_var, bg=T.BG,
                 fg=PALETTE['faint'], font=ui_font(TYPE_AUX, family=FONT_TIMER),
                 anchor='e').pack(side='left', padx=(0, px(10)))
        self.connection = ConnectionChip(status_box, self.scale)
        self.connection.pack(side='right')
        self.scope_rail = CapsuleRail(control, self._set_scope, self.scale)
        self.scope_rail.grid(row=1, column=0, sticky='ew', pady=(0, px(6)))
        self.scope_rail.set_options([('all', '全部 Agent')], 'all')

        self.toolbar = toolbar = tk.Frame(control, bg=T.BG)
        toolbar.grid(row=2, column=0, sticky='ew')
        toolbar.columnconfigure(1, weight=1)
        self.range_rail = CapsuleRail(toolbar, self._set_range, self.scale,
                                      joined=True, height=34, size=10, scroll=False)
        self.range_rail.set_options([(key, label) for key, label, _ in AO.WINDOWS], self._range)
        self.range_rail.grid(row=0, column=0, sticky='w')
        self.search_var = tk.StringVar()
        self.search_box = tk.Canvas(toolbar, bg=T.BG, width=px(228), height=px(34),
                                    borderwidth=0, highlightthickness=0)
        self._search_bg = self.search_box.create_image(0, 0, anchor='nw')
        line_icon(self.search_box, 'search', px(11), px(9), px(16), PALETTE['muted'])
        self.search_entry = tk.Entry(
            self.search_box, textvariable=self.search_var, font=ui_font(TYPE_BODY),
            background=PALETTE['panel'], foreground=PALETTE['text'],
            insertbackground=PALETTE['text'], selectbackground=PALETTE['accent_wash'],
            selectforeground=PALETTE['text'], relief='flat', borderwidth=0,
            highlightthickness=0)
        self._search_win = self.search_box.create_window(px(34), px(17),
                                                          anchor='w', window=self.search_entry)
        self.search_placeholder = tk.Label(self.search_box, text='搜索任务或 ID',
                                            font=ui_font(TYPE_BODY), bg=PALETTE['panel'],
                                            fg=PALETTE['muted'], padx=0, pady=0,
                                            anchor='w', cursor='xterm')
        # Native embedded widgets always sit above ordinary canvas items.
        self._search_hint = self.search_box.create_window(
            px(34), px(17), anchor='w', window=self.search_placeholder)
        self.search_clear_btn = tk.Label(
            self.search_box, text='×', font=ui_font(12, 'bold'),
            bg=PALETTE['panel'], fg=PALETTE['muted'], cursor='hand2',
            padx=px(4), pady=0)
        self.search_clear_btn.bind('<Button-1>', lambda _e: self._clear_search())
        self._search_clear = self.search_box.create_window(
            px(214), px(17), anchor='e', window=self.search_clear_btn, state='hidden')
        self.search_placeholder.bind('<Button-1>', lambda _: self.search_entry.focus_set())
        self.search_box.bind('<Button-1>', lambda _: self.search_entry.focus_set())
        self.search_box.bind('<Configure>', self._paint_search)
        self.search_entry.bind('<FocusIn>', self._paint_search)
        self.search_entry.bind('<FocusOut>', self._paint_search)
        self.search_box.grid(row=0, column=2, sticky='ew', padx=(px(12), px(8)))
        self._search_trace = self.search_var.trace_add('write', self._on_search_key)
        self.refresh_chip = CapsuleRail(toolbar, lambda _key: self.manual_refresh(),
                                        self.scale, height=34, scroll=False, single=True,
                                        icon='refresh', size=10)
        self.refresh_chip.set_options([('refresh', '刷新')], None)
        self.refresh_chip.grid(row=0, column=3, sticky='e')
        toolbar.bind('<Configure>', self._on_control_configure, add='+')

    # --------------------------------------------------------------- layout
    def _paint_search(self, _event=None):
        w, h = self.search_box.winfo_width(), int(self.search_box.cget('height'))
        if w < 2:
            return
        focused = self.focus_get() is self.search_entry
        has_text = bool(self.search_var.get())
        key = (w, focused, has_text)
        if getattr(self, '_search_paint_key', None) != key:
            self._search_paint_key = key
            self._search_photo = surface_photo(w, h, h / 2, PALETTE['panel'],
                                               T.SOURCE_FOCUS if focused else PALETTE['border'], T.BG)
            self.search_box.itemconfigure(self._search_bg, image=self._search_photo)
            right_pad = round((62 if has_text else 46) * self.scale)
            self.search_box.itemconfigure(self._search_win, width=max(1, w - right_pad))
            self.search_box.coords(self._search_clear, w - round(10 * self.scale), h // 2)
        self.search_box.itemconfigure(
            self._search_hint, state='normal' if not focused and not has_text
            else 'hidden')
        self.search_box.itemconfigure(
            self._search_clear, state='normal' if has_text else 'hidden')

    def _on_control_configure(self, event):
        if event.widget is not self.toolbar:
            return
        px = lambda n: round(n * self.scale)
        threshold = (self.range_rail.winfo_reqwidth() + self.refresh_chip.winfo_reqwidth()
                     + px(248))
        wide = event.width >= threshold
        if wide == self._layout_wide:
            return
        self._layout_wide = wide
        if wide:
            self.search_box.grid(row=0, column=2, columnspan=1, padx=(px(12), px(8)),
                                 pady=0, sticky='ew')
            self.refresh_chip.grid(row=0, column=3, pady=0)
        else:
            self.search_box.grid(row=1, column=0, columnspan=3,
                                 padx=(0, px(8)), pady=(px(8), 0), sticky='ew')
            self.refresh_chip.grid(row=1, column=3, pady=(px(8), 0))

    def _fit_board(self, _event=None):
        if not hasattr(self, 'board'):
            return
        px = lambda n: round(n * self.scale)
        height = max(px(246), self.scroller.canvas.winfo_height()
                     - self.overview.winfo_reqheight() - px(14) - px(2))
        if int(self.board.cget('height')) != height:
            self.board.configure(height=height)

    @staticmethod
    def _table_scroll(bar, low, high):
        bar.set(low, high)
        if float(high) - float(low) < .99999:
            if not bar.winfo_manager():
                bar.grid()
        elif bar.winfo_manager():
            bar.grid_remove()

    def _apply_columns(self, width):
        if width < 2:
            return
        # The clam Treeview keeps a two-pixel well inset on each side.
        width -= 4
        show_agent = self._scope in ('all', 'desktop:all')
        visible = [col for col in self.columns if show_agent or col[0] != 'agent']
        px = lambda n: round(n * self.scale)
        minima = [px(col[3]) for col in visible]
        targets = [px(col[2]) for col in visible]
        extra = max(0, width - sum(minima))
        range_ = sum(targets) - sum(minima)
        ratio = min(1.0, extra / max(1, range_))
        widths = [lo + int((hi - lo) * ratio) for lo, hi in zip(minima, targets)]
        widths[0] += max(0, width - sum(widths))
        display = tuple(col[0] for col in visible)
        signature = (display, tuple(widths))
        if signature == self._last_columns:
            return
        previous = self.tree.xview()[0]
        if not self._last_columns or display != self._last_columns[0]:
            self.tree.configure(displaycolumns=display)
        self._last_columns = signature
        for (key, *_), value in zip(visible, widths):
            self.tree.column(key, width=value)
        self.tree.xview_moveto(previous)

    def _sync_dock(self):
        wide = self.winfo_width() / self.scale >= 1100
        reserve = (self.drawer.width_px() + int(14 * self.scale)
                   if wide and (self._drawer_open or self.drawer.winfo_manager())
                   else 0)
        if reserve != self._dock_width:
            self._dock_width = reserve
            self.main.grid_configure(padx=(0, reserve))

    def _on_configure(self, event=None):
        self._sync_dock()
        if self._drawer_open and self.drawer._after is None:
            self.drawer._place(0)

    # --------------------------------------------------------------- lifecycle
    def capture_state(self):
        """Snapshot filter, drawer, and scroll state across live theme remounts."""
        try:
            scroll_y = self.scroller.canvas.yview()[0]
        except (tk.TclError, AttributeError):
            scroll_y = 0.0
        return {
            'scope': self._scope,
            'range': self._range,
            'status': self._status,
            'search': self._search,
            'sort_key': self._sort_key,
            'sort_desc': self._sort_desc,
            'pagination': self._pagination,
            'selected_key': self._selected_key,
            'drawer_open': self._drawer_open,
            'scroll_y': scroll_y,
        }

    def restore_state(self, state):
        if not isinstance(state, dict):
            return
        self._scope = state.get('scope') or 'all'
        self._range = state.get('range') or '24h'
        self._status = state.get('status') or 'all'
        self._search = state.get('search') or ''
        self._sort_key = state.get('sort_key') or 'updated'
        self._sort_desc = bool(state.get('sort_desc', True))
        self._pagination = max(0, int(state.get('pagination') or 0))
        if self.search_var.get() != self._search:
            self.search_var.set(self._search)
        self.scope_rail.set_active(self._scope)
        self.range_rail.set_active(self._range)
        for column, text, _w, _m, anchor, _stretch in self.columns:
            marker = (' ▼' if self._sort_desc else ' ▲') if column == self._sort_key else ''
            self.tree.heading(column, text=text + marker, anchor=anchor)
        self._last_data_sig = None
        if state.get('drawer_open') and state.get('selected_key'):
            self._selected_key = state['selected_key']
            self._drawer_open = True

    def restore_scroll(self, state):
        if not isinstance(state, dict):
            return
        scroll_y = state.get('scroll_y')
        if RM.is_number(scroll_y) and scroll_y > 0:
            try:
                self.scroller.canvas.yview_moveto(float(scroll_y))
            except (tk.TclError, AttributeError):
                pass
        if state.get('drawer_open') and state.get('selected_key'):
            self.refresh(force=True)
            if self._selected_key in self._row_map:
                self._refresh_detail(force=True)
                self._sync_dock()
                self.drawer.open()

    def start(self):
        if self.visible:
            self._schedule_data(0)
            self._schedule_anim()

    def stop(self):
        self._closing = True
        self.drawer._cancel()
        self._clear_row_hover()
        if getattr(self, '_escape_binding', None):
            try:
                if self.winfo_exists():
                    top = self.winfo_toplevel()
                    if top.winfo_exists():
                        top.unbind('<Escape>', self._escape_binding)
            except tk.TclError:
                pass
            self._escape_binding = None
        for attribute in ('_data_after', '_anim_after', '_search_after'):
            value = getattr(self, attribute, None)
            if value is not None:
                try:
                    self.after_cancel(value)
                except tk.TclError:
                    pass
                setattr(self, attribute, None)

    def set_visible(self, visible, *, immediate=True):
        visible = bool(visible)
        if visible == self.visible:
            return
        self.visible = visible
        if visible:
            delay = (0 if immediate else
                     (self.DATA_LIVE_MS if self.app.runner.active else self.DATA_IDLE_MS))
            self._schedule_data(delay)
            self._schedule_anim()
            self.after_idle(self.overview.on_show)
        else:
            for attr in ('_data_after', '_anim_after'):
                timer = getattr(self, attr)
                if timer is not None:
                    self.after_cancel(timer)
                    setattr(self, attr, None)

    def set_window_active(self, active):
        """Suspend polling & animation timers when minimized; resume quietly."""
        if not self.visible or self._closing:
            return
        if active:
            if self._data_after is None:
                delay = (self.DATA_LIVE_MS if self.app.runner.active
                         else self.DATA_IDLE_MS)
                self._schedule_data(delay)
            if self._anim_after is None:
                self._schedule_anim()
        else:
            for attr in ('_data_after', '_anim_after'):
                timer = getattr(self, attr, None)
                if timer is not None:
                    try:
                        self.after_cancel(timer)
                    except tk.TclError:
                        pass
                    setattr(self, attr, None)

    def _schedule_data(self, delay):
        if self._data_after is not None:
            try:
                self.after_cancel(self._data_after)
            except tk.TclError:
                pass
        self._data_after = self.after(delay, self._data_tick)

    def _data_tick(self):
        self._data_after = None
        if self._closing or not self.visible or getattr(self.app, '_closing', False):
            return
        try:
            if (not self.app.runner.active and not self.app.preview
                    and time.monotonic() - self._last_db_check > 3.0):
                self._last_db_check = time.monotonic()
                try:
                    self._db_unavailable = False
                    self.app.reload_runs_if_changed()
                    self._db_unavailable = getattr(self.app, '_ui_db_stamp', None) is None
                except (OSError, ValueError):
                    self._db_unavailable = True
                except Exception:
                    self._db_unavailable = True
            self.refresh()
        finally:
            if not self._closing and self.visible:
                self._schedule_data(self.DATA_LIVE_MS if self.app.runner.active
                                    else self.DATA_IDLE_MS)

    def _schedule_anim(self, delay=None):
        if self._anim_after is not None or _reduced_motion() or not self.visible:
            return
        self._anim_after = self.after(delay or self.ANIM_MS, self._anim_tick)

    def _wake_animation(self):
        if self._closing or not self.visible:
            return
        if self._anim_after is not None:
            self.after_cancel(self._anim_after)
            self._anim_after = None
        self._schedule_anim(16)

    def _anim_tick(self):
        self._anim_after = None
        if self._closing or not self.visible:
            return
        active = self.overview.advance()
        if self._drawer_open:
            active = self.drawer.scene.advance() or active
        if active:
            self._schedule_anim(24)

    # ---------------------------------------------------------------- refresh
    def set_refreshing(self, refreshing):
        """Reflect coordinated in-flight refresh state in toolbar controls."""
        flag = bool(refreshing)
        if hasattr(self, 'refresh_chip') and self.refresh_chip.winfo_exists():
            self.refresh_chip.set_busy(flag, '刷新中' if flag else '刷新')
        if hasattr(self, 'refresh_stamp_var'):
            cadence = (f'{self.DATA_LIVE_MS / 1000:.1f}s 实时'
                       if getattr(self.app.runner, 'active', False)
                       else f'{self.DATA_IDLE_MS / 1000:.1f}s 轮询')
            if flag:
                self.refresh_stamp_var.set(f'正在刷新… · {cadence}')
            else:
                self.refresh_stamp_var.set(f"更新于 {time.strftime('%H:%M:%S')} · {cadence}")

    def manual_refresh(self):
        if (getattr(self.app, '_manual_refresh_coordinated', False)
                and callable(getattr(self.app, 'manual_refresh', None))):
            self.app.manual_refresh(source='agent')
            return
        if not self.app.preview:
            try:
                self.app.reload_runs_if_changed(force=True)
                self._db_unavailable = self.app._ui_db_stamp is None
            except Exception:
                self._db_unavailable = True
        service = getattr(self.app, 'live_service', None)
        thread = self._manual_thread
        if (service is not None and hasattr(service, 'refresh_once')
                and (thread is None or not thread.is_alive())):
            import threading
            self._manual_thread = threading.Thread(target=service.refresh_once, daemon=True,
                                                  name='agent-monitor-refresh')
            self._manual_thread.start()
        self._live_fetched = 0.0
        self.refresh(force=True)

    def refresh(self, force=False, render=True):
        if self._closing or self._refreshing or not self.visible:
            return
        self._refreshing = True
        try:
            self._refresh_inner(force=force)
        except Exception:
            # Monitoring is passive: preserve cached values and never affect a run.
            self._last_data_sig = None
            LOG.debug('Agent Monitor refresh failed', exc_info=True)
            try:
                self._sample_problem('failed')
            except Exception:
                self.connection.set_state('采样失败', PALETTE['error'])
        finally:
            self._refreshing = False

    def _sample_problem(self, state):
        view = self.overview.view
        if (view.get('_scope_key'), view.get('window')) != (self._scope, self._range):
            view = {'_scope_key': self._scope, 'window': self._range}
            self._base_rows = []
            self._row_map = {}
        self._sample_state = state
        self.overview.set_view({**view, '_sample_state': state})
        self._update_connection()
        self._update_status_chips()
        self._apply_filters()

    def _refresh_inner(self, force=False):
        live = self._live()
        self._live_snapshot = live
        runs = self.app.runs or []
        now = time.time()
        self._refresh_scope_options(live, runs)
        desktop = self._scope.startswith('desktop:')
        if not desktop:
            if self._db_unavailable:
                self._last_data_sig = None
                self._sample_problem('failed')
                return
            self._ensure_history()
        if desktop:
            if 'scan_seq' in (live or {}) and live.get('scan_seq') is not None:
                live_seq = ('seq', live.get('scan_seq'))
            else:
                live_seq = tuple(
                    (a.get('id'), a.get('status'), a.get('last_event_at'), a.get('output_tokens'))
                    for a in ((live or {}).get('agents') or ())
                )
        else:
            live_seq = None
        signature = (self._history_stamp, getattr(self.app, '_runs_revision', 0),
                     self._scope, self._range, live_seq)
        idle_safe = not self.app.runner.active
        if (idle_safe and not force and now < self._next_expiry
                and signature == self._last_data_sig):
            self._update_connection(stamp_updated=False)
            return
        self._sampled_runs.clear()
        self._next_expiry = math.inf
        limit = AO.window_seconds(self._range)
        sample_state = 'ready'
        if desktop:
            key = self._scope.split(':', 1)[1]
            source = next((item for item in (live or {}).get('sources') or []
                           if item.get('key') == key), None)
            session_list = [item for item in (live or {}).get('agents') or []
                            if (key == 'all' or item.get('agent') == key)
                            and item.get('journal') and item.get('session_id')
                            and AO.session_in_window(item, self._range, now)]
            if self._desktop_error and not session_list:
                self._sample_problem('failed')
                return
            overview = AO.build_desktop_overview(source, session_list, self._range, now)
            overview['scope_label'] = ('本机 · 全部 Agent' if key == 'all' else
                                       f"本机 · {(source or {}).get('label') or key}")
            rows = [{**AO.session_row(session, now), 'raw': session}
                    for session in session_list]
            tool_total_known = any(RM.is_number(session.get('tool_calls'))
                                   for session in session_list)
            if self._desktop_error:
                sample_state = 'failed'
            elif not live.get('generated_at') or (not rows and (
                    live.get('scan_seconds') == 0 or any(
                        src.get('running_sessions') for src in live.get('sources') or []
                        if key in ('all', src.get('key'))))):
                sample_state = 'loading'
        else:
            agent = None if self._scope == 'all' else self._scope.split(':', 1)[1]
            scoped = []
            for run in runs:
                if (agent is not None and run.get('agent') != agent) or not AO.in_window(
                        run, self._range, now):
                    continue
                scoped.append(run)
                if limit is not None and run.get('status') not in AO.ACTIVE_STATUSES:
                    stamp = RM.parse_time(run.get('created_at')) or AO.run_stamp(run)
                    if stamp is not None:
                        self._next_expiry = min(self._next_expiry, stamp + limit)
            overview = AO.build_overview(scoped, self._summary_for, self._range, now)
            overview['scope_label'] = ('全部 Agent · 运行场次' if agent is None
                                       else self._agent_label(agent))
            rows = [{**self._run_row_model(run, now), 'raw': run} for run in scoped]
            tool_total_known = False
            if not (overview['tools'].get('total') or 0):
                for run in scoped:
                    summary = self._summary_for(run) or {}
                    observations = run.get('observations') or {}
                    if (summary.get('live') or summary.get('monitor_events_file')
                            or observations.get('available') is True):
                        tool_total_known = True
                        break
            if (self.app.runner.active and not overview.get('live')
                    and any(run.get('status') == 'running' for run in scoped)):
                sample_state = 'loading'
        self._sample_state = sample_state
        overview.update(_scope_key=self._scope, _sample_state=sample_state,
                        _tool_total_known=tool_total_known)
        self._base_rows = rows
        self._row_map = {row['key']: row for row in rows}
        self.overview.set_view(overview)
        self._update_connection()
        self._update_status_chips()
        self._apply_filters()
        if self._drawer_open:
            self._refresh_detail()
        self._last_data_sig = signature

    def _ensure_history(self, force=False):
        stamp = getattr(self.app, '_ui_db_stamp', None)
        if not force and stamp == self._history_stamp:
            return
        rows = self.app.store.monitor_summaries()
        self._history_stamp = stamp
        self._history = {row.get('run_id'): row for row in rows
                         if isinstance(row, dict) and row.get('run_id')}
        self._summaries.clear()
        self._row_models.clear()
        self._last_data_sig = None

    def _run_row_model(self, run, now):
        run_id = run.get('id')
        summary = self._summary_for(run)
        if not (summary or {}).get('live'):
            cached = self._row_models.get(run_id)
            if cached is not None and cached[0] is summary:
                return cached[1]
        row = AO.run_row(run, summary, now)
        if not (summary or {}).get('live'):
            self._row_models[run_id] = (summary, row)
        return row

    def _summary_for(self, run):
        run_id = run.get('id')
        if run_id is None:
            return None
        if self.app.runner.active and run.get('status') in AO.ACTIVE_STATUSES:
            if run_id not in self._sampled_runs:
                self._sampled_runs[run_id] = self.app.sample_monitor_run(run_id)
            live = self._sampled_runs[run_id]
            if live and live.get('run_id') == run_id and live.get('agent') == run.get('agent'):
                return live
        cached = self._summaries.get(run_id)
        if cached is not None:
            return cached
        stored = self._history.get(run_id)
        if (stored and stored.get('run_id') == run_id
                and stored.get('agent') == run.get('agent')
                and stored.get('status') == run.get('status')):
            summary = dict(stored)
            summary['live'] = False
            summary['runner_active'] = False
        else:
            observed_run = {**run, 'requests': [
                dict(record) for record in (run.get('requests') or [])
                if isinstance(record, dict)]}
            embedded = observed_run.get('monitor')
            if (isinstance(embedded, dict)
                    and (embedded.get('run_id'), embedded.get('agent'), embedded.get('status'))
                    != (run_id, run.get('agent'), run.get('status'))):
                observed_run.pop('monitor', None)
            summary = RM.summarize_run(
                observed_run, self.app.store.data, self.app.monitor_service.config,
                self.app.monitor_service.pricing) or {}
        # Cache the real generation-window speed once per run; a telemetry
        # refresh must not re-walk hundreds of request records.
        summary['_measured'] = AO.request_speed(run.get('requests'))
        self._summaries[run_id] = summary
        return summary

    def note_reload(self):
        self._history_stamp = object()
        self._summaries.clear()
        self._row_models.clear()
        self._last_data_sig = None

    def note_run_event(self, run_id):
        self._summaries.pop(run_id, None)
        self._row_models.pop(run_id, None)
        self._sampled_runs.pop(run_id, None)
        self._last_data_sig = None

    def _live(self):
        now = time.monotonic()
        if self._live_snapshot is not None and now - self._live_fetched < 0.8:
            return self._live_snapshot
        service = getattr(self.app, 'live_service', None)
        if service is None:
            self._desktop_error = 'service unavailable'
            return {'sources': [], 'agents': []}
        self._live_fetched = now
        try:
            snap = service.snapshot()
        except Exception as error:
            self._desktop_error = type(error).__name__
            return self._live_snapshot or {'sources': [], 'agents': []}
        self._desktop_error = (snap or {}).get('error')
        return snap or {'sources': [], 'agents': []}

    @staticmethod
    def _agent_label(key):
        return P.AGENT_NAMES.get(key, key) if key else '未知 Agent'

    def _refresh_scope_options(self, live, runs):
        extra = sorted({str(run['agent']) for run in runs if run.get('agent')
                        and run['agent'] not in AGENTS})
        options = {'all': '全部 Agent'}
        options.update((f'agent:{key}', self._agent_label(key))
                       for key in (*AGENTS, *extra))
        options['desktop:all'] = '本机·全部'
        for source in (live or {}).get('sources') or []:
            if key := source.get('key'):
                options[f'desktop:{key}'] = f"本机·{source.get('label') or key}"
        if self._scope not in options:
            options[self._scope] = self._scope_options.get(
                self._scope, self._scope.split(':', 1)[-1])
        self._scope_options = options
        self.scope_rail.set_options(options.items(), self._scope)

    def _update_connection(self, stamp_updated=True):
        cadence = (f'{self.DATA_LIVE_MS / 1000:.1f}s 实时'
                   if getattr(self.app.runner, 'active', False)
                   else f'{self.DATA_IDLE_MS / 1000:.1f}s 轮询')
        if hasattr(self, 'refresh_stamp_var'):
            if getattr(self.app, '_manual_refresh_inflight', False):
                self.refresh_stamp_var.set(f'正在刷新… · {cadence}')
            elif stamp_updated or not self.refresh_stamp_var.get():
                self.refresh_stamp_var.set(f"更新于 {time.strftime('%H:%M:%S')} · {cadence}")
        if self._sample_state == 'failed':
            self.connection.set_state('采样失败', PALETTE['error'])
        elif self._sample_state == 'loading':
            self.connection.set_state('正在采样', PALETTE['warning'])
        elif self._scope.startswith('desktop:'):
            live = self._live_snapshot or {}
            key = self._scope.split(':', 1)[1]
            generated = live.get('generated_at')
            if RM.is_number(generated) and time.time() - generated >= 5:
                self.connection.set_state('日志更新延迟', PALETTE['warning'])
            elif any(src.get('running_sessions') for src in live.get('sources') or []
                     if key in ('all', src.get('key'))):
                self.connection.set_state('本机日志实时', PALETTE['success'], True)
            else:
                self.connection.set_state('本机日志空闲', PALETTE['muted'])
        elif self.overview.view.get('live'):
            self.connection.set_state('正在观测', PALETTE['success'], True)
        else:
            self.connection.set_state('监控就绪', PALETTE['muted'])

    def _update_status_chips(self):
        counts = {}
        for row in self._base_rows:
            key = row.get('status_group')
            counts[key] = counts.get(key, 0) + 1
        desktop = self._scope.startswith('desktop:')
        # If a task-only status is selected, surface the still-active filter
        # on desktop too instead of silently resetting the user's selection.
        options = [('all', '全部')]
        counts['all'] = len(self._base_rows)
        for key, label, _ in STATUS_GROUPS:
            if not desktop or key in ('running', 'completed', self._status):
                options.append((key, label))
                counts.setdefault(key, 0)
        if not self._base_rows and self._sample_state != 'ready':
            counts = dict.fromkeys(key for key, _ in options)
        self.status_rail.set_options(options, self._status, counts)

    # ---------------------------------------------------------------- filters
    def _apply_filters(self, force=False):
        needle = self._search.strip().casefold()
        rows = []
        for row in self._base_rows:
            haystack = ' '.join((row.get('id') or '', row.get('title') or '',
                                 row.get('agent_label') or '')).casefold()
            if needle and needle not in haystack:
                continue
            if self._status != 'all' and row.get('status_group') != self._status:
                continue
            rows.append(row)
        key = self._sort_key
        desc = self._sort_desc

        def sort_value(row):
            if key in ('first', 'tps', 'tools'):
                source = {'first': 'first_seconds', 'tps': 'tps',
                          'tools': 'tool_success_rate'}[key]
                value = row.get(source)
                return (1, 0.0) if not RM.is_number(value) else (0, float(value))
            if key == 'updated':
                value = row.get('updated')
                return (1, 0.0) if not RM.is_number(value) else (0, float(value))
            if key == 'status':
                return (0, row.get('status_text') or '')
            if key == 'health':
                return (0, row.get('health_text') or '')
            if key == 'agent':
                return (0, row.get('agent_label') or '')
            return (0, ((row.get('title') or '') + (row.get('id') or '')).lower())

        rows.sort(key=sort_value, reverse=desc)
        if key in ('first', 'tps', 'tools', 'updated'):
            rows.sort(key=lambda row: sort_value(row)[0])
        self._filtered_rows = rows
        self._render_page()
        unit = '个会话' if self._scope.startswith('desktop:') else '个任务'
        filtered_active = bool(self._status != 'all' or self._search)
        total_n = len(self._base_rows)
        if not rows and self._sample_state != 'ready':
            label = '—'
        elif filtered_active and total_n:
            label = f'已筛选 {len(rows):,} / {total_n:,} {unit}'
        else:
            label = f'{len(rows):,} {unit}'
        self.count_var.set(label)
        if hasattr(self, 'reset_filter_btn'):
            if filtered_active:
                if not self.reset_filter_btn.winfo_manager():
                    self.reset_filter_btn.pack(side='right')
            elif self.reset_filter_btn.winfo_manager():
                self.reset_filter_btn.pack_forget()

    def _change_page(self, delta):
        self._pagination = max(0, min(self._page_count - 1, self._pagination + delta))
        self._render_page()
        self.tree.yview_moveto(0)

    def _render_page(self):
        rows = self._filtered_rows
        self._page_count = max(1, math.ceil(len(rows) / self.PAGE_SIZE))
        self._pagination = min(self._pagination, self._page_count - 1)
        start = self._pagination * self.PAGE_SIZE
        self._render_table(rows[start:start + self.PAGE_SIZE])
        if self._page_count == 1:
            self.pager.grid_remove()
        else:
            self.pager.grid()
            self.page_var.set(f'{self._pagination + 1} / {self._page_count}')
            self.prev_page.state(['!disabled' if self._pagination > 0 else 'disabled'])
            self.next_page.state(['!disabled' if self._pagination + 1 < self._page_count else 'disabled'])

    def _render_table(self, rows):
        tree = self.tree
        ids = [row['key'] for row in rows]
        current = list(tree.get_children())
        present, desired = set(current), set(ids)
        first = tree.yview()[0] if current else 0.0
        first_index = min(len(current) - 1, int(round(first * len(current))))
        first_key = current[first_index] if current else None
        self._syncing_selection = True
        try:
            removed = present - desired
            if removed:
                if self._hovered_row in removed:
                    self._clear_row_hover()
                tree.delete(*removed)
                for key in removed:
                    self._row_cache.pop(key, None)
            for index, row in enumerate(rows):
                key = row['key']
                values = self._row(row)
                tag = row.get('status_group') or 'other'
                signature = (values, tag)
                display_tag = self._display_tag(key, tag)
                if key not in present:
                    tree.insert('', index, iid=key, values=values, tags=(display_tag,))
                elif self._row_cache.get(key) != signature:
                    tree.item(key, values=values, tags=(display_tag,))
                self._row_cache[key] = signature
            if current != ids and tuple(ids) != tree.get_children():
                tree.set_children('', *ids)
            if self._selected_key in desired and tree.selection() != (self._selected_key,):
                tree.selection_set(self._selected_key)
        finally:
            self._syncing_selection = False
        if ids:
            if self.empty_label.winfo_manager():
                self.empty_label.place_forget()
            if current != ids:
                tree.yview_moveto(ids.index(first_key) / len(ids) if first_key in desired else first)
        else:
            text = {'loading': '正在读取任务…', 'failed': '任务记录暂不可用',
                    'ready': '当前筛选范围内暂无任务记录'}[self._sample_state]
            if self.empty_var.get() != text:
                self.empty_var.set(text)
            can_reset = bool(self._sample_state == 'ready' and (
                self._status != 'all' or self._search
                or self._scope != 'all' or self._range != 'all'))
            if hasattr(self, 'empty_reset_btn'):
                if can_reset and not self.empty_reset_btn.winfo_manager():
                    self.empty_reset_btn.pack(pady=(round(10 * self.scale), 0))
                elif not can_reset and self.empty_reset_btn.winfo_manager():
                    self.empty_reset_btn.pack_forget()
            if not self.empty_label.winfo_manager():
                self.empty_label.place(relx=.5, rely=.5, anchor='center')
                self.empty_label.lift()

    def _display_tag(self, key, status):
        return f'hover:{status}' if key == self._hovered_row else status

    def _set_row_hover(self, key):
        if key == self._hovered_row:
            return
        old, self._hovered_row = self._hovered_row, key
        for iid in (old, key):
            if iid and self.tree.exists(iid) and iid in self._row_cache:
                self.tree.item(iid, tags=(self._display_tag(iid, self._row_cache[iid][1]),))

    def _clear_row_hint(self):
        if self._row_hint_after is not None:
            self.after_cancel(self._row_hint_after)
            self._row_hint_after = None
        self._row_hint_key = None
        self._row_hint.hide()

    def _clear_row_hover(self):
        self._set_row_hover(None)
        self._clear_row_hint()

    def _tree_motion(self, event):
        key = self.tree.identify_row(event.y) or None
        self._set_row_hover(key)
        column = self.tree.identify_column(event.x)
        if not key or not column or self.tree.identify_region(event.x, event.y) != 'cell':
            self._clear_row_hint()
            return
        field = self.tree.column(column, 'id')
        value = self.tree.set(key, field)
        width = self.tree.column(field, 'width')
        if not value or (field != 'task' and self._table_font.measure(value) + 8 < width):
            self._clear_row_hint()
            return
        target = (key, column)
        if target != self._row_hint_key:
            self._clear_row_hint()
            self._row_hint_key = target
            self._row_hint_after = self.after(
                450, self._show_row_hint, target, field, value, event.x_root, event.y_root)

    def _show_row_hint(self, target, field, value, x, y):
        self._row_hint_after = None
        if target != self._row_hint_key or not self.tree.winfo_viewable():
            return
        if field == 'task':
            row = self._row_map.get(target[0]) or {}
            value = '\n'.join(str(row[key]) for key in ('title', 'id') if row.get(key)) or value
        self._row_hint.show(value, x, y)

    def _row(self, row):
        cached = row.get('_values')
        if cached is not None:
            return cached
        ident = str(row.get('id') or '')
        short = ident if len(ident) <= 12 else f'{ident[:4]}…{ident[-5:]}'
        task = f"{short} · {row.get('title') or ''}"
        first = (RM.latency_text(row.get('first_seconds'))
                 if RM.is_number(row.get('first_seconds')) else '—')
        tps = (f"{row['tps']:,.1f}" if RM.is_number(row.get('tps')) else '—')
        success = (f"{row['tool_success_rate']:.1f}%"
                   if RM.is_number(row.get('tool_success_rate')) else '—')
        values = (task, row.get('agent_label') or '—',
                  row.get('status_text') or '—', first, tps, success,
                  row.get('health_text') or '—', row.get('updated_text') or '—')
        row['_values'] = values
        return values

    # ------------------------------------------------------------------ events
    def _set_scope(self, scope):
        if scope == self._scope:
            return
        if self._search_after is not None:
            self.after_cancel(self._search_after)
            self._search_after = None
            self._search = self.search_var.get().strip()
        self._scope = scope
        self.scope_rail.set_active(scope)
        self._pagination = 0
        self.close_drawer(restore_focus=False)
        self._apply_columns(self.tree.winfo_width())
        self.refresh(force=True)

    def _set_range(self, key):
        if key == self._range:
            return
        self._range = key
        self._pagination = 0
        self.range_rail.set_active(key)
        self.refresh(force=True)

    def _set_status(self, key):
        if key == self._status:
            return
        self._status = key
        self._pagination = 0
        self._update_status_chips()
        self._apply_filters()

    def _drill_status(self, key):
        """Coordinate Overview card clicks with the task list filter."""
        target = 'all' if (key != 'all' and self._status == key) else key
        self._set_status(target)

    def _clear_search(self):
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except tk.TclError:
                pass
            self._search_after = None
        if self.search_var.get():
            self.search_var.set('')
        if self._search:
            self._search = ''
            self._pagination = 0
            self._apply_filters()
        self._paint_search()

    def reset_filters(self):
        """Explicit one-click reset restoring all filters and search."""
        changed_scope = (self._scope != 'all' or self._range != '24h')
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except tk.TclError:
                pass
            self._search_after = None
        self._search = ''
        if self.search_var.get():
            self.search_var.set('')
        self._status = 'all'
        self._pagination = 0
        if changed_scope:
            self._scope = 'all'
            self._range = '24h'
            self.scope_rail.set_active('all')
            self.range_rail.set_active('24h')
            self._apply_columns(self.tree.winfo_width())
            self.refresh(force=True)
        else:
            self._update_status_chips()
            self._apply_filters()
        self._paint_search()

    def _on_search_key(self, *_args):
        self._paint_search()
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except tk.TclError:
                pass
        self._search_after = self.after(self.SEARCH_MS, self._search_now)

    def _search_now(self):
        self._search_after = None
        value = self.search_var.get().strip()
        if value != self._search:
            self._search = value
            self._pagination = 0
            self._apply_filters()

    def _sort_by(self, key):
        if key == self._sort_key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key = key
            self._sort_desc = key in ('updated', 'first', 'tps', 'tools')
        for column, text, _w, _m, anchor, _stretch in self.columns:
            marker = ''
            if column == self._sort_key:
                marker = ' ▼' if self._sort_desc else ' ▲'
            self.tree.heading(column, text=text + marker, anchor=anchor)
        self._pagination = 0
        self._apply_filters()

    def _tree_wheel_at_edge(self, event):
        self._clear_row_hover()
        start, end = self.tree.yview()
        if (event.delta < 0 and end >= .999) or (event.delta > 0 and start <= .001):
            self.scroller._wheel(event)
            return 'break'

    def _tree_horizontal(self, event):
        self._clear_row_hover()
        self.tree.xview_scroll(-int(event.delta / 120) * 3, 'units')
        return 'break'

    def _on_tree_press(self, event):
        self._clear_row_hint()
        if self.tree.identify_region(event.x, event.y) == 'separator':
            return 'break'

    def _on_tree_click(self, event):
        key = self.tree.identify_row(event.y)
        if self.tree.identify_region(event.x, event.y) in ('cell', 'tree') and key:
            self._show_detail(key)

    def _on_select(self, _event=None):
        selected = self.tree.selection()
        if (not self._syncing_selection and self._drawer_open and selected
                and selected[0] in self._row_map and selected[0] != self._selected_key):
            self._show_detail(selected[0])

    def open_detail(self, run_id=None):
        if run_id is None:
            selected = self.tree.selection()
            if selected:
                self._show_detail(selected[0])
            return
        key = 'run:' + str(run_id)
        if key not in self._row_map:
            run = self.app.run_map.get(str(run_id))
            if run is None:
                return
            self._detached_detail = run
        else:
            self._detached_detail = None
            if self.tree.exists(key):
                self.tree.selection_set(key)
                self.tree.see(key)
        self._show_detail(key)

    def _show_detail(self, key):
        if key not in self._row_map and not self._detached_detail:
            return
        if self._drawer_open and key == self._selected_key:
            return
        if key in self._row_map:
            self._detached_detail = None
        was_open = self._drawer_open
        self._selected_key = key
        self._drawer_open = True
        self._refresh_detail(force=True)
        self._sync_dock()
        if not was_open:
            self.drawer.open()

    def close_drawer(self, restore_focus=True):
        if not self._drawer_open:
            return
        self._drawer_open = False
        self._detail_signature = None
        self._detached_detail = None
        self._detail = None
        self.drawer.close()
        if restore_focus:
            self.tree.focus_set()

    def _refresh_detail(self, force=False):
        row = self._row_map.get(self._selected_key)
        if row is None:
            target = self._detached_detail
            if not target:
                self.close_drawer(restore_focus=False)
                return
            run = self.app.run_map.get(target.get('id')) or target
            row = {'key': self._selected_key, 'kind': 'run', 'raw': run}
        now = time.time()
        if row.get('kind') == 'session':
            source = next((item for item in (self._live_snapshot or {}).get(
                'sources') or [] if item.get('key') == row.get('agent')), None)
            view = LM.build_view(row['raw'], now)
            detail = AO.build_session_detail(row['raw'], source, view,
                                             self.app.live_service, now)
        else:
            summary = self._summary_for(row['raw'])
            status = row['raw'].get('status')
            previous = self._detail or {}
            source_key = (id(summary), status)
            if (not force and not (summary or {}).get('live')
                    and self._detail_signature is not None
                    and previous.get('run_id') == row['raw'].get('id')
                    and previous.get('_source_key') == source_key):
                return
            timeline = None
            if (summary or {}).get('live'):
                run_id = row['raw'].get('id')
                events = self.app.monitor_service.timeline()
                if events and events[-1].get('run_id') == run_id:
                    timeline = AO.run_timeline(events, run_id=run_id)
            detail = AO.build_run_detail(row['raw'], summary, self.app.store.data,
                                         now, timeline=timeline)
            detail['_source_key'] = source_key
        elapsed = detail.get('elapsed_seconds')
        signature = (detail.get('run_id'), detail.get('status'), detail.get('model'),
                     int(elapsed) if RM.is_number(elapsed) else None,
                     detail.get('started_at'), detail.get('finished'),
                     detail.get('tokens'), detail.get('cost_rows'),
                     _overview_signature(detail.get('metrics')),
                     detail.get('timeline'), detail.get('calls'))
        self._detail = detail
        detail['_signature'] = signature
        if force or signature != self._detail_signature:
            self._detail_signature = signature
            self.drawer.set_detail(detail)
            self._wake_animation()

    def _on_escape(self, _event=None):
        if not self.visible:
            return
        if self._drawer_open:
            self.close_drawer()
            return 'break'
        if self.search_var.get():
            self._clear_search()
            return 'break'

    def _drawer_action(self, name, detail):
        if name == 'copy_id':
            self.clipboard_clear()
            self.clipboard_append(detail.get('display_id') or detail.get('run_id') or '')
            self.app.footer_text.set('已复制任务 ID')
        elif name == 'open_dir' and detail.get('run_id'):
            path = self.app.store.home / 'data/runs' / detail['run_id']
            try:
                os.startfile(str(path))
            except OSError as error:
                messagebox.showerror('无法打开目录', str(error))
        elif name == 'export':
            summary = detail.get('summary')
            if not isinstance(summary, dict):
                return
            path = filedialog.asksaveasfilename(
                title='导出任务总结', defaultextension='.json',
                initialfile=f"runtime-summary-{detail.get('run_id', '')[:8]}.json",
                filetypes=[('JSON', '*.json')])
            if not path:
                return
            try:
                with open(path, 'w', encoding='utf-8') as handle:
                    json.dump(summary, handle, ensure_ascii=False, indent=2)
                self.app.footer_text.set('已导出任务总结：' + path)
            except OSError as error:
                messagebox.showerror('导出失败', str(error))
        elif name == 'calls':
            calls = detail.get('calls') or []
            ToolCallDialog(self.winfo_toplevel(),
                           f"{detail.get('title') or '任务'} · 工具调用记录",
                           calls)
