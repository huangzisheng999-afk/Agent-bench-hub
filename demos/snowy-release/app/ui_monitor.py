"""Runtime Monitor pages: live instruments, run summary, collaboration stub.

The page is deliberately read-only.  It renders the snapshot produced by
``runtime_monitor`` / ``live_monitor`` through single-Canvas scenes
(:mod:`ui_live_scene`, :mod:`ui_run_scene`) and never computes metrics itself.
"""
from __future__ import annotations

import math
import time
import tkinter as tk

import live_monitor as LM
import runtime_monitor as RM
from rounded_controls import RoundButton
from ui_canvas_page import CanvasPage
from ui_cloudy import target_fps as cloud_fps
from ui_live_scene import LiveScene
from ui_monitor_shared import (  # re-exported for compatibility
    PALETTE, ToolCallDialog, _clock_text, _label, _status_text, _status_tone,
    fmt_money, fmt_number, fmt_percent, fmt_seconds, model_display,
)
from ui_rainy import RAIN_FPS
from ui_run_scene import RunScene
from ui_snowy import SNOW_FPS
from ui_source_bar import SourceBar
from ui_theme import (RADIUS_CARD, SOURCE_BAR_HEIGHT, SPACE_MD, snap_scale)
from ui_widgets import RoundedCard


class MonitorPage(tk.Frame):
    DATA_MS = 250
    DATA_LIVE_MS = 500
    ANIM_MS = 33

    def __init__(self, parent, app):
        super().__init__(parent, bg=PALETTE['bg'])
        self.app = app
        self.scale = max(1.0, getattr(app, 'ui_scale', 1.0))
        try:
            # The same DPI resolution as the Canvas scenes: on a 150 % monitor
            # the source rail must grow with its chips, not stay at 100 %.
            self.scale = snap_scale(max(
                self.scale,
                float(self.tk.call('tk', 'scaling')) / (96.0 / 72.0)))
        except (tk.TclError, ValueError):
            self.scale = snap_scale(self.scale)
        self.visible = False
        self._data_after = None
        self._anim_after = None
        self._snapshot = None
        self._last_source_signature = None
        self._source = 'auto'
        self._selected_session_id = None
        self._mode = 'run'
        self._mode_repaint_after = None
        self._source_after = None
        self._live_snapshot_cache = None
        self._live_agent_id = None
        self._live_last = 0.0
        self._build()

    # ------------------------------------------------------------------ build
    def _build(self):
        self._scroll = CanvasPage(self, background=PALETTE['bg'])
        self._scroll.pack(fill='both', expand=True)
        self._page = self._scroll.canvas
        self._build_sources(self._scroll)
        run = RunScene(self._scroll.canvas, self.app,
                       on_stop=self.app.stop,
                       on_summary=self._open_summary,
                       on_tool_calls=self._show_tool_calls)
        self._run_host = run
        self.run_scene = run
        self.live_panel = LiveScene(self._scroll.canvas, self.app,
                                    on_select_session=self._set_session)
        self.live_panel.on_scroll_to = self._scroll_to_scene_y
        # The page container owns the outer gutter; keep one quiet step
        # between the source rail and the first instrument card.
        scene_y = SOURCE_BAR_HEIGHT + SPACE_MD
        self._scroll.add('run', run, y=scene_y)
        self._scroll.add('live', self.live_panel, y=scene_y)
        self._scroll.show('run')
        self._scroll.refresh_bindings()

    def _build_sources(self, page):
        self._source_bar = SourceBar(page.canvas, on_select=self._set_source,
                                     scale=self.scale)
        page.add('source', self._source_bar, y=0)

    # --------------------------------------------------------------- lifecycle
    def start(self):
        self._schedule_data(0)
        self._schedule_anim()

    def stop(self):
        for attribute in ('_data_after', '_anim_after',
                          '_mode_repaint_after', '_source_after'):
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
            self._schedule_data(0 if immediate else self._poll_interval_ms())
            self._schedule_anim()
        else:
            for attr in ('_anim_after', '_data_after'):
                timer = getattr(self, attr, None)
                if timer is not None:
                    try:
                        self.after_cancel(timer)
                    except tk.TclError:
                        pass
                    setattr(self, attr, None)

    def set_window_active(self, active):
        """Suspend polling & weather frame loops while window is minimized."""
        if not self.visible:
            return
        if active:
            if self._data_after is None:
                self._schedule_data(self._poll_interval_ms())
            if self._anim_after is None:
                self._schedule_anim()
        else:
            for attr in ('_anim_after', '_data_after'):
                timer = getattr(self, attr, None)
                if timer is not None:
                    try:
                        self.after_cancel(timer)
                    except tk.TclError:
                        pass
                    setattr(self, attr, None)

    def _poll_interval_ms(self):
        if getattr(self.app.runner, 'active', False) or self._mode == 'run':
            return self.DATA_MS
        return self.DATA_LIVE_MS

    def _schedule_data(self, delay):
        if self._data_after is not None:
            try:
                self.after_cancel(self._data_after)
            except tk.TclError:
                pass
        self._data_after = self.after(delay, self._data_tick)

    def _data_tick(self):
        self._data_after = None
        if getattr(self.app, '_closing', False) or not self.visible:
            return
        try:
            self.refresh(render=True)
        finally:
            if self.visible and not getattr(self.app, '_closing', False):
                self._schedule_data(self._poll_interval_ms())

    def _scroll_to_scene_y(self, logical_y):
        try:
            canvas = self._scroll.canvas
            bbox = canvas.bbox('all')
            if not bbox:
                return
            total_h = max(1.0, float(bbox[3] - bbox[1]))
            target_px = max(0.0, (SOURCE_BAR_HEIGHT + SPACE_MD + float(logical_y)) * self.scale - 12.0)
            canvas.yview_moveto(min(1.0, target_px / total_h))
        except (tk.TclError, AttributeError):
            pass

    def _schedule_anim(self):
        if self._anim_after is None and self.visible:
            is_cloud = self._mode == 'live' and self.live_panel.clouds_animating()
            is_rain = self._mode == 'live' and self.live_panel.rainy_animating()
            is_snow = self._mode == 'live' and self.live_panel.snowy_animating()
            if is_cloud or is_rain or is_snow:
                now = time.monotonic()
                step = 1 / (cloud_fps() if is_cloud else RAIN_FPS if is_rain else SNOW_FPS if is_snow else 60)
                deadline, previous_step = getattr(self, '_cloud_beat', (None, None))
                if deadline is None or step != previous_step:
                    deadline = now
                deadline += step
                if deadline <= now:
                    deadline += (math.floor((now - deadline) / step) + 1) * step
                self._cloud_beat = (deadline, step)
                delay = max(1, round((deadline - now) * 1000))
            else:
                self._cloud_beat = (None, None)
                delay = self.ANIM_MS
            self._anim_after = self.after(delay, self._animation_tick)

    def _animation_tick(self):
        self._anim_after = None
        if not self.visible or getattr(self.app, '_closing', False):
            return
        active = False
        panel = self.live_panel if self._mode == 'live' else self.run_scene
        try:
            active = bool(panel.advance())
        except tk.TclError:
            active = False
        if active:
            self._schedule_anim()
        else:
            self._cloud_beat = (None, None)

    # ------------------------------------------------------------------ render
    def refresh(self, render=True):
        live = self._live_snapshot()
        self._render_sources(live)
        mode, agent = self._resolve_mode(live)
        self._apply_mode(mode)
        if mode == 'live' and agent is not None:
            now = time.monotonic()
            sessions = LM.sessions_for_view(live, self._source, agent)
            prev_sessions = ((self.live_panel.view or {}).get('sessions') or [])
            sessions_changed = (
                [(s.get('id'), s.get('running'), s.get('status_text'), s.get('tps'), s.get('context_ratio'))
                 for s in sessions]
                != [(s.get('id'), s.get('running'), s.get('status_text'), s.get('tps'), s.get('context_ratio'))
                    for s in prev_sessions]
            )
            if (render and (agent.get('id') != self._live_agent_id
                            or sessions_changed
                            or now - self._live_last >= 0.9)):
                if agent.get('id') != self._live_agent_id:
                    self.live_panel.reset_instruments()
                view = LM.build_view(agent)
                if view is not None:
                    view['_stale_error'] = live.get('error') or ''
                    view['_stale_fallback'] = bool(live.get('_stale_fallback'))
                    view['_poll_ms'] = self._poll_interval_ms()
                    view['sessions'] = sessions
                self.live_panel.refresh(view)
                self._show_model(view.get('model') if view else '')
                self._live_agent_id = agent.get('id')
                self._live_last = now
                self._scroll.refresh_bindings()
                self._schedule_anim()
            return
        snapshot = self.app.monitor_snapshot()
        if snapshot is None:
            snapshot = self.app.monitor_service.empty_snapshot()
        self._snapshot = snapshot
        self.run_scene.refresh(snapshot)
        self._show_model(snapshot.get('model'))
        self._scroll.refresh_bindings()
        self._schedule_anim()

    def _show_model(self, model):
        """Mirror the monitored conversation's real model in the top-right chip."""
        if not self.visible:
            return
        topbar = getattr(self.app, 'topbar', None)
        if topbar is not None and hasattr(topbar, 'set_model'):
            topbar.set_model(model_display(model))

    # ------------------------------------------------------------ live source
    def _live_snapshot(self):
        """Fetch latest desktop live snapshot; keep last-known-good on transient errors."""
        service = getattr(self.app, 'live_service', None)
        empty = {'sources': [], 'agents': [], 'events': [], 'totals': {}}
        if service is None:
            return empty
        try:
            snap = service.snapshot()
        except Exception as exc:
            err = type(exc).__name__
            if self._live_snapshot_cache:
                return {**self._live_snapshot_cache, 'error': err, '_stale_fallback': True}
            return {**empty, 'error': err}
        if not isinstance(snap, dict):
            if self._live_snapshot_cache:
                return {**self._live_snapshot_cache, 'error': 'InvalidSnapshot', '_stale_fallback': True}
            return empty
        if snap.get('error') and not snap.get('agents') and self._live_snapshot_cache:
            return {**self._live_snapshot_cache, 'error': snap.get('error'), '_stale_fallback': True}
        if snap.get('agents') or snap.get('sources'):
            self._live_snapshot_cache = snap
        return snap

    def _resolve_mode(self, live):
        try:
            active = self.app.active_run()
        except Exception:
            active = None
        running = bool(getattr(self.app.runner, 'active', False)) and active is not None
        if self._source == 'run':
            return ('run', None)
        if self._source not in ('auto', '', None):
            agent = LM.select_agent(live, self._source, session_id=self._selected_session_id)
            return ('live', agent) if agent else ('run', None)
        if running:
            return ('run', None)
        agent = LM.select_agent(live, 'auto', session_id=self._selected_session_id)
        return ('live', agent) if agent else ('run', None)

    def _apply_mode(self, mode):
        if mode == self._mode:
            return
        self._mode = mode
        reveal = getattr(self.app, '_page_reveal', None)
        animated = False
        can_reveal = (
            reveal is not None
            and not getattr(reveal, 'active', False)
            and self.visible
            and self.winfo_ismapped()
            and not getattr(self.app, 'smoke', False)
            and getattr(self.app, '_window_mapped', True)
        )
        if can_reveal and hasattr(reveal, 'reveal_subview'):
            animated = reveal.reveal_subview(
                self, self._scroll, lambda: self._scroll.show(mode),
                scale=self.scale, animate=True,
            )
        else:
            self._scroll.show(mode)
        self._live_agent_id = None
        self._live_last = 0.0
        try:
            self._page.update_idletasks()
        except tk.TclError:
            pass
        if not animated:
            if self._mode_repaint_after is not None:
                try:
                    self.after_cancel(self._mode_repaint_after)
                except tk.TclError:
                    pass
            self._mode_repaint_after = self.after(30, self._repaint_after_mode)
        self._scroll.refresh_bindings()

    def _repaint_after_mode(self):
        """Clear native child-window pixels after a scene switch."""
        self._mode_repaint_after = None
        try:
            self._page.event_generate(
                '<Expose>', x=0, y=0, width=self._page.winfo_width(),
                height=self._page.winfo_height())
        except tk.TclError:
            pass

    def _render_sources(self, live):
        try:
            active = self.app.active_run()
        except Exception:
            active = None
        running = bool(getattr(self.app.runner, 'active', False)) and active is not None
        raw = live.get('sources') or []
        keys = {source.get('key') for source in raw}
        if self._source not in ('auto', 'run') and self._source not in keys:
            self._source = 'auto'
            self._live_agent_id = None
        # Surface explicit freshness/staleness and error fallback states next to sources.
        status = ('', '')
        if live.get('error'):
            label = '采集异常 · 保留上次快照' if live.get('_stale_fallback') else '采集异常'
            status = (label, PALETTE['warning'])
        elif self._source != 'run' and not (self._source == 'auto' and running):
            stamps = [source.get('last_event_at') for source in raw
                      if self._source in ('auto', source.get('key'))]
            latest = max((stamp for stamp in stamps if RM.is_number(stamp)),
                         default=None)
            if latest is not None and latest > 0:
                clock = _clock_text(latest)
                if clock != '—':
                    age = max(0.0, time.time() - float(latest))
                    if age >= 120.0:
                        mins = int(age // 60)
                        status = (f'已静默 {mins}m · {clock}', PALETTE['warning'])
                    elif age >= 30.0:
                        status = (f'已静默 {int(age)}s · {clock}', PALETTE['warning'])
                    else:
                        status = (f'最近事件 {clock}', PALETTE['accent_text'])
        self._source_bar.set_sources(raw, self._source, running, status)

    def _set_source(self, key):
        if key == self._source:
            return
        self._source = key
        self._selected_session_id = None
        self._live_agent_id = None
        self._live_last = 0.0
        if self._source_after is not None:
            try:
                self.after_cancel(self._source_after)
            except tk.TclError:
                pass
        self._source_after = self.after(0, self._source_refresh)

    def _set_session(self, agent_id):
        if not agent_id or agent_id == self._selected_session_id:
            return
        self._selected_session_id = agent_id
        self._live_agent_id = None
        self._live_last = 0.0
        self.live_panel.reset_instruments()
        self.refresh(render=True)

    def _source_refresh(self):
        self._source_after = None
        self.refresh(render=True)

    def _open_summary(self):
        run_id = (self._snapshot or {}).get('run_id')
        if hasattr(self.app, 'open_summary'):
            self.app.open_summary(run_id)

    def _show_tool_calls(self, category):
        run_id = (self._snapshot or {}).get('run_id')
        calls = self.app.tool_calls_for(run_id, category)
        label = RM.DEFAULT_CONFIG['category_labels'].get(category, category)
        ToolCallDialog(self, f'{label} · 真实调用记录', calls)


# --------------------------------------------------------------- collaboration
class CollaborationPage(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=PALETTE['bg'])
        self.app = app
        box = tk.Frame(self, bg=PALETTE['bg'])
        box.pack(fill='both', expand=True)
        card = RoundedCard(box, height=180, padding=32,
                           background=PALETTE['bg'], fill=PALETTE['panel'],
                           border=PALETTE['border'], radius=RADIUS_CARD,
                           fill_height=True)
        card.pack(fill='x', pady=(24, 0))
        _label(card.body, '尚未接入多 Agent 协作', 18, 'bold', 'text').pack(anchor='w')
        actions = tk.Frame(card.body, bg=PALETTE['panel'])
        actions.pack(anchor='w', pady=(18, 0))
        self.go_monitor_btn = RoundButton(actions, text='前往实时监控', surface=PALETTE['panel'],
                                          command=lambda: app.select_page('monitor'))
        self.go_monitor_btn.pack(side='left', padx=(0, 10))
        self.go_agent_btn = RoundButton(actions, text='查看 Agent 监控', surface=PALETTE['panel'],
                                        command=lambda: app.select_page('agent'))
        self.go_agent_btn.pack(side='left')
