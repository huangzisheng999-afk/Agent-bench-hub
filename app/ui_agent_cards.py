"""Independent per-Agent configuration & live-runtime cards for 模型与 Agent.

Every card renders its own resolved ``bench_core.resolve_agent_model_state``
snapshot: when the Agent/CLI is running, it displays the real-time active
model and live runtime parameters (context usage, max output, reasoning/thinking,
sampling/execution parameters, TPS and PID); when the Agent/CLI is not running,
it falls back strictly to that Agent's default configured model and parameters.

Rendering contract (keeps resizing and scrolling smooth):

* the whole card — logo, pills, label/value table, footer placement — is drawn
  on **one** canvas; only the two footer buttons are native child widgets;
* the card is a normal grid cell: width comes from the responsive track, height
  from the wrapped text, and nothing is ever scaled or stretched;
* values wrap through the canvas ``width`` option recomputed from the real card
  width, so text never clips or overlaps a neighbouring column;
* redraws are skipped when the displayed field signature has not changed.
"""
from __future__ import annotations

import time
import tkinter as tk

try:
    from PIL import ImageTk
except Exception:  # pragma: no cover - Pillow ships with ui_vector
    ImageTk = None

import agent_branding
from bench_core import AGENT_KINDS, USER_HOME
import presentation as P
from rounded_controls import RoundButton
from ui_precision import surface_photo
from ui_progress import _rounded_rect
import ui_theme as T
from ui_theme import (CARD_SHADOW_DY, FONT, FONT_NUM, RADIUS_CARD,
                      TYPE_BADGE, TYPE_BODY, TYPE_SECTION, make_font,
                      text_font_family, ui_font)
from ui_vector import VectorSurface, blend

CARD_MIN_WIDTH = 280          # narrowest readable card (logical px at 96 dpi)
CARD_MIN_HEIGHT = 388         # stable first paint; content may grow beyond it
CARD_GAP = 8                  # tight gutter keeps 4 x 280px cards at 1440px
CARD_PADDING = 16

UNKNOWN = '未获取'
NOT_SET = '未配置'

#: label / value rows, in display order
ROW_FIELDS = (
    ('model', '当前模型'),
    ('mode', '模型来源'),
    ('provider', 'Provider / 上游'),
    ('protocol', '接口协议'),
    ('context', '上下文窗口'),
    ('output', '最大输出 Token'),
    ('effort', '推理 / 思考'),
    ('params', '运行参数'),
    ('telemetry', '实时状态'),
    ('rules', '规则与能力'),
    ('source', '配置来源'),
    ('captured', '更新时间'),
)

CAPABILITY_NAMES = (
    ('tools', '工具'),
    ('reasoning', '推理'),
    ('structured_output', '结构化'),
)

THINKING_NAMES = {
    'adaptive': '自适应思考',
    'always': '始终开启',
    'enabled': '已开启',
    'disabled': '已关闭',
}

PARAM_LABELS = (
    ('temperature', 'temp'),
    ('top_p', 'top_p'),
    ('service_tier', 'tier'),
    ('speed', 'speed'),
    ('sandbox', 'sandbox'),
    ('approval', 'approval'),
    ('collaboration_mode', 'mode'),
    ('agent_mode', 'agent'),
    ('auto_exec', 'exec'),
    ('channel', 'channel'),
    ('local_models', '本地模型数'),
)

HOVER_MS = 170
HOVER_STEPS = 4


def card_columns(width, count, scale=1.0, minimum=CARD_MIN_WIDTH, gap=CARD_GAP):
    """Column count for the available content width; the page is never scaled."""
    if width <= 1 or count <= 0:
        return 1
    minimum = max(1, int(minimum * scale))
    gap = max(1, int(gap * scale))
    return max(1, min(int(count), 4, int((width + gap) // (minimum + gap))))


def _text(value, fallback=NOT_SET):
    if value is None:
        return fallback
    text = str(value).strip()
    return text or fallback


def _tokens(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return NOT_SET
    if value <= 0:
        return NOT_SET
    return f'{int(value):,}'


_CTX_SOURCE_SHORT = {
    'log': '日志',
    'runtime': '运行态',
    'config': '配置',
    'env': '环境变量',
    'error_limit': '报错提取',
    'probed': '实测',
    'user_override': '手动校准',
    'endpoint': '目录',
    'compaction': '压缩观测',
    'derived_ratio': '占比反推',
}


def _context_text(data):
    win = data.get('context_window')
    src = _CTX_SOURCE_SHORT.get(str(data.get('context_window_source') or '').strip(), '')
    base = _tokens(win)
    if base != NOT_SET and src:
        base = f'{base} ({src})'
    if not data.get('runtime_active'):
        return base
    ratio = data.get('context_ratio')
    used = data.get('last_input_tokens')
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and ratio >= 0:
        pct = f'{ratio * 100:.1f}%'
        if base != NOT_SET:
            return f'{base} · 已用 {pct}'
        return f'已用 {pct}'
    if isinstance(used, (int, float)) and used > 0:
        if base != NOT_SET:
            return f'{base} · 已用 {int(used):,}'
        return f'已用 {int(used):,}'
    return base


def _effort_text(data):
    parts = []
    effort = data.get('reasoning_effort')
    if effort:
        parts.append(P.reasoning_name(effort))
    thinking = data.get('thinking_mode')
    if thinking:
        label = THINKING_NAMES.get(str(thinking).lower(), str(thinking))
        if label not in ' '.join(parts):
            parts.append(label)
    return ' · '.join(parts) if parts else NOT_SET


def _params_text(data):
    raw = data.get('runtime_params')
    if not isinstance(raw, dict) or not raw:
        return '标准默认'
    parts = []
    for key, label in PARAM_LABELS:
        val = raw.get(key)
        if val is None or val == '':
            continue
        if isinstance(val, float):
            parts.append(f'{label} {val:g}')
        else:
            parts.append(f'{label} {val}')
    return ' · '.join(parts) if parts else '标准默认'


def _telemetry_text(data):
    if not data.get('runtime_active'):
        return '进程未运行 · 显示默认模型'
    parts = []
    tps = data.get('live_tps')
    if isinstance(tps, (int, float)) and tps > 0:
        parts.append(f'{tps:.1f} tok/s')
    sessions = data.get('live_sessions') or 0
    if sessions > 0:
        parts.append(f'{int(sessions)} 活跃会话')
    pid = data.get('live_pid')
    if pid:
        parts.append(f'PID {pid}')
    if not parts:
        return _text(data.get('live_status_text'), '进程在线')
    return ' · '.join(parts)


def _rules_and_caps(data):
    pieces = []
    skills = data.get('skills')
    if isinstance(skills, (list, tuple)) and skills:
        total = len(skills)
        present = sum(1 for item in skills if isinstance(item, dict) and item.get('present'))
        pieces.append(f'{present}/{total} 技能')
    caps = data.get('capabilities')
    if isinstance(caps, dict) and caps:
        labels = []
        for key, label in CAPABILITY_NAMES:
            item = caps.get(key)
            if item is None:
                continue
            supported = item.get('supported', True) if isinstance(item, dict) else bool(item)
            if supported:
                labels.append(label)
        if labels:
            pieces.append('/'.join(labels))
    return ' · '.join(pieces) if pieces else UNKNOWN


def _short_path(value):
    if not value:
        return NOT_SET
    text = str(value).replace('\\', '/')
    home = str(USER_HOME).replace('\\', '/')
    if home and text.lower().startswith(home.lower()):
        text = '~' + text[len(home):]
    return text.replace('/', '\\')


def _captured(data):
    live_ts = data.get('live_updated_at')
    if data.get('runtime_active') and isinstance(live_ts, (int, float)) and live_ts > 0:
        return time.strftime('%H:%M:%S', time.localtime(live_ts)) + ' (实时)'
    value = data.get('captured_at')
    if not value:
        return UNKNOWN
    text = str(value)
    if 'T' in text and len(text) >= 19:
        return text[5:10] + ' ' + text[11:19]
    return text


def _runtime_pill(data, loading, *, has_snapshot=False):
    if loading and not has_snapshot:
        return ('读取中', T.CHIP_INFO_BG, T.MUTED)
    if not data:
        return (UNKNOWN, T.CHIP_WARNING_BG, T.APP_WARNING)
    state = data.get('runtime_state') or ('running' if data.get('runtime_active') else 'stopped')
    if state == 'running':
        return ('● 运行中', T.CHIP_SUCCESS_BG, T.SUCCESS_TEXT)
    if state == 'idle_process':
        return ('● 在线', T.CHIP_INFO_BG, T.PRIMARY_STRONG)
    return ('未运行', T.CHIP_INFO_BG, T.MUTED)


def _model_source_pill(data, loading, *, has_snapshot=False):
    if loading and not has_snapshot:
        return ('同步中', T.CHIP_INFO_BG, T.MUTED)
    if loading and has_snapshot:
        return ('刷新中…', T.CHIP_INFO_BG, T.PRIMARY_STRONG)
    if not data:
        return (UNKNOWN, T.CHIP_WARNING_BG, T.APP_WARNING)
    if data.get('model_source') == 'live':
        return ('实时模型', T.CHIP_SUCCESS_BG, T.PRIMARY_STRONG)
    return ('默认模型', T.CHIP_INFO_BG, T.MUTED)


def _install_state(data, loading, *, has_snapshot=False):
    if loading and not has_snapshot:
        return ('读取中', T.CHIP_INFO_BG, T.MUTED)
    if not data:
        return (UNKNOWN, T.CHIP_WARNING_BG, T.APP_WARNING)
    if data.get('installed'):
        return ('已安装', T.CHIP_SUCCESS_BG, T.SUCCESS_TEXT)
    return ('未找到 CLI', T.CHIP_ERROR_BG, T.ERROR_TEXT)


def _ready_state(data, loading, *, has_snapshot=False):
    if loading and not has_snapshot:
        return ('读取中', T.CHIP_INFO_BG, T.MUTED)
    if not data:
        return (UNKNOWN, T.CHIP_WARNING_BG, T.APP_WARNING)
    if not data.get('installed'):
        return ('不可用', T.CHIP_ERROR_BG, T.ERROR_TEXT)
    if data.get('active_model') or data.get('request_model'):
        return ('可用', T.CHIP_SUCCESS_BG, T.SUCCESS_TEXT)
    return ('待配置模型', T.CHIP_WARNING_BG, T.APP_WARNING)


class AgentConfigCard(tk.Canvas):
    """One Agent/CLI: identity, live/default status, and full model parameter table."""

    def __init__(self, parent, agent, *, on_refresh=None, on_open_dir=None,
                 scale=1.0):
        self.agent = agent
        self._scale = max(1.0, float(scale))
        self._on_refresh = on_refresh
        self._on_open_dir = on_open_dir
        self._snapshot = {}
        self._loading = False
        self._hover = False
        self._render_sig = None
        self._size = (int(170 * self._scale),
                      int(CARD_MIN_HEIGHT * self._scale))
        self._render_after = None
        self._fade_after = None
        self._bg_key = None
        self._border_color = T.CARD_BORDER
        self._photo = None
        self._logo_key = None
        self._logo_photo = None
        self._pill_photos = []
        self._width_stamp = 0.0
        self._last_width_ts = 0.0
        self._width_streak = 0
        self._content_epoch = 0
        self._content_key = None
        self._quality_after = None
        self.values = {key: UNKNOWN for key, _ in ROW_FIELDS}
        self.install_text = UNKNOWN
        self.ready_text = UNKNOWN
        self.runtime_text = UNKNOWN
        self.source_mode_text = UNKNOWN
        self.pills_right = 0
        self.content_bottom = 0
        self._fonts = {
            'name': make_font(family=text_font_family(P.agent_name(self.agent)),
                              size=TYPE_SECTION, weight='bold'),
            'body': make_font(family=FONT, size=TYPE_BODY),
            'value': make_font(family=FONT, size=TYPE_BODY, weight='bold'),
            'value_latin': make_font(family=FONT_NUM, size=TYPE_BODY, weight='bold'),
            'pill': make_font(family=FONT, size=TYPE_BADGE, weight='bold'),
        }
        self._line = self._fonts['body'].metrics('linespace')
        self._label_width = max(self._fonts['body'].measure(label)
                                for _, label in ROW_FIELDS)
        super().__init__(parent, bg=T.BG, highlightthickness=0, borderwidth=0,
                         width=self._size[0], height=self._size[1],
                         takefocus=0)
        self._surface = VectorSurface(self, T.BG, ss=2, ss_min=1)
        self._refresh_btn = RoundButton(self, text='重新读取', surface=T.SURFACE,
                                        command=self._refresh)
        self._dir_btn = RoundButton(self, text='配置目录', surface=T.SURFACE,
                                    command=self._open_dir)
        self._refresh_win = self.create_window(0, 0, window=self._refresh_btn,
                                               anchor='nw')
        self._dir_win = self.create_window(0, 0, window=self._dir_btn,
                                           anchor='ne')
        self.bind('<Configure>', self._on_configure)
        self.bind('<Enter>', lambda _: self._set_hover(True))
        self.bind('<Leave>', lambda _: self._set_hover(False))
        self.bind('<Destroy>', lambda _: self._on_destroy())
        self._render()

    # ------------------------------------------------------------------ data
    def _refresh(self):
        if callable(self._on_refresh):
            self._on_refresh(self.agent)

    def _open_dir(self):
        if callable(self._on_open_dir):
            self._on_open_dir(self.agent)

    def set_actions_enabled(self, enabled):
        self._actions_enabled = bool(enabled)
        state = 'normal' if (self._actions_enabled and not self._loading) else 'disabled'
        self._refresh_btn.configure(state=state)
        self._dir_btn.configure(state='normal' if self._actions_enabled else 'disabled')

    def set_loading(self, loading=True):
        self._loading = bool(loading)
        actions_ok = getattr(self, '_actions_enabled', True)
        try:
            self._refresh_btn.configure(
                text='刷新中…' if self._loading else '重新读取',
                state='disabled' if (self._loading or not actions_ok) else 'normal',
            )
        except tk.TclError:
            pass
        self._render_sig = None
        self._content_epoch += 1
        self._border_color = self._rest_border_color()
        self._bg_key = None
        self._schedule_render()

    def update_snapshot(self, snapshot, loading=False):
        data = dict(snapshot or {})
        vals = self._field_values(data)
        sig = (
            bool(loading),
            bool(data),
            bool(data.get('installed')),
            bool(data.get('runtime_active')),
            data.get('runtime_state'),
            data.get('model_source'),
            data.get('cli_version'),
            data.get('kind'),
            tuple(vals.items()),
        )
        self._snapshot = data
        self._loading = bool(loading)
        actions_ok = getattr(self, '_actions_enabled', True)
        try:
            self._refresh_btn.configure(
                text='刷新中…' if self._loading else '重新读取',
                state='disabled' if (self._loading or not actions_ok) else 'normal',
            )
        except tk.TclError:
            pass
        if sig == self._render_sig:
            return
        self._render_sig = sig
        self._content_epoch += 1
        self._border_color = self._rest_border_color()
        self._bg_key = None
        self._schedule_render()

    def _rest_border_color(self):
        if self._hover or (self._loading and self._snapshot):
            return blend(T.CARD_BORDER, T.PRIMARY_STRONG, 0.50)
        if self._snapshot.get('runtime_active'):
            return blend(T.CARD_BORDER, T.PRIMARY_STRONG, 0.36)
        return T.CARD_BORDER

    def _field_values(self, data):
        if not data:
            return {key: UNKNOWN for key, _ in ROW_FIELDS}
        active = data.get('active_model') or data.get('request_model')
        default = data.get('default_model') or ''
        if active:
            model_txt = P.model_name(active)
            if (data.get('model_source') == 'live' and default
                    and str(default).strip().lower() != str(active).strip().lower()):
                model_txt = f'{model_txt}\n(默认 {P.model_name(default)})'
        else:
            model_txt = NOT_SET
        return {
            'model': model_txt,
            'mode': _text(data.get('runtime_status_text'), '未运行 · 默认模型'),
            'provider': _text(data.get('provider')),
            'protocol': _text(data.get('protocol')),
            'context': _context_text(data),
            'output': _tokens(data.get('max_output_tokens')),
            'effort': _effort_text(data),
            'params': _params_text(data),
            'telemetry': _telemetry_text(data),
            'rules': _rules_and_caps(data),
            'source': _short_path(data.get('config_source')),
            'captured': _captured(data),
        }

    # -------------------------------------------------------------- lifecycle
    def _on_destroy(self):
        self._cancel_render()
        self._cancel_fade()
        self._cancel_quality()
        try:
            self._surface.destroy()
        except Exception:
            pass

    def _cancel_quality(self):
        if self._quality_after is not None:
            try:
                self.after_cancel(self._quality_after)
            except tk.TclError:
                pass
            self._quality_after = None

    def _cancel_render(self):
        if self._render_after is not None:
            try:
                self.after_cancel(self._render_after)
            except tk.TclError:
                pass
            self._render_after = None

    def _cancel_fade(self):
        if self._fade_after is not None:
            try:
                self.after_cancel(self._fade_after)
            except tk.TclError:
                pass
            self._fade_after = None

    def _on_configure(self, event):
        if event.widget is not self:
            return
        size = (int(event.width), int(event.height))
        if size == self._size:
            return
        prev_w = self._size[0]
        if size[0] != prev_w:
            now_ts = time.monotonic()
            if (prev_w > int(180 * self._scale)
                    and (now_ts - self._last_width_ts) < 0.15):
                self._width_streak += 1
            else:
                self._width_streak = 0
            # Only drop to 1x burst quality during an active multi-event live
            # drag (3+ rapid width steps), keeping initial/tab settles at 2x.
            if self._width_streak >= 2:
                self._width_stamp = now_ts
                self._schedule_quality_settle()
            self._last_width_ts = now_ts
        self._size = size
        if prev_w <= int(180 * self._scale) and size[0] > prev_w:
            self._render()
        else:
            self._schedule_render()

    def _schedule_quality_settle(self):
        self._cancel_quality()
        if self.winfo_exists():
            self._quality_after = self.after(190, self._settle_quality)

    def _settle_quality(self):
        self._quality_after = None
        if not self.winfo_exists():
            return
        self._bg_key = None
        self._render_background()

    def _schedule_render(self):
        if self._render_after is None and self.winfo_exists():
            self._render_after = self.after_idle(self._render)

    # ------------------------------------------------------------- hover tint
    def _set_hover(self, value):
        if bool(value) == self._hover:
            return
        self._hover = bool(value)
        self._fade_border()

    def _fade_border(self):
        target = self._rest_border_color()
        if target == self._border_color:
            return
        self._cancel_fade()
        self._border_color = target
        self._bg_key = None
        self._render_background()

    # ------------------------------------------------------------------ paint
    def _render_background(self):
        width, height = self._size
        if width < 4 or height < 4:
            return
        burst = (self._width_stamp > 0.0
                 and (time.monotonic() - self._width_stamp) < 0.18)
        target = 1 if burst else self._surface.ss_max
        if self._surface.ss != target:
            self._surface.set_ss(target)
            self._bg_key = None
        active = bool(self._snapshot.get('runtime_active'))
        key = (width, height, self._border_color, target, active)
        if key == self._bg_key:
            return
        self._bg_key = key
        self._surface.sync(width, height, T.BG)
        self._surface.set_base(key, self._paint)
        self._surface.present()

    def _paint(self, pen):
        width, height = self._size
        pen.rounded(1, CARD_SHADOW_DY, width - 1, height, RADIUS_CARD + 1,
                    fill=T.CARD_SHADOW)
        pen.rounded(1, 1, width - 1, height - CARD_SHADOW_DY, RADIUS_CARD,
                    fill=T.SURFACE, outline=self._border_color,
                    width=1.4 if self._snapshot.get('runtime_active') else 1.0)

    def _render(self):
        self._render_after = None
        if not self.winfo_exists():
            return
        width, height = self._size
        if width < 4 or height < 4:
            return
        self._render_background()
        pad = int(CARD_PADDING)
        button_h = int(self._refresh_btn.cget('height') or 36)
        content_key = (self._content_epoch, width)
        if content_key == self._content_key and self.content_bottom > 0:
            y = self.content_bottom
            bottom = max(y + 6, height - pad - button_h)
            self.coords(self._refresh_win, pad, bottom)
            self.coords(self._dir_win, width - pad, bottom)
            need = max(int(CARD_MIN_HEIGHT * self._scale),
                       int(y + 6 + button_h + pad))
            if abs(int(self.cget('height')) - need) > 1:
                self.configure(height=need)
            return
        self._content_key = content_key
        self.delete('content')
        self._pill_photos = []
        content = width - 2 * pad
        data = self._snapshot
        self.values = self._field_values(data)

        y = pad
        logo = max(20, int(40 * self._scale))
        logo_key = (self.agent, logo)
        if logo_key != self._logo_key:
            self._logo_key = logo_key
            image = agent_branding.logo_image(self.agent, logo)
            self._logo_photo = None
            if image is not None and ImageTk is not None:
                try:
                    self._logo_photo = ImageTk.PhotoImage(image, master=self)
                except Exception:
                    self._logo_photo = None
        self._photo = self._logo_photo
        if self._photo is not None:
            self.create_image(pad, y, image=self._photo, anchor='nw',
                              tags='content')
        if self._photo is None:
            color = T.AGENT_COLORS.get(self.agent, T.AGENT_FALLBACK)
            _rounded_rect(self, pad, y, pad + logo - 1, y + logo - 1,
                          max(6, round(logo * 0.28)),
                          fill=blend(color, T.WHITE, 0.78), outline='',
                          tags='content')
            self.create_text(pad + logo / 2, y + logo / 2,
                             text=(P.agent_name(self.agent) or '?')[:1].upper(),
                             fill=blend(color, T.AGENT_MONOGRAM_DARK, 0.35),
                             font=ui_font(max(9, round(logo * 0.36)), 'bold'),
                             tags='content')

        text_x = pad + logo + 12
        text_w = max(60, content - logo - 12)
        name_item = self.create_text(text_x, y, text=P.agent_name(self.agent),
                                     anchor='nw', width=text_w,
                                     font=self._fonts['name'], fill=T.INK,
                                     tags='content')
        name_box = self.bbox(name_item) or (text_x, y, text_x, y)
        kind_tag = (data or {}).get('kind') or AGENT_KINDS.get(self.agent, 'CLI')
        ver_raw = _text((data or {}).get('cli_version'), UNKNOWN)
        version = f'{kind_tag} · 版本 {ver_raw}'
        version_item = self.create_text(text_x, name_box[3] + 2, text=version,
                                        anchor='nw', width=text_w,
                                        font=self._fonts['body'], fill=T.MUTED,
                                        tags='content')
        version_box = self.bbox(version_item) or (text_x, name_box[3] + 2,
                                                  text_x, name_box[3] + 2)
        version_bottom = max(version_box[3], name_box[3] + 2 + 2 * self._line)
        y = max(y + logo, version_bottom) + 10

        has_snapshot = bool(data)
        runtime_pill = _runtime_pill(data, self._loading, has_snapshot=has_snapshot)
        source_pill = _model_source_pill(data, self._loading, has_snapshot=has_snapshot)
        install = _install_state(data, self._loading, has_snapshot=has_snapshot)
        ready = _ready_state(data, self._loading, has_snapshot=has_snapshot)
        self.runtime_text = runtime_pill[0]
        self.source_mode_text = source_pill[0]
        self.install_text, self.ready_text = install[0], ready[0]

        pill_x = pad
        pill_h = int(22 * self._scale)
        for pill in (runtime_pill, source_pill, install):
            pw = self._fonts['pill'].measure(pill[0]) + int(20 * self._scale)
            if pill_x > pad and pill_x + pw > width - pad:
                pill_x = pad
                y += pill_h + 6
            pill_x, pill_h = self._pill(pill_x, y, *pill)
            pill_x += 6
        self.pills_right = pill_x - 6

        y += pill_h + 10
        self.create_line(pad, y, width - pad, y, fill=T.BORDER, tags='content')
        y += 9

        is_live_model = (data or {}).get('model_source') == 'live'
        value_wrap = max(int(84 * self._scale), content - self._label_width - 10)
        right_x = width - pad
        for key, label in ROW_FIELDS:
            display_label = ('运行模型' if is_live_model else '默认模型') if key == 'model' else label
            self.create_text(pad, y, text=display_label, anchor='nw',
                             font=self._fonts['body'], fill=T.MUTED,
                             tags='content')
            val = self.values.get(key, UNKNOWN)
            val_font = (self._fonts['value_latin']
                        if text_font_family(val) == FONT_NUM
                        else self._fonts['value'])
            val_fill = (T.PRIMARY_STRONG
                        if (key in ('model', 'mode') and is_live_model)
                        else T.INK)
            value_item = self.create_text(right_x, y, text=val,
                                          anchor='ne', width=value_wrap,
                                          justify='right', font=val_font,
                                          fill=val_fill, tags='content')
            value_box = self.bbox(value_item) or (right_x, y, right_x, y)
            y += max(self._line, value_box[3] - y) + 5

        self.content_bottom = y
        button_h = int(self._refresh_btn.cget('height') or 36)
        bottom = max(y + 6, height - pad - button_h)
        self.coords(self._refresh_win, pad, bottom)
        self.coords(self._dir_win, width - pad, bottom)
        need = max(int(CARD_MIN_HEIGHT * self._scale),
                   int(y + 6 + button_h + pad))
        if abs(int(self.cget('height')) - need) > 1:
            self.configure(height=need)

    def _pill(self, x, y, text, fill, foreground):
        font = self._fonts['pill']
        height = int(22 * self._scale)
        width = font.measure(text) + int(20 * self._scale)
        photo = surface_photo(width, height, height / 2.0, fill,
                              blend(fill, foreground, 0.22), T.SURFACE, None)
        self._pill_photos.append(photo)
        self.create_image(x, y, image=photo, anchor='nw', tags='content')
        self.create_text(x + width / 2, y + height / 2, text=text,
                         fill=foreground, font=font, tags='content')
        return x + width, height
