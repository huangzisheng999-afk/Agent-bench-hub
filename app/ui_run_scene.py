"""Single-Canvas run-task scene (P2b-2b).

Every card, gauge, bar and footer label is a Canvas item.  The scene has no
native child windows, so scrolling it cannot leave half-moved HWND frames
behind.  It reuses the drawing helpers of :mod:`ui_live_scene`.
"""
from __future__ import annotations

import math

import runtime_monitor as RM
from ui_live_scene import LiveScene
from ui_monitor_shared import (PALETTE, fmt_money, fmt_number, fmt_percent,
                               fmt_seconds, _status_text)
from ui_theme import (
    FONT, FONT_NUM, FONT_TIMER, RADIUS_BUTTON, SECTION_HEADER_HEIGHT,
    SPACE_SM, SPACE_MD, TYPE_AUX, TYPE_BADGE, TYPE_CARD,
    TYPE_CONTROL, TYPE_METRIC, text_font_family,
)


class RunScene(LiveScene):
    def __init__(self, parent, app, *, on_stop=None, on_summary=None,
                 on_tool_calls=None):
        super().__init__(parent, app)
        self.on_stop = on_stop
        self.on_summary = on_summary
        self.on_tool_calls = on_tool_calls
        self.view = None
        self._buttons = []
        self._rows = []

    def refresh(self, view):
        self.view = view
        if self._width > 1 and self.winfo_ismapped():
            self._render()

    # ------------------------------------------------------------------ render
    def _render(self):
        self._cancel()
        if self._width <= 1 or not self.view:
            return
        width = self._width
        view = self.view
        self.delete('content')
        self.delete('clock')
        if width != self._photo_width:
            self._photos.clear()
            self._photo_width = width
        self._buttons = []
        self._rows = []
        self._head_hints.clear()
        y = 0
        y = self._head(y, width, view)
        y = self._gauges(y + self._dash_gap(width), width, view)
        y = self._time(y + self._section_gap(width), width, view)
        y = self._tools(y + self._section_gap(width), width, view)
        y = self._distribution(y + self._dash_gap(width), width, view)
        y = self._health(y + self._section_gap(width), width, view)
        self._footer(y + self._section_gap(width), width, view)
        self._check_hint()
        self._snap_next = False
        self.configure(height=max(1, int(round((y + 40) * self._scale))))

    def _pending(self, view):
        return bool(not view.get('live') and view.get('run_id')
                    and view.get('status') in
                    ('queued', 'preparing', 'running', 'validating')
                    and getattr(self.app.runner, 'active', False))

    def _head(self, y, width, view):
        pad = self._card_pad(width)
        run_id = view.get('run_id')
        phase = ('实时' if view.get('live') else
                 '等待数据' if self._pending(view) else
                 '已结束' if run_id else '等待运行')
        raw_agent = view.get('agent')
        agent = (view.get('agent_name') or (raw_agent if isinstance(raw_agent, str)
                 else (raw_agent or {}).get('name'))) if run_id else None
        sources = view.get('sources') or []
        button_y = self._summary_head(
            y, width, agent=agent or '—', model=view.get('model') or '—',
            phase=phase, active=phase == '实时', status=_status_text(view.get('status')),
            title_label='任务', title=view.get('task') or '等待运行',
            metadata=(
                ('运行时长', fmt_seconds(view.get('elapsed_seconds')), None),
                ('任务标识', (run_id or '—')[:8], run_id),
                ('数据源', ' / '.join(sources) if sources else '—', None),
            ), actions=True) - 2

        stop_enabled = bool(getattr(self.app.runner, 'active', False))
        font = self._font('button', FONT, TYPE_CONTROL, 'bold')
        x = pad
        for text, callback, enabled in (
                ('停止本次', self.on_stop, stop_enabled),
                ('打开任务总结', self.on_summary, True)):
            w = self._measure(font, text) + 2 * SPACE_MD
            self._card(x, button_y, w, 30, RADIUS_BUTTON,
                       PALETTE['raised'] if enabled else PALETTE['chip'],
                       PALETTE['border'], shadow=False, matte=PALETTE['panel'])
            self._text(x + w / 2, button_y + 15, text, font,
                       PALETTE['text'] if enabled else PALETTE['faint'], anchor='center')
            if enabled and callable(callback):
                self._buttons.append((x, button_y, x + w, button_y + 30, callback))
            x += w + SPACE_SM
        note_font = self._font('sync', FONT, TYPE_AUX)
        self._text(width - pad, button_y + 15,
                   self._fit(note_font, '被动观测 · 不改变 Agent 请求',
                             width - pad - x - SPACE_MD),
                   note_font, PALETTE['faint'], anchor='e')
        return button_y + 42

    def _time(self, y, width, view):
        heading_h, card_h, gap = SECTION_HEADER_HEIGHT, 218, self._grid_gap(width)
        if width >= 700:
            card_w = (width - 2 * gap) / 3
            positions = [(index * (card_w + gap), y + heading_h, card_w)
                         for index in range(3)]
            height = heading_h + card_h
        elif width >= 520:
            # Two cards side by side, the third one full width underneath.
            # Below 760px three columns make the donut labels collide; the
            # full-width row keeps the ring and its captions readable.
            card_w = (width - gap) / 2
            positions = [
                (0, y + heading_h, card_w),
                (card_w + gap, y + heading_h, card_w),
                (0, y + heading_h + card_h + gap, width),
            ]
            height = heading_h + 2 * card_h + gap
        else:
            positions = [(0, y + heading_h + index * (card_h + gap), width)
                         for index in range(3)]
            height = heading_h + 3 * card_h + 2 * gap
        self._heading(y, '时间效率', '真实事件区间 · 并发等待按并集计算')
        for x, cy, w in positions:
            self._card(x, cy, w, card_h)
        x, cy, w = positions[0]
        first = view.get('first_response') or {}
        pending = self._pending(view)
        if not view.get('run_id'):
            value, badge = '—', '等待运行'
            note = '开始任务后显示 Agent 首个有效事件；不含模型首个 Token'
        elif pending and not first:
            value, badge = '等待', '等待数据'
            note = '运行已开始，等待首个有效事件或实时区间'
        elif RM.is_number(first.get('seconds')):
            value = RM.latency_text(first.get('seconds'))
            badge, note = '实测', '已排除模型首个 Token 与思考增量'
        elif view.get('live'):
            value, badge = '等待', '计时中'
            note = '尚未收到 Agent 文本或工具调用；思考增量不计入'
        else:
            value, badge = '—', '不可用'
            note = '历史记录未保存 Agent 首个有效事件时刻'
        pad = self._card_pad(width)
        title_font = self._font('card-title', FONT, TYPE_CARD, 'bold')
        note_font = self._font('card-note', FONT, TYPE_AUX)
        self._text(x + pad, cy + 15, '首次响应延迟', title_font)
        self._text(x + pad, cy + 36,
                   self._fit(note_font, 'CLI 启动 → Agent 首个有效事件', w - 2 * pad),
                   note_font, PALETTE['faint'])
        self._text(x + pad, cy + 61, value,
                   self._font('t-value', FONT_NUM, TYPE_METRIC, 'bold'))
        badge_font = self._font('badge', FONT, TYPE_BADGE, 'bold')
        self._pill(x + pad, cy + 113, badge, badge_font, PALETTE['raised'],
                   PALETTE['raised'], PALETTE['muted'], height=20,
                   padding=2 * SPACE_SM)
        self._text(x + pad, cy + 145, self._fit(note_font, note, w - 2 * pad),
                   note_font, PALETTE['faint'])
        time_data = view.get('time') or {}
        for index, (title, key, ratio_key, sec_key, color) in enumerate((
                ('模型等待占比', 'model', 'model_wait_ratio', 'model_wait_seconds',
                 PALETTE['gauge_primary']),
                ('工具执行占比', 'tool', 'tool_ratio', 'tool_seconds',
                 PALETTE['gauge_secondary']))):
            x, cy, w = positions[index + 1]
            ratio = time_data.get(ratio_key)
            if ratio is None:
                ratio = time_data.get(f'{key}_ratio')
            available = bool(time_data.get(f'{key}_available')) and RM.is_number(ratio)
            seconds = time_data.get(sec_key)
            if seconds is None:
                seconds = time_data.get(f'{key}_seconds')
            detail = (f'{fmt_seconds(seconds)} / '
                      f'{fmt_seconds(time_data.get("elapsed_seconds"))}'
                      if available else '区间不可用')
            self._text(x + pad, cy + 15, title, title_font)
            self._text(x + pad, cy + 36, '并发区间并集 · 实际计时',
                       note_font, PALETTE['faint'])
            size = int(max(92, min(128, w - 64, card_h - 78)))
            ring = self._dial(f'run.time.{key}', size, 'ring', color, 1.0)
            ring.set_value((ratio / 100.0) if available else None, available)
            if self._snap_next:
                ring.snap()
            ring.attach(x + (w - size) / 2, cy + 55,
                        value_text=(fmt_percent(ratio) if available
                                    else '不可用'),
                        unit='', status='')
            self._text(x + w / 2, cy + 55 + size + 6,
                       self._fit(note_font, detail,
                            max(60, w - 32)),
                       note_font, PALETTE['faint'],
                       anchor='center')
        return y + height

    def _gauges(self, y, width, view):
        heading_h, card_h, gap = SECTION_HEADER_HEIGHT, 380, self._dash_gap(width)
        cols = 2 if width >= 700 else 1
        rows = math.ceil(2 / cols)
        height = heading_h + rows * card_h + (rows - 1) * gap
        self._heading(y, 'Token 与成本速度',
                      '模型输出速度 · 首 Token 之后 ÷ 本次生成；费用按实际用量')
        card_w = max(120, (width - (cols - 1) * gap) / cols)
        pad = self._card_pad(width)
        positions = []
        for index in range(2):
            row, col = divmod(index, cols)
            x = col * (card_w + gap)
            cy = y + heading_h + row * (card_h + gap)
            positions.append((x, cy, card_w))
            self._card(x, cy, card_w, card_h)
        speed = view.get('speed') or {}
        cost = view.get('cost') or {}
        rate = cost.get('rate') or {}
        primary = cost.get('primary') or {}
        token_value = speed.get('tokens_per_second')
        token_available = bool(token_value is not None and speed.get('available'))
        token_scale = RM.gauge_range(speed.get('peak'), default=100,
                                     minimum=10)['max']
        cost_value = rate.get('usd_per_minute')
        cost_available = bool(rate.get('available') and cost_value is not None)
        series_values = [item[1] for item in (cost.get('series') or [])
                         if isinstance(item, (list, tuple)) and len(item) > 1
                         and RM.is_number(item[1])]
        cost_peak = (max(series_values + ([cost_value]
                                          if RM.is_number(cost_value) else []))
                     if series_values or RM.is_number(cost_value) else None)
        cost_scale = RM.gauge_range(cost_peak, default=0.10,
                                    minimum=0.01)['max']
        size = int(max(150, min(card_h - 118, card_w - 44, 262)))
        specs = (
            ('模型输出速度', '首 Token 之后 · 本次生成',
             token_value, token_scale, 'token/s', token_available,
             ('估算' if speed.get('estimated') else '实测')
             if token_available else '—',
             (('请求均值', fmt_number(speed.get('measured'), 1), 'text'),
              ('峰值', fmt_number(speed.get('peak'), 1), 'muted'),
              ('口径', '生成长度', 'muted')),
             speed.get('series') or [], PALETTE['accent'],
             '实测' if token_available else
             ('会话已结束' if not view.get('live') else '等待输出')),
            ('成本消耗速度', 'USD/min · 最终用量校正',
             cost_value, cost_scale, 'USD/min', cost_available,
             ('估算' if rate.get('estimated') else '实测')
             if cost_available else '—',
             ((primary.get('label') or '费用',
               fmt_money(primary.get('amount')), 'text'),
              ('口径', '估算' if rate.get('estimated') else '实测', 'muted'),
              ('窗口', '60 秒', 'muted')),
             cost.get('series') or [], PALETTE['gauge_cost'],
             '暂无费用数据' if not cost_available else
             ('估算' if rate.get('estimated') else '实测')),
        )
        for index, (title, subtitle, value, scale, unit, available, badge,
                    stats, points, color, status) in enumerate(specs):
            x, cy, w = positions[index]
            self._text(x + pad, cy + 15, title,
                       self._font('card-title', FONT, TYPE_CARD, 'bold'))
            self._text(x + pad, cy + 36,
                       self._fit(self._font('card-note', FONT, TYPE_AUX), subtitle,
                            max(40, w - 120)),
                       self._font('card-note', FONT, TYPE_AUX), PALETTE['faint'])
            self._badge(x + w - pad, cy + 22, badge,
                        'warning' if badge == '估算' else 'muted')
            dial = self._dial(f'run.speed.{index}', size, 'dial', color, scale)
            places = 1 if index == 0 else 4
            dial.set_value(value if available else None, available)
            if self._snap_next:
                dial.snap()
            dial.attach(x + (w - size) / 2, cy + 54,
                        value_text=(fmt_number(value, places)
                                    if available else '—'),
                        unit=unit, status=status,
                        labels=[(step / 4.0,
                                 RM.tick_text(scale * step / 4.0, scale / 4.0))
                                for step in range(5)])
            self._trend(x + pad, cy + 302, w - 2 * pad, 12, points,
                        PALETTE['accent_soft'])
            self._stat_row(x + pad, cy + card_h - 50, w - 2 * pad, stats)
        return y + height

    def _tools(self, y, width, view):
        tools = view.get('tools') or {}
        total = tools.get('total') or 0
        unknown = tools.get('no_effect_unknown') or 0
        specs = (
            ('工具成功率', fmt_percent(tools.get('success_rate')),
             f"{tools.get('success') or 0} / {total} 次",
             'success' if tools.get('success') else 'muted'),
            ('工具失败率', fmt_percent(tools.get('failure_rate')),
             f"{tools.get('failed') or 0} / {total} 次",
             'error' if tools.get('failed') else 'muted'),
            ('工具重复率', fmt_percent(tools.get('repeat_rate')),
             f"{tools.get('repeat_count') or 0} / {total} 次",
             'warning' if tools.get('repeat_count') else 'muted'),
            ('工具无效率', fmt_percent(tools.get('no_effect_rate')),
             f"{tools.get('no_effect_count') or 0} / {total} 次"
             + (f" · {unknown} 次不可判定" if unknown else ''),
             'warning' if tools.get('no_effect_count') else 'muted'),
            ('工具超时率', fmt_percent(tools.get('timeout_rate')),
             f"{tools.get('timeout_count') or 0} / {total} 次",
             'error' if tools.get('timeout_count') else 'muted'),
        )
        cols = (5 if width >= 1060 else 3 if width >= 700 else
                2 if width >= 400 else 1)
        self._heading(y, '工具调用', '五个比率 · 点击下方类型查看真实调用')
        cards = [{'title': title, 'value': value, 'note': note, 'tone': tone,
                  'kind': 'percent'} for title, value, note, tone in specs]
        return self._card_grid(y, width, cards, cols, 116)

    def _distribution(self, y, width, view):
        tools = view.get('tools') or {}
        raw = tools.get('by_category') or []
        rows = raw or [
            {'key': 'terminal', 'label': 'Terminal / CLI', 'count': 0},
            {'key': 'browser', 'label': 'Browser', 'count': 0},
            {'key': 'mcp', 'label': 'MCP', 'count': 0},
            {'key': 'filesystem', 'label': 'Filesystem', 'count': 0},
            {'key': 'github', 'label': 'GitHub', 'count': 0},
            {'key': 'other', 'label': '其他工具', 'count': 0},
        ]
        row_h = 32
        card_y = y + 36
        total = tools.get('total') or sum(row.get('count') or 0 for row in rows)
        card_h = 26 + len(rows) * row_h + (16 if not total else 0)
        self._heading(y, '工具依赖分布')
        self._card(0, card_y, width, card_h)
        for index, row in enumerate(rows):
            ry = card_y + 14 + index * row_h
            key = row.get('key') or ''
            label = row.get('label') or key
            count = row.get('count') or 0
            ratio = row.get('ratio')
            self._text(16, ry + 5, label,
                       self._font('dist-label', text_font_family(label), TYPE_AUX, 'bold'))
            self._text(width * 0.62, ry + 5, fmt_number(count),
                       self._font('dist-count', FONT_NUM, TYPE_AUX, 'bold'),
                       PALETTE['muted'], anchor='ne')
            bx0, bx1 = width * 0.68, width - 80
            self._bar(bx0, ry + 11, max(20, bx1 - bx0), 8, PALETTE['grid'])
            if RM.is_number(ratio):
                # by_category.ratio is a percentage (0-100), the same unit the
                # live panel receives; treating it as a fraction drew every bar
                # at full width and printed "2000.0%".
                fill_w = max(0.0, min(1.0, ratio / 100.0)) * (bx1 - bx0)
                if fill_w > 0:
                    self._bar(bx0, ry + 11, fill_w, 8, PALETTE['accent'])
            self._text(width - 16, ry + 5,
                       fmt_percent(ratio) if RM.is_number(ratio) else '—',
                       self._font('dist-ratio', FONT, TYPE_AUX), PALETTE['faint'],
                       anchor='ne')
            if index:
                self.create_line(14, ry - 4, width - 14, ry - 4,
                                 fill=PALETTE['grid'], tags='content')
            self._rows.append((0, ry, width, ry + row_h, key))
        if not total:
            self._text(16, card_y + card_h - 18, '暂无工具调用',
                       self._font('dist-empty', FONT, TYPE_AUX), PALETTE['faint'])
        return card_y + card_h

    def _health(self, y, width, view):
        health = view.get('health') or {}
        run_id = view.get('run_id')
        pending = self._pending(view)
        if not run_id:
            timer = ('—', '等待运行；开始任务后实时计时', 'text')
        elif pending and health.get('no_progress_seconds') is None:
            timer = ('—', '运行已开始，等待实时监控事件', 'text')
        else:
            since = health.get('no_progress_seconds')
            timer = (fmt_seconds(since) if RM.is_number(since) else '—',
                     f"最近进展：{health.get('last_progress_reason') or '运行开始'}",
                     'warning' if RM.is_number(since) and since >= 120 else 'text')
        loop_state = health.get('loop_state') or 'unknown'
        loop_text = {'normal': '正常', 'suspected': '疑似',
                     'high': '高风险'}.get(loop_state, '等待数据')
        loop_tone = {'normal': 'success', 'suspected': 'warning',
                     'high': 'error'}.get(loop_state, 'muted')
        evidence = health.get('loop_evidence') or health.get('evidence') or {}
        loop_note = health.get('loop_reason') or (
            f"窗口 {evidence.get('window_calls', 0)} 次 · 最大重复 {evidence.get('max_repeats', 0)} 次"
            if evidence else '未发现重复模式')
        specs = (
            ('无进展时长', timer[0], timer[1], timer[2]),
            ('异常次数', '—' if health.get('anomalies') is None
             else fmt_number(health.get('anomalies')),
             '历史记录未保存' if health.get('anomalies') is None else '异常事件',
             'error'),
            ('停滞次数', '—' if health.get('stalls') is None
             else fmt_number(health.get('stalls')),
             '历史记录未保存' if health.get('stalls') is None else '无进展判定',
             'warning'),
            ('恢复次数', '—' if health.get('recoveries') is None
             else fmt_number(health.get('recoveries')),
             '历史记录未保存' if health.get('recoveries') is None else '恢复事件',
             'success'),
            ('中断次数', '—' if health.get('interruptions') is None
             else fmt_number(health.get('interruptions')),
             '历史记录未保存' if health.get('interruptions') is None else '中断事件',
             'warning'),
            ('执行错误率', fmt_percent(health.get('error_rate')),
             f"{health.get('errors') or 0} / "
             f"{health.get('execution_events') or 0} 次执行事件", 'error'),
            ('循环怀疑', loop_text, loop_note, loop_tone),
        )
        cols = (4 if width >= 1080 else 3 if width >= 700 else
                2 if width >= 400 else 1)
        self._heading(y, '运行健康')
        cards = [{'title': title, 'value': value, 'note': note, 'tone': tone,
                  'kind': 'loop' if index == len(specs) - 1 else 'count'}
                 for index, (title, value, note, tone) in enumerate(specs)]
        return self._card_grid(y, width, cards, cols, 136)

    def _footer(self, y, width, view):
        sources = view.get('sources') or []
        text = ('数据源：' + ' · '.join(sources)) if sources else '数据源：暂无'
        font = self._font('footer', FONT, TYPE_AUX)
        self._text(0, y, self._fit(font, text, max(80, width - 170)), font,
                   PALETTE['faint'])
        self.delete('clock')
        self._clock_y = y
        self._clock = self.create_text(
            width, y, text=self._clock_text(), anchor='ne',
            fill=PALETTE['faint'], font=self._font('clock', FONT_TIMER, TYPE_AUX),
            tags='clock')

    def _click(self, event):
        x = self.canvasx(event.x) / self._scale
        y = self.canvasy(event.y) / self._scale
        for x0, y0, x1, y1, callback in self._buttons:
            if x0 <= x <= x1 and y0 <= y <= y1 and callable(callback):
                callback()
                return
        for x0, y0, x1, y1, key in self._rows:
            if x0 <= x <= x1 and y0 <= y <= y1:
                if callable(self.on_tool_calls):
                    self.on_tool_calls(key)
                return
