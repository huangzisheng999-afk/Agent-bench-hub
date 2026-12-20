"""Shared monitor formatting helpers and read-only tool-call dialog.

Extracted from :mod:`ui_monitor` so ``ui_live_scene``, ``ui_run_scene``,
``ui_agent_monitor`` and ``ui_monitor`` share one leaf dependency with zero
circular imports.
"""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk

import presentation as P
import runtime_monitor as RM
from rounded_controls import RoundButton
import ui_theme as T
from ui_theme import (MONITOR, TYPE_AUX, TYPE_CARD, ui_font)
from ui_widgets import SoftScrollbar

PALETTE = MONITOR


def fmt_number(value, places=0):
    if not RM.is_number(value):
        return '—'
    return f'{value:,.{places}f}'


def fmt_money(value, places=4):
    if not RM.is_number(value):
        return '—'
    if abs(value) >= 1:
        return f'${value:,.2f}'
    return f'${value:,.{places}f}'


def fmt_percent(value, places=1):
    if not RM.is_number(value):
        return '—'
    return f'{value:.{places}f}%'


def fmt_seconds(value):
    return RM.duration_text(value)


def model_display(model):
    """Real model identifier, mapped to its display name when registered."""
    raw = str(model or '').strip()
    if not raw or raw == '—':
        return '—'
    return P.MODEL_DISPLAY_NAMES.get(raw, raw)


def _status_tone(name):
    return {'success': 'success', 'failed': 'error', 'cancelled': 'warning',
            'interrupted': 'warning', 'timeout': 'error',
            'running': 'accent', 'preparing': 'warning',
            'queued': 'faint', 'validating': 'warning'}.get(name, 'muted')


def _status_text(name):
    return {'idle': '空闲', 'queued': '排队', 'preparing': '准备中',
            'running': '运行中', 'validating': '校验中', 'completed': '已完成',
            'success': '成功', 'failed': '失败', 'cancelled': '已取消',
            'interrupted': '已中断', 'timeout': '超时', 'tool': '工具执行中',
            'thinking': '模型生成中', 'waiting': '等待输入', 'ended': '会话已结束',
            'offline': '进程未运行', 'error': '最近一次调用失败'}.get(
        name, name or '未知')


def _clock_text(ts):
    try:
        return time.strftime('%H:%M:%S', time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return '—'


def _label(parent, text='', size=TYPE_AUX, weight='normal', color='text', bg=None,
           anchor='w', **kwargs):
    pal = T.MONITOR
    return tk.Label(parent, text=text, bg=bg or pal['panel'],
                    fg=pal.get(color, color), font=ui_font(size, weight),
                    anchor=anchor, justify='left', **kwargs)


class ToolCallDialog(tk.Toplevel):
    def __init__(self, parent, title, calls):
        super().__init__(parent)
        pal = T.MONITOR
        self.title(title)
        self.configure(bg=pal['bg'])
        self.geometry('920x520')
        self.minsize(680, 360)
        frame = tk.Frame(self, bg=pal['bg'])
        frame.pack(fill='both', expand=True, padx=16, pady=16)
        _label(frame, title, TYPE_CARD, 'bold', 'text', pal['bg']).pack(anchor='w')
        _label(frame, '只展示真实工具调用记录，不保存参数正文或结果正文。',
               TYPE_AUX, 'normal', 'faint', pal['bg']).pack(anchor='w', pady=(2, 8))
        table = tk.Frame(frame, bg=pal['panel'])
        table.pack(fill='both', expand=True)
        columns = ('started', 'name', 'category', 'status', 'duration',
                   'repeat', 'no_effect', 'timeout')
        headings = ('开始 (s)', '工具', '类型', '状态', '用时', '重复', '无效率', '超时')
        self.tree = ttk.Treeview(table, columns=columns, show='headings',
                                 selectmode='browse')
        widths = (74, 210, 120, 80, 76, 48, 58, 48)
        for column, heading, width in zip(columns, headings, widths):
            self.tree.heading(column, text=heading)
            self.tree.column(column, width=width, minwidth=40,
                             anchor='w' if column in ('name', 'category') else 'center',
                             stretch=column == 'name')
        self.tree.grid(row=0, column=0, sticky='nsew')
        bar = SoftScrollbar(table, orient='vertical', command=self.tree.yview)
        bar.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=bar.set)
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree.tag_configure('failed', foreground=pal['error'])
        self.tree.tag_configure('running', foreground=pal['muted'])
        for call in calls:
            status = (call.get('status') or 'running')
            self.tree.insert('', 'end', values=(
                f"{call.get('started') or 0:.1f}",
                call.get('name') or '—',
                call.get('category_label') or call.get('category') or '—',
                _status_text(status),
                fmt_seconds(call.get('duration')),
                '是' if call.get('repeat') else '否',
                ('是' if call.get('no_effect') else '否')
                if call.get('no_effect') is not None else '—',
                '是' if call.get('timeout') else '否',
            ), tags=('failed',) if status == 'failed' else ())
        if not calls:
            self.tree.insert('', 'end', values=('—', '该类型暂无真实调用记录',
                                                '', '', '', '', '', ''))
        close = RoundButton(frame, text='关闭', command=self.destroy,
                            surface=pal['bg'])
        close.pack(anchor='e', pady=(10, 0))
        self.transient(parent)
        self.bind('<Escape>', lambda _: self.destroy())
