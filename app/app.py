"""Agent Runtime Monitor desktop application.

The application passively observes the existing agent CLIs.  It does not send
an evaluation prompt, does not change tool parameters and does not score the
agent.  All live values come from the same native events, usage relay and run
records that the previous desktop bench already produced.
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import presentation as P
import runtime_monitor as RM
from bench_core import (APP_HOME, AGENTS, AGENT_KINDS, Runner, Store,
                        model_snapshot, now, paths, refresh_catalog,
                        resolve_agent_model_state)
from rounded_controls import RoundButton
from app_shell import (Sidebar, TopBar, apply_window_chrome,
                       theme_window_classes)
from ui_bars import system_reduced_motion
from ui_widgets import ScrollHost
from ui_agent_cards import CARD_GAP, AgentConfigCard, card_columns
from ui_agent_controls import CapsuleRail
from ui_monitor import CollaborationPage, MonitorPage
from ui_agent_monitor import AgentMonitorPage
from ui_personalize import PersonalizePage
from ui_cloudy import CLOUDY, DEFAULT_VARIANT as DEFAULT_CLOUD_VARIANT
from ui_gauge_weather import CLEAR_DAY
from ui_weather_palette import SEASON_META, normalize_season
from geo_weather import GeoWeatherService, VALID_WEATHERS, normalize_weather, format_geo_summary, resolve_season
from live_agents import LiveAgentService
from ui_startup import StartupRevealOverlay
from ui_transition import PageRevealController, ThemeCrossfadeController
import ui_theme as T
from ui_theme import (RADIUS_CARD, FONT, TYPE_AUX, TYPE_BODY, TYPE_SECTION, ui_font)

POLL_MS = 200
POLL_IDLE_MS = 1000
MODELS_LIVE_MS = 1000
AUTO_REFRESH_MS = 60_000
MIN_REFRESH_VISUAL_MS = 500
REFRESH_SAFETY_TIMEOUT_MS = 4000
MODELS_CHUNK_SIZE = 3
PAGE_KEYS = ('monitor', 'agent', 'collab', 'models', 'personalize')
ACTIVE_STATUSES = ('queued', 'preparing', 'running', 'validating')
PREFS_FILENAME = 'ui-preferences.json'


def _text(parent, variable, size=TYPE_BODY, weight='normal', fg=None, bg=None, **kwargs):
    bg = T.SURFACE if bg is None else bg
    fg = T.INK if fg is None else fg
    return tk.Label(parent, textvariable=variable, bg=bg, fg=fg,
                    font=ui_font(size, weight), anchor='w', justify='left',
                    **kwargs)


def _fixed(parent, text, size=TYPE_BODY, weight='normal', fg=None, bg=None, **kwargs):
    bg = T.SURFACE if bg is None else bg
    fg = T.INK if fg is None else fg
    return tk.Label(parent, text=text, bg=bg, fg=fg,
                    font=ui_font(size, weight), anchor='w', justify='left',
                    **kwargs)


class BenchApp(tk.Tk):
    def __init__(self, preview=False, smoke=False, defer_startup=False, skip_startup=False):
        super().__init__()
        self.preview = bool(preview)
        self.smoke = bool(smoke)
        self._sync_scaling()
        self._dpi_seen = self.winfo_fpixels('1i')
        self.bind('<Configure>', self._on_root_configure, add='+')
        self.ui_scale = max(1.0, self.winfo_fpixels('1i') / 96.0)
        self.title('Agent Runtime Monitor · 实时监控')
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        avail_w, avail_h = max(1000, screen_w - 48), max(640, screen_h - 96)
        width = max(1000, min(int(1480 * self.ui_scale), avail_w))
        height = max(660, min(int(950 * self.ui_scale), avail_h))
        self._show_geo = (f'{width}x{height}+{max(0, (screen_w - width) // 2)}'
                          f'+{max(0, (screen_h - height) // 2)}')
        self.geometry(self._show_geo)
        self.withdraw()
        self._min_wide = (min(int(1040 * self.ui_scale), width),
                          min(int(660 * self.ui_scale), height))
        self._min_narrow = (min(int(760 * self.ui_scale), width),
                            min(int(600 * self.ui_scale), height))
        self.minsize(*self._min_wide)
        self.configure(bg=T.BG)
        try:
            self.iconbitmap(str(APP_HOME / 'agent-bench.ico'))
        except tk.TclError:
            pass
        self.store = Store(read_only=self.preview)
        if not self.preview:
            RM.restore_interrupted(self.store)
        self.events = queue.Queue()
        self.runner = Runner(self.store, lambda typ, data: self.events.put((typ, data)))
        self.monitor_service = self.runner.monitor
        self.live_service = LiveAgentService(on_refresh=self._on_live_service_refresh)
        self.runs, self.models = [], {}
        self.run_map = {}
        self._summary_cache = {}
        self._monitor_run_sample = None
        self._poll_after = None
        self._closing = False
        self._ui_db_stamp = None
        self._runs_revision = 0
        self._page_refresh_after = None
        self._auto_refresh_after = None
        self._self_select_pending = 0
        self._activation_after = None
        self._last_activation_refresh = time.monotonic()
        self._refresh_thread = None
        self._refresh_followup_after = None
        self._manual_refresh_coordinated = True
        self._manual_refresh_inflight = False
        self._manual_refresh_gen = 0
        self._manual_refresh_started = 0.0
        self._refresh_settle_after = None
        self._refresh_timeout_after = None
        self._models_refresh_gen = 0
        self._models_refresh_inflight = False
        self._models_live_sig = None
        self._page_rendered_stamp = {}
        self._theme_curtain = None
        self._curtain_after = None
        self._window_mapped = True
        self._run_state_tone = 'ready'
        self._models_bar_stacked = None
        self._model_cols = 0
        self._model_host_width = 0
        self._model_layout_after = None
        self._models_live_after = None
        self._models_filter = 'all'
        self._resolved_models = {}
        self._model_cards = {}
        self._restoring = False
        self._restore_mask = None
        self._restore_after = None
        self._needs_mask = False
        self._theme_season = T.ACTIVE_SEASON
        self._weather_mode = T.ACTIVE_WEATHER
        self._cloud_variant = DEFAULT_CLOUD_VARIANT if T.ACTIVE_WEATHER == CLOUDY else None
        self._personalize_layout = 'b'
        self._personalize_paused = False
        self._personalize_warning = False
        self._personalize_show_tokens = False
        self._auto_weather_enabled = True
        self._geo_weather_snapshot = None
        self._geo_weather_syncing = False
        self._allow_geo_sync = (not self.preview) and (not self.smoke)
        self.geo_service = GeoWeatherService(
            on_snapshot=lambda snap: self.events.put(('geo_weather', snap)))
        self._theme_change_hook = None
        if not self.preview:
            self._load_ui_preferences()
        self._mount_view()
        self.monitor_page.live_panel.set_weather_state(self._weather_mode, self._cloud_variant)
        self.refresh_runs(reload=True)
        self.tabs.select(self.agent_page)
        # Set the floor only; applying the page minimum here would replace
        # the authored 1480x950 geometry while the window is still withdrawn.
        self.minsize(*self._min_narrow)
        self.sidebar.set_active('agent')
        self.topbar.set_page('agent')
        self._apply_page_chrome('agent')
        self.topbar.set_run_status('空闲', 'ready')
        self.sidebar.set_status('本机就绪', 'ready')
        self.monitor_page.set_visible(False, immediate=False)
        self.agent_page.set_visible(True, immediate=False)
        self.personalize_page.set_visible(False)
        self.monitor_page.start()
        self.agent_page.start()
        self.personalize_page.start()
        self.live_service.start()
        if not self.preview:
            self.refresh_models()
        else:
            self._apply_preview_guards()
        if self._allow_geo_sync and self._auto_weather_enabled:
            self._geo_weather_syncing = True
            self.geo_service.start(immediate=True)
        self.after(60, lambda: apply_window_chrome(self))
        self._poll_after = self.after(POLL_MS, self.poll)
        self.bind('<Map>', self._on_window_map, add='+')
        self.bind('<Unmap>', self._on_window_unmap, add='+')
        self.bind('<FocusIn>', self._on_window_focus, add='+')
        self.protocol('WM_DELETE_WINDOW', self.close)
        # Render initial Agent Monitor page before deiconify so first paint
        # appears immediately without a blank-canvas flash.
        self.update_idletasks()
        self.agent_page.refresh(force=True)
        self._page_rendered_stamp['agent'] = self._data_stamp()
        self.update_idletasks()
        theme_window_classes(self)
        self._page_reveal = PageRevealController(self)
        self._theme_transition = ThemeCrossfadeController(self)
        self._startup_overlay = StartupRevealOverlay(self)
        animate_startup = (not self.smoke) and (not skip_startup) and (not system_reduced_motion())
        if animate_startup:
            try:
                self.attributes('-alpha', 0.0)
            except tk.TclError:
                pass
        self.deiconify()
        if animate_startup and not defer_startup:
            self.begin_startup_reveal()

    def begin_startup_reveal(self):
        """Play the weather-aware startup sequence, resolving geolocation dress-up before reveal."""
        overlay = getattr(self, '_startup_overlay', None)
        if overlay is None or self._closing or self.smoke or system_reduced_motion():
            try:
                self.attributes('-alpha', 1.0)
            except tk.TclError:
                pass
            return False
        waiting_geo = bool(
            getattr(self, '_allow_geo_sync', False)
            and getattr(self, '_auto_weather_enabled', False)
            and getattr(self, '_geo_weather_snapshot', None) is None
        )
        if waiting_geo and not getattr(self, '_geo_weather_syncing', False):
            self.sync_geo_weather(reason='startup')
        self.update()
        return overlay.start(
            scale=self.ui_scale,
            season=getattr(self, '_theme_season', None),
            weather=getattr(self, '_weather_mode', None),
            wait_for_ready=waiting_geo,
            status_text='正在定位本机位置与天气…' if waiting_geo else None,
        )

    def _mount_view(self):
        self.configure(bg=T.BG)
        self.setup_style()

        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.sidebar = Sidebar(self, self, command=None,
                               width=min(280, int(224 * self.ui_scale)))
        self.sidebar.grid(row=0, column=0, sticky='nsew')
        self._main = main = tk.Frame(self, bg=T.BG)
        main.grid(row=0, column=1, sticky='nsew')
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(1, weight=1)
        self.topbar = TopBar(main, height=int(62 * self.ui_scale),
                             on_refresh=self.manual_refresh)
        self.topbar.grid(row=0, column=0, sticky='ew')
        self.tabs = ttk.Notebook(main, style='Pill.TNotebook')
        self.tabs.grid(row=1, column=0, sticky='nsew', padx=24, pady=(0, 8))
        self.monitor_page = MonitorPage(self.tabs, self)
        self.agent_page = AgentMonitorPage(self.tabs, self)
        self.collab_page = CollaborationPage(self.tabs, self)
        self.models_page = ttk.Frame(self.tabs, padding=(2, 10, 4, 0))
        self.personalize_page = PersonalizePage(
            self.tabs, self, layout=getattr(self, '_personalize_layout', 'a'))
        for page, name in zip(
                (self.monitor_page, self.agent_page, self.collab_page,
                 self.models_page, self.personalize_page),
                ('实时监控', 'Agent 监控', '多 Agent 协作', '模型与 Agent', '个性化')):
            self.tabs.add(page, text='  ' + name + '  ')
        self.build_models()

        footer = tk.Frame(main, bg=T.BG)
        footer.grid(row=2, column=0, sticky='ew', padx=24, pady=(0, 6))
        self.footer_text = tk.StringVar(value='')
        tk.Label(footer, textvariable=self.footer_text, bg=T.BG, fg=T.MUTED,
                 font=ui_font(TYPE_AUX)).pack(side='left')
        # Refresh action lives consistently in TopBar (and Agent toolbar); keep
        # a single entry point per view without duplicating a bottom icon.
        self.footer_refresh = None

        self.tabs.bind('<<NotebookTabChanged>>', self._on_tab_changed)

    def _prefs_path(self):
        return self.store.data / PREFS_FILENAME

    def _load_ui_preferences(self):
        prefs = RM.load_json(self._prefs_path(), {})
        if not isinstance(prefs, dict):
            return
        if 'auto_weather' in prefs:
            self._auto_weather_enabled = bool(prefs.get('auto_weather'))
        season = prefs.get('season')
        weather = prefs.get('weather')
        variant = prefs.get('cloud_variant')
        if season:
            self._theme_season = normalize_season(season)
        if 'weather' in prefs:
            self._weather_mode = normalize_weather(weather)
            self._cloud_variant = (variant or DEFAULT_CLOUD_VARIANT) if weather == CLOUDY else None
            T.apply_weather_palette(self._weather_mode, season=self._theme_season)
            self.configure(bg=T.BG)

    def _save_ui_preferences(self):
        if self.preview:
            return
        RM.save_json(self._prefs_path(), {
            'season': self._theme_season,
            'weather': self._weather_mode,
            'cloud_variant': self._cloud_variant,
            'auto_weather': bool(self._auto_weather_enabled),
        })

    def remount_theme(self, cloud_variant, *, season=None, layout=None, weather=None):
        """Replace cached native surfaces; keep the window, state, and services."""
        self._cloud_variant = cloud_variant
        self._weather_mode = (weather if weather is not None
                              else (CLOUDY if cloud_variant else T.ACTIVE_WEATHER))
        if self._weather_mode == CLOUDY and not self._cloud_variant:
            self._cloud_variant = DEFAULT_CLOUD_VARIANT
        if season is not None:
            self._theme_season = normalize_season(season)
        if layout is not None:
            self._personalize_layout = layout
        key = self.current_page_key()
        source = self.monitor_page._source
        monitor_session = getattr(self.monitor_page, '_selected_session_id', None)
        scroll = self.monitor_page._scroll.canvas.yview()[0]
        agent_state = (self.agent_page.capture_state()
                       if hasattr(self, 'agent_page') and hasattr(self.agent_page, 'capture_state')
                       else None)
        p_scroll = (self.personalize_page._scroll.canvas.yview()[0]
                    if hasattr(self, 'personalize_page') else 0.0)
        m_scroll = (self._models_scroll.canvas.yview()[0]
                    if hasattr(self, '_models_scroll') else 0.0)
        models_filter = self._models_filter
        focused = self.focus_displayof() is not None
        startup_overlay = getattr(self, '_startup_overlay', None)
        during_startup = bool(startup_overlay is not None and startup_overlay.active)
        if hasattr(self, '_page_reveal'):
            self._page_reveal.cancel()
        if hasattr(self, '_theme_transition'):
            self._theme_transition.cancel()
        # During startup loading, silently remount underneath the active splash veil
        # so the resolved geolocation season/weather appears directly on Beat 2 reveal.
        theme_fade = None if during_startup else getattr(self, '_theme_transition', None)
        old_img = (
            theme_fade.capture_and_hold(T.BG)
            if (theme_fade is not None and not self.smoke and self._window_mapped)
            else None
        )
        if during_startup:
            startup_overlay.hold_shield()
        # Update the native class brush and show a matching-bg curtain fallback
        # when crossfade capture is unavailable (headless/reduced motion).
        theme_window_classes(self)
        self._release_theme_curtain()
        if not during_startup and old_img is None:
            curtain = tk.Frame(self, bg=T.BG, bd=0, highlightthickness=0)
            curtain.place(x=0, y=0, relwidth=1, relheight=1)
            curtain.lift()
            self._theme_curtain = curtain
        remount_ok = False
        try:
            self.monitor_page.stop()
            self.agent_page.stop()
            if hasattr(self, 'personalize_page'):
                self.personalize_page.stop()
            self.sidebar.destroy()
            self._main.destroy()
            self._model_cards.clear()
            self._model_cols = self._model_host_width = self._self_select_pending = 0
            self._models_bar_stacked = None
            self._agent_chrome = None
            self._models_live_sig = None
            self._page_rendered_stamp.clear()
            self._models_filter = models_filter
            self._mount_view()
            self.monitor_page.live_panel.set_weather_state(self._weather_mode, self._cloud_variant)
            self.monitor_page._set_source(source)
            self.monitor_page._selected_session_id = monitor_session
            if agent_state is not None and hasattr(self.agent_page, 'restore_state'):
                self.agent_page.restore_state(agent_state)
            self._update_models_filter_rail()
            if self.models:
                self.render_models(self.models)
                self._layout_model_cards(force=True)
            self.select_page(key, animate=False)
            if self.preview:
                self._apply_preview_guards()
            self._set_refreshing_ui(self._manual_refresh_inflight)
            self.monitor_page.start()
            self.agent_page.start()
            self.personalize_page.start()
            self.update_idletasks()
            self.monitor_page.refresh(render=True)
            self.monitor_page._scroll._update_region()
            self.monitor_page._scroll.canvas.yview_moveto(scroll)
            if agent_state is not None and hasattr(self.agent_page, 'restore_scroll'):
                self.agent_page.restore_scroll(agent_state)
            if hasattr(self, '_models_scroll'):
                self._models_scroll._update_region()
                self._models_scroll.canvas.yview_moveto(m_scroll)
            if key == 'personalize':
                self.personalize_page.refresh()
                self.personalize_page._scroll._update_region()
                self.personalize_page._scroll.canvas.yview_moveto(p_scroll)
            if focused:
                self.focus_set()
            apply_window_chrome(self)
            theme_window_classes(self)
            remount_ok = True
        finally:
            if during_startup and startup_overlay is not None:
                startup_overlay.sync_after_remount(
                    season=self._theme_season, weather=self._weather_mode,
                )
                self._release_theme_curtain()
            elif not remount_ok:
                if theme_fade is not None:
                    theme_fade.release_hold()
                self._release_theme_curtain()
            elif old_img is not None and theme_fade is not None:
                if not theme_fade.finish(old_img, T.BG):
                    self._release_theme_curtain()
            elif self.smoke or system_reduced_motion():
                self._release_theme_curtain()
            else:
                # Hold the matching-bg curtain for one brief settle frame so
                # newly created Tk child HWNDs complete their first paint cleanly.
                self._curtain_after = self.after(28, self._release_theme_curtain)

    def _release_theme_curtain(self):
        if self._curtain_after is not None:
            try:
                self.after_cancel(self._curtain_after)
            except tk.TclError:
                pass
            self._curtain_after = None
        curtain = getattr(self, '_theme_curtain', None)
        self._theme_curtain = None
        if curtain is not None:
            try:
                curtain.destroy()
            except tk.TclError:
                pass

    remount_preview_theme = remount_theme

    def apply_personalization(self, *, season=None, weather=None, cloud_variant=...,
                              layout=None, auto_sync=False):
        """Apply a season theme, weather dress-up and layout variant live."""
        if not auto_sync:
            self._auto_weather_enabled = False
            if hasattr(self, 'geo_service'):
                self.geo_service.set_enabled(False)
        season_key = normalize_season(season or self._theme_season)
        if weather is not None:
            condition = normalize_weather(weather)
            variant = (DEFAULT_CLOUD_VARIANT if cloud_variant in (..., None)
                       else cloud_variant) if condition == CLOUDY else None
        else:
            variant = self._cloud_variant if cloud_variant is ... else cloud_variant
            condition = CLOUDY if variant else (
                self._weather_mode if self._weather_mode in VALID_WEATHERS else CLEAR_DAY)
        if layout is not None:
            self._personalize_layout = layout
        if (season_key == self._theme_season
                and condition == self._weather_mode
                and variant == self._cloud_variant):
            self._save_ui_preferences()
            if hasattr(self, 'personalize_page'):
                self.personalize_page.refresh()
            if callable(self._theme_change_hook):
                self._theme_change_hook(season_key, variant, self._personalize_layout)
            return
        T.apply_weather_palette(condition, season=season_key)
        self.remount_theme(variant, season=season_key,
                           layout=self._personalize_layout, weather=condition)
        self._save_ui_preferences()
        if callable(self._theme_change_hook):
            self._theme_change_hook(season_key, variant, self._personalize_layout)

    def set_auto_weather(self, enabled, *, sync_now=True):
        """Enable or disable automatic location-based season & weather switching."""
        self._auto_weather_enabled = bool(enabled)
        if hasattr(self, 'geo_service'):
            self.geo_service.set_enabled(self._auto_weather_enabled)
        self._save_ui_preferences()
        if self._auto_weather_enabled:
            if self._geo_weather_snapshot is not None:
                self.apply_geo_weather_snapshot(self._geo_weather_snapshot, force_apply=True)
            if sync_now:
                self.sync_geo_weather(reason='toggle')
        if hasattr(self, 'personalize_page'):
            self.personalize_page.refresh()
        if callable(self._theme_change_hook):
            self._theme_change_hook(self._theme_season, self._cloud_variant, self._personalize_layout)

    def sync_geo_weather(self, *, reason='manual'):
        """Trigger an asynchronous geolocation + live weather refresh."""
        if not getattr(self, '_allow_geo_sync', False):
            if hasattr(self, 'personalize_page'):
                self.personalize_page.refresh()
            return
        self._geo_weather_syncing = True
        if hasattr(self, 'personalize_page'):
            self.personalize_page.refresh()
        self.geo_service.refresh_now()

    def apply_geo_weather_snapshot(self, snap, *, force_apply=False):
        """Apply a resolved geolocation/weather snapshot to Personalization."""
        self._geo_weather_syncing = False
        if isinstance(snap, dict):
            self._geo_weather_snapshot = dict(snap)
        startup_overlay = getattr(self, '_startup_overlay', None)
        if not snap:
            if startup_overlay is not None and startup_overlay.active:
                startup_overlay.notify_ready(
                    season=self._theme_season, weather=self._weather_mode,
                )
            if hasattr(self, 'personalize_page'):
                self.personalize_page.refresh()
            return
        pill_txt = None
        if self._auto_weather_enabled or force_apply:
            target_season = normalize_season(snap.get('season') or resolve_season())
            raw_weather = snap.get('weather')
            target_weather = raw_weather if raw_weather in VALID_WEATHERS else None
            need_season = target_season != self._theme_season
            need_weather = (target_weather is not None) and (target_weather != self._weather_mode)
            if need_season or need_weather:
                self.apply_personalization(
                    season=target_season,
                    weather=target_weather if target_weather is not None else self._weather_mode,
                    auto_sync=True,
                )
            elif callable(self._theme_change_hook):
                self._theme_change_hook(self._theme_season, self._cloud_variant, self._personalize_layout)
            loc = snap.get('location_name') or '本机位置'
            s_name = SEASON_META[target_season]['short'] + '季'
            if snap.get('ok') and target_weather:
                w_lbl = snap.get('weather_label') or target_weather
                temp = snap.get('temperature_c')
                temp_txt = f' {temp:.1f}°C' if temp is not None else ''
                pill_txt = f'{loc} · {s_name} · {w_lbl}{temp_txt}'
                if hasattr(self, 'footer_text'):
                    self.footer_text.set(f'已按本机位置自动切换：{pill_txt}')
            else:
                pill_txt = f'{loc} · {s_name}'
                if hasattr(self, 'footer_text'):
                    self.footer_text.set(f'已按本地时间同步季节：{pill_txt}')
        if startup_overlay is not None and startup_overlay.active:
            startup_overlay.notify_ready(
                season=self._theme_season,
                weather=self._weather_mode,
                status_text=pill_txt,
            )
        if hasattr(self, 'personalize_page'):
            self.personalize_page.refresh()

    # ------------------------------------------------------------------ chrome
    def _on_root_configure(self, event):
        if event.widget is not self:
            return
        try:
            dpi = self.winfo_fpixels('1i')
        except tk.TclError:
            return
        if abs(dpi - self._dpi_seen) > 1:
            self._dpi_seen = dpi
            self._sync_scaling()
            apply_window_chrome(self)

    def _sync_scaling(self):
        if os.name == 'nt':
            try:
                import ctypes
                hwnd = self.winfo_id()
                if isinstance(hwnd, str):
                    hwnd = int(hwnd, 0)
                dpi = ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd))
                if dpi and abs(self.winfo_fpixels('1i') - dpi) > 1:
                    self.tk.call('tk', 'scaling', dpi / 72.0)
                    return
            except Exception:
                pass
        try:
            self.tk.call('tk', 'scaling', self.winfo_fpixels('1i') / 72.0)
        except tk.TclError:
            pass

    def setup_style(self):
        self.option_add('*TCombobox*Listbox.background', T.SURFACE)
        self.option_add('*TCombobox*Listbox.foreground', T.INK)
        self.option_add('*TCombobox*Listbox.selectBackground', T.SELECTED)
        self.option_add('*TCombobox*Listbox.selectForeground', T.INK)
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('.', font=ui_font(TYPE_BODY))
        style.configure('TFrame', background=T.BG)
        style.configure('TLabel', background=T.BG, foreground=T.INK)
        style.configure('Muted.TLabel', background=T.BG, foreground=T.MUTED, font=ui_font(TYPE_AUX))
        style.configure('Title.TLabel', background=T.BG, font=ui_font(TYPE_SECTION, 'bold'))
        style.configure('Overline.TLabel', background=T.BG, foreground=T.PRIMARY_STRONG,
                        font=ui_font(TYPE_AUX, 'bold'))
        style.configure('TNotebook', background=T.BG, borderwidth=0,
                        lightcolor=T.BG, darkcolor=T.BG, bordercolor=T.BORDER)
        # The notebook client draws a 2px theme border.  Paint it in the page
        # colour so the content sits on the canvas instead of inside a frame;
        # the CanvasPage below owns the real breathing room.
        style.configure('Pill.TNotebook', background=T.BG, borderwidth=0,
                        bordercolor=T.BG, lightcolor=T.BG, darkcolor=T.BG)
        style.layout('Pill.TNotebook.Tab', [])
        style.configure('TNotebook.Tab', padding=(16, 9), background=T.APP_SURFACE_ALT,
                        foreground=T.MUTED, lightcolor=T.APP_SURFACE_ALT,
                        darkcolor=T.APP_SURFACE_ALT, bordercolor=T.BORDER)
        style.map('TNotebook.Tab', background=[('selected', T.SURFACE)],
                  lightcolor=[('selected', T.SURFACE)], darkcolor=[('selected', T.SURFACE)],
                  foreground=[('selected', T.INK)])
        style.configure('TButton', padding=(12, 7), background=T.BUTTON_BG,
                        foreground=T.INK, borderwidth=0, focusthickness=2,
                        focuscolor=T.PRIMARY_STRONG)
        style.map('TButton', background=[('active', T.BUTTON_HOVER),
                                         ('disabled', T.APP_SURFACE_ALT)],
                  foreground=[('disabled', T.DISABLED_TEXT)])
        style.configure('Accent.TButton', background=T.PRIMARY,
                        foreground=T.ON_ACCENT, padding=(18, 8))
        style.map('Accent.TButton', background=[('disabled', T.DISABLED_BG),
                                                ('active', T.ACCENT_HOVER)],
                  foreground=[('disabled', T.DISABLED_TEXT)])
        style.configure('TEntry', padding=7, fieldbackground=T.SURFACE, foreground=T.INK,
                        insertcolor=T.INK, bordercolor=T.BORDER, lightcolor=T.BORDER,
                        darkcolor=T.BORDER, selectbackground=T.SELECTED,
                        selectforeground=T.INK)
        style.map('TEntry', bordercolor=[('focus', T.PRIMARY_STRONG)])
        style.configure('TCombobox', padding=7, fieldbackground=T.SURFACE,
                        background=T.SURFACE, foreground=T.INK, bordercolor=T.BORDER,
                        lightcolor=T.BORDER, darkcolor=T.BORDER, arrowcolor=T.MUTED,
                        selectbackground=T.SELECTED, selectforeground=T.INK)
        style.map('TCombobox', fieldbackground=[('readonly', T.SURFACE)],
                  foreground=[('readonly', T.INK)], bordercolor=[('focus', T.PRIMARY_STRONG)])
        style.configure('TSpinbox', padding=6, fieldbackground=T.SURFACE,
                        background=T.SURFACE, foreground=T.INK, insertcolor=T.INK,
                        bordercolor=T.BORDER, lightcolor=T.BORDER,
                        darkcolor=T.BORDER, arrowcolor=T.MUTED)
        style.map('TSpinbox', bordercolor=[('focus', T.PRIMARY_STRONG)])
        style.configure('TCheckbutton', background=T.BG, foreground=T.INK,
                        focuscolor=T.PRIMARY_STRONG)
        style.map('TCheckbutton', background=[('active', T.BG)],
                  foreground=[('disabled', T.DISABLED_TEXT)])
        style.configure('TRadiobutton', background=T.BG, foreground=T.INK)
        style.configure('TLabelframe', background=T.BG, bordercolor=T.BORDER,
                        relief='solid')
        style.configure('TLabelframe.Label', background=T.BG, foreground=T.MUTED)
        style.configure('TScrollbar', background=T.SCROLL_THUMB, troughcolor=T.BG,
                        bordercolor=T.BG, arrowcolor=T.MUTED, gripcount=0,
                        lightcolor=T.SCROLL_THUMB, darkcolor=T.SCROLL_THUMB)
        style.map('TScrollbar', background=[('pressed', T.SCROLL_THUMB_ACTIVE),
                                            ('active', T.SCROLL_THUMB_HOVER)])
        style.configure('TSeparator', background=T.BORDER)
        style.configure('Treeview', rowheight=max(34, int(34 * self.winfo_fpixels('1i') / 96)),
                        background=T.SURFACE, fieldbackground=T.SURFACE, foreground=T.INK,
                        borderwidth=0, font=ui_font(TYPE_BODY), lightcolor=T.SURFACE,
                        darkcolor=T.SURFACE, bordercolor=T.BORDER)
        style.configure('Treeview.Heading', background=T.TABLE_HEAD, foreground=T.MUTED,
                        padding=(8, 7), font=ui_font(TYPE_AUX, 'bold'), relief='flat',
                        lightcolor=T.TABLE_HEAD, darkcolor=T.TABLE_HEAD,
                        bordercolor=T.BORDER)
        style.map('Treeview', background=[('selected', T.SELECTED)],
                  foreground=[('selected', T.INK)])
        style.map('Treeview.Heading', background=[('active', T.APP_SURFACE_RAISED)])
        style.configure('Metric.TLabel', font=ui_font(18, 'bold'), foreground=T.INK,
                        background=T.TINT)
        style.configure('MetricCaption.TLabel', font=ui_font(TYPE_AUX), foreground=T.MUTED,
                        background=T.TINT)
        style.configure('Tint.TFrame', background=T.TINT)
        style.configure('Card.TFrame', background=T.SURFACE)
        style.configure('Card.TLabel', background=T.SURFACE, foreground=T.INK)
        style.configure('CardMuted.TLabel', background=T.SURFACE, foreground=T.MUTED,
                        font=ui_font(TYPE_AUX))

    # ---------------------------------------------------------------- models
    def build_models(self):
        scroller = ScrollHost(self.models_page, background=T.BG)
        scroller.pack(fill='both', expand=True)
        self._models_scroll = scroller
        page = scroller.inner
        page.columnconfigure(0, weight=1)
        bar = tk.Frame(page, bg=T.BG)
        bar.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        title_box = tk.Frame(bar, bg=T.BG)
        title_box.pack(side='left', fill='x', expand=True)
        self.models_note = tk.StringVar(value=f'已接入 {len(AGENTS)} 个本机 Agent / CLI · 实时读取运行模型与默认配置')
        self._models_note_lbl = tk.Label(
            title_box, textvariable=self.models_note, bg=T.BG, fg=T.MUTED,
            font=ui_font(TYPE_BODY), anchor='w', justify='left')
        self._models_note_lbl.pack(side='left', anchor='w')
        actions = tk.Frame(bar, bg=T.BG)
        actions.pack(side='right')
        self.catalog_btn = RoundButton(actions, text='刷新上游模型目录',
                                       command=lambda: self.refresh_models(catalog=True))
        self.catalog_btn.pack(side='right')
        self.models_btn = RoundButton(actions, text='重新检查 Agent',
                                      command=self.refresh_models)
        self.models_btn.pack(side='right', padx=8)
        self._models_bar = bar
        self._models_title = title_box
        self._models_actions = actions
        bar.bind('<Configure>', self._on_models_bar_configure, add='+')

        filter_row = tk.Frame(page, bg=T.BG)
        filter_row.grid(row=1, column=0, sticky='ew', pady=(0, 12))
        self._models_filter_rail = CapsuleRail(
            filter_row, self._set_models_filter, self.ui_scale,
            surface=T.BG, height=32, scroll=False, counted=True)
        self._models_filter_rail.pack(side='left', fill='x', expand=True)
        self._update_models_filter_rail()

        host = tk.Frame(page, bg=T.BG)
        host.grid(row=2, column=0, sticky='nsew')
        self._model_host = host
        gap = int(CARD_GAP * self.ui_scale)
        for index in range(4):
            host.grid_columnconfigure(index, weight=1, uniform='agent-cards')
        for index, agent in enumerate(AGENTS):
            card = AgentConfigCard(host, agent, scale=self.ui_scale,
                                   on_refresh=self.refresh_agent,
                                   on_open_dir=self.open_agent_config)
            row, column = divmod(index, 4)
            card.grid(row=row, column=column, sticky='nsew',
                      padx=(0, gap), pady=(0, gap))
            self._model_cards[agent] = card
            if self.preview:
                card.set_actions_enabled(False)
        host.bind('<Configure>', self._on_model_host_configure, add='+')
        self._models_scroll.refresh_bindings()

    def _set_models_filter(self, key):
        key = key or 'all'
        if key == self._models_filter:
            return
        self._models_filter = key
        self._update_models_filter_rail()
        self._layout_model_cards(force=True)
        if hasattr(self, '_models_scroll'):
            self._models_scroll._update_region()
            self._models_scroll.canvas.yview_moveto(0.0)

    def _matches_models_filter(self, agent):
        mode = self._models_filter
        if mode == 'all':
            return True
        snap = self._resolved_models.get(agent) or self.models.get(agent) or {}
        if mode == 'running':
            return bool(snap.get('runtime_active'))
        if mode == 'stopped':
            return not bool(snap.get('runtime_active'))
        kind = str(snap.get('kind') or AGENT_KINDS.get(agent, '')).lower()
        if mode == 'cli':
            return 'cli' in kind
        if mode == 'desktop':
            return 'desktop' in kind
        return True

    def _update_models_filter_rail(self):
        rail = getattr(self, '_models_filter_rail', None)
        if rail is None or not rail.winfo_exists():
            return
        source = self._resolved_models or self.models
        total = len(self._model_cards) or len(AGENTS)
        running = sum(1 for a in AGENTS if (source.get(a) or {}).get('runtime_active'))
        stopped = max(0, total - running)
        cli_cnt = sum(1 for a in AGENTS if 'cli' in str((source.get(a) or {}).get('kind') or AGENT_KINDS.get(a, '')).lower())
        desk_cnt = sum(1 for a in AGENTS if 'desktop' in str((source.get(a) or {}).get('kind') or AGENT_KINDS.get(a, '')).lower())
        options = (
            ('all', '全部'),
            ('running', '运行中'),
            ('stopped', '未运行（默认模型）'),
            ('cli', '含 CLI'),
            ('desktop', '含桌面端'),
        )
        counts = {
            'all': total,
            'running': running,
            'stopped': stopped,
            'cli': cli_cnt,
            'desktop': desk_cnt,
        }
        rail.set_options(options, self._models_filter, counts=counts)

    def _on_models_bar_configure(self, event):
        if event.widget is not self._models_bar:
            return
        stacked = event.width < int(640 * self.ui_scale)
        if stacked == self._models_bar_stacked:
            return
        self._models_bar_stacked = stacked
        self._models_title.pack_forget()
        self._models_actions.pack_forget()
        if stacked:
            self._models_title.pack(side='top', fill='x')
            self._models_actions.pack(side='top', anchor='w', pady=(8, 0))
        else:
            self._models_title.pack(side='left', fill='x', expand=True)
            self._models_actions.pack(side='right')

    def _on_model_host_configure(self, event):
        if event.widget is not self._model_host:
            return
        if event.width == self._model_host_width:
            return
        self._model_host_width = int(event.width)
        if self._model_layout_after is None:
            self._model_layout_after = self.after_idle(self._flush_model_layout)

    def _flush_model_layout(self):
        self._model_layout_after = None
        self._layout_model_cards()

    def _layout_model_cards(self, force=False):
        host = getattr(self, '_model_host', None)
        if host is None or not host.winfo_exists():
            return
        width = self._model_host_width or host.winfo_width()
        if width <= 1:
            return
        gap = int(CARD_GAP * self.ui_scale)
        visible_agents = [a for a in self._model_cards if self._matches_models_filter(a)]
        columns = card_columns(width, max(1, len(visible_agents)), self.ui_scale)
        if columns == self._model_cols and not force:
            return
        self._model_cols = columns
        for index in range(4):
            used = index < columns
            host.grid_columnconfigure(index, weight=1 if used else 0,
                                      uniform='agent-cards' if used else '')
        vis_index = 0
        for agent, card in self._model_cards.items():
            if agent in visible_agents:
                row, column = divmod(vis_index, columns)
                card.grid(row=row, column=column, sticky='nsew',
                          padx=(0, gap), pady=(0, gap))
                vis_index += 1
            else:
                card.grid_remove()

    def _sync_models_live_timer(self, key=None):
        active_key = self.current_page_key() if key is None else key
        should_run = (not self._closing) and self._window_mapped and (active_key == 'models')
        if should_run:
            if self._models_live_after is None:
                self._models_live_after = self.after(MODELS_LIVE_MS, self._models_live_tick)
        elif self._models_live_after is not None:
            try:
                self.after_cancel(self._models_live_after)
            except tk.TclError:
                pass
            self._models_live_after = None

    def _models_live_tick(self):
        self._models_live_after = None
        if self._closing or not self._window_mapped or self.current_page_key() != 'models':
            return
        self.sync_models_live()
        self._models_live_after = self.after(MODELS_LIVE_MS, self._models_live_tick)

    @staticmethod
    def _live_stamp(snap):
        if not isinstance(snap, dict):
            return None
        if 'scan_seq' in snap and snap['scan_seq'] is not None:
            return ('seq', snap['scan_seq'])
        # Content fingerprint when a service/stub does not emit scan_seq;
        # deliberately excludes volatile wall-clock ``generated_at``.
        sources = tuple(
            (s.get('key'), bool(s.get('running')), s.get('running_sessions'), s.get('status'))
            for s in (snap.get('sources') or ())
        )
        agents = tuple(
            (a.get('id'), a.get('status'), a.get('model'), a.get('last_event_at'),
             a.get('output_tokens'), a.get('model_last_tps'))
            for a in (snap.get('agents') or ())
        )
        return ('content', sources, agents, snap.get('error') or '')

    def sync_models_live(self, force=False):
        """Merge latest live runtime state onto default agent configs and repaint changed cards."""
        if not hasattr(self, '_model_cards') or not self._model_cards:
            return
        live_snap = None
        service = getattr(self, 'live_service', None)
        if service is not None:
            try:
                live_snap = service.snapshot()
            except Exception:
                live_snap = None
        live_seq = self._live_stamp(live_snap)
        sig = (live_seq, self._runs_revision, len(self.models), bool(self._models_refresh_inflight))
        if not force and self._resolved_models and sig == self._models_live_sig:
            return
        self._models_live_sig = sig
        active_run = None
        try:
            active_run = self.active_run()
        except Exception:
            active_run = None
        resolved = {}
        prev_running = {a: bool((self._resolved_models.get(a) or {}).get('runtime_active'))
                        for a in self._model_cards}
        for agent, card in self._model_cards.items():
            base = self.models.get(agent)
            if not base:
                continue
            merged = resolve_agent_model_state(base, live_snap, active_run)
            resolved[agent] = merged
            still_loading = bool(getattr(card, '_loading', False)) if self._models_refresh_inflight else False
            card.update_snapshot(merged, loading=still_loading)
        self._resolved_models = resolved
        self._update_models_filter_rail()
        if self._models_filter in ('running', 'stopped'):
            now_running = {a: bool((resolved.get(a) or {}).get('runtime_active'))
                           for a in self._model_cards}
            if now_running != prev_running:
                self._layout_model_cards(force=True)
        if resolved and not self._models_refresh_inflight:
            installed = sum(1 for d in resolved.values() if d.get('installed'))
            running_cnt = sum(1 for d in resolved.values() if d.get('runtime_active'))
            live_model_cnt = sum(1 for d in resolved.values() if d.get('model_source') == 'live')
            stamp = time.strftime('%H:%M:%S')
            prefix = '隔离 Demo · ' if self.preview else ''
            self.models_note.set(
                f'{prefix}已接入 {len(self._model_cards)} 个 Agent / CLI · '
                f'{installed} 已安装 · {running_cnt} 运行中（{live_model_cnt} 实时模型）· 实时 {stamp}'
            )

    def refresh_agent(self, agent):
        if self.preview:
            self.footer_text.set('只读预览：不读取或刷新 Agent 配置。')
            return
        card = self._model_cards.get(agent)
        if card is not None:
            if getattr(card, '_loading', False):
                return
            card.set_loading(True)
        self.footer_text.set(f'正在重新读取 {P.agent_name(agent)} 配置…')
        gen = self._models_refresh_gen

        def work():
            try:
                self.events.put(('models_one', (gen, {
                    agent: model_snapshot(agent, with_hash=False)})))
            except Exception as error:
                self.events.put(('error', P.humanize_error(error)))

        threading.Thread(target=work, daemon=True).start()

    def open_agent_config(self, agent):
        _, home = paths(agent)
        if not home.is_dir():
            messagebox.showinfo(
                '配置目录',
                f'{P.agent_name(agent)} 的配置目录尚未创建：\n{home}')
            return
        try:
            os.startfile(str(home))
        except OSError as error:
            messagebox.showerror('无法打开配置目录', P.humanize_error(error))

    def render_models(self, models):
        if not hasattr(self, '_model_cards'):
            return
        if models:
            self.models.update(models)
        self.sync_models_live(force=True)
        if not self._resolved_models:
            for agent, snapshot in (models or {}).items():
                card = self._model_cards.get(agent)
                if card is not None:
                    card.update_snapshot(snapshot)
            if self.preview:
                self.models_note.set('只读预览 · 不读取 Agent 配置')
                return

    # --------------------------------------------------------------- summaries
    def active_run(self):
        active = [run for run in self.runs
                  if run.get('status') in ('preparing', 'running', 'validating')]
        if active:
            return sorted(active, key=lambda run: str(run.get('created_at') or ''))[0]
        if self.runner.active:
            batches = {}
            for run in self.runs:
                if run.get('status') == 'queued':
                    batches.setdefault(run.get('batch_id'), []).append(run)
            if batches:
                newest = max(batches, key=lambda key: str(
                    batches[key][0].get('created_at') or ''))
                return batches[newest][0]
        return None

    def current_run(self):
        active = self.active_run()
        if active is not None:
            return active
        visible = [run for run in self.runs if not run.get('benchmark')]
        return max(visible, key=lambda run: str(run.get('created_at') or ''),
                   default=None)

    def stored_summary(self, run, lookup=False):
        if not isinstance(run, dict):
            return None
        summary = run.get('monitor')
        if isinstance(summary, dict):
            return summary
        return self.store.monitor_summary(run.get('id')) if lookup else None

    def summary_for_run(self, run_id):
        if not run_id:
            return None
        run = self.run_map.get(run_id)
        if run is None:
            run = next((row for row in self.runs if row.get('id') == run_id), None)
        if run is None:
            return None
        live = self.runner.live_snapshot(run_id)
        if live:
            return live
        cached = self._summary_cache.get(run_id)
        if cached is not None:
            return cached
        summary = self.stored_summary(run, lookup=True)
        if summary:
            summary = dict(summary)
            summary['live'] = False
            summary['runner_active'] = False
        else:
            summary = RM.summarize_run(run, self.store.data,
                                       self.monitor_service.config,
                                       self.monitor_service.pricing)
        if summary:
            self._summary_cache[run_id] = summary
        return summary

    def sample_monitor_run(self, run_id):
        """Reuse the latest local telemetry sample across in-app consumers."""
        if not run_id or not self.runner.active:
            return None
        stamp = time.monotonic()
        cached = self._monitor_run_sample
        if cached and cached[0] == run_id and stamp - cached[1] < 0.18:
            return cached[2]
        summary = self.runner.live_snapshot(run_id)
        if summary and summary.get('run_id') == run_id:
            self._monitor_run_sample = (run_id, stamp, summary)
            return summary
        return None

    def monitor_snapshot(self, run_id=None):
        run = self.active_run()
        if run is not None and (run_id is None or run_id == run['id']):
            live = self.sample_monitor_run(run['id'])
            if live:
                return live
        if run_id:
            return self.summary_for_run(run_id)
        run = self.current_run()
        if run is not None:
            return self.summary_for_run(run['id'])
        return self.monitor_service.empty_snapshot()

    def tool_calls_for(self, run_id, category=None):
        summary = self.monitor_snapshot(run_id)
        if not summary:
            return []
        calls = (summary.get('tools') or {}).get('calls') or []
        if category:
            calls = [call for call in calls if call.get('category') == category]
        return calls

    def run_is_active(self, run_id):
        run = self.active_run()
        return bool(run and run.get('id') == run_id and self.runner.active)

    def open_summary(self, run_id=None):
        """Task token summary lives in the unified Agent Monitor drawer."""
        self.select_page('agent')
        if run_id and hasattr(self, 'agent_page'):
            self.agent_page.open_detail(run_id)

    def open_run_detail(self, run_id):
        self.open_summary(run_id)

    def _on_live_service_refresh(self, seq):
        if self._closing:
            return
        try:
            self.events.put(('live_refreshed', seq))
        except Exception:
            pass

    # ------------------------------------------------------------------- events
    def poll(self):
        self._poll_after = None
        if self._closing:
            return
        handled = False
        live_refreshed = False
        try:
            while True:
                typ, data = self.events.get_nowait()
                handled = True
                if typ in ('run', 'run_done'):
                    self._monitor_run_sample = None
                    self.apply_run_event(dict(data))
                    self.agent_page.note_run_event(data['id'])
                    self._set_run_state(
                        f"{P.agent_name(data['agent'])} · {P.status_name(data['status'])}",
                        'error' if data.get('status') in ('failed', 'timeout') else 'live')
                    if typ == 'run_done':
                        self.refresh_runs(reload=True)
                    else:
                        if self.monitor_page.visible:
                            self.monitor_page.refresh(render=True)
                        self.agent_page.refresh(render=True)
                elif typ == 'batch_done':
                    self.footer_text.set('本批次已结束，可在 Agent 监控中打开任务详情。')
                    self.refresh_runs(reload=True)
                    self._set_run_state('空闲', 'ready')
                elif typ == 'live_refreshed':
                    live_refreshed = True
                elif typ == 'manual_refresh_done':
                    self._handle_manual_refresh_done(data)
                elif typ == 'models_chunk':
                    gen, chunk, done_n, total_n = data
                    if gen == self._models_refresh_gen:
                        self.models.update(chunk)
                        self._apply_models_chunk(chunk, done_n, total_n)
                elif typ == 'models':
                    if isinstance(data, tuple) and len(data) == 2:
                        gen, payload = data
                        if gen != self._models_refresh_gen:
                            continue
                    else:
                        payload = data
                    self._models_refresh_inflight = False
                    self.models = payload
                    self.render_models(payload)
                    self._page_rendered_stamp['models'] = self._data_stamp()
                    self.footer_text.set('Agent 配置已更新')
                elif typ == 'models_one':
                    if isinstance(data, tuple) and len(data) == 2:
                        gen, payload = data
                        if gen != self._models_refresh_gen:
                            continue
                    else:
                        payload = data
                    self.models.update(payload)
                    self.render_models(payload)
                    names = '、'.join(P.agent_name(agent) for agent in payload)
                    self.footer_text.set(f'已重新读取 {names} 的配置')
                elif typ == 'geo_weather':
                    self.apply_geo_weather_snapshot(data)
                elif typ == 'error':
                    self._models_refresh_inflight = False
                    for card in getattr(self, '_model_cards', {}).values():
                        if getattr(card, '_loading', False):
                            card.set_loading(False)
                    self.footer_text.set(P.humanize_error(data))
                    self._set_run_state('需要处理', 'error')
        except queue.Empty:
            pass
        if live_refreshed and not self._closing and self._window_mapped:
            key = self.current_page_key()
            if key == 'monitor' and self.monitor_page.visible:
                self.monitor_page.refresh(render=True)
            elif key == 'agent' and self.agent_page.visible:
                self.agent_page.refresh()
            elif key == 'models' and self.models:
                self.sync_models_live()
            if key in ('monitor', 'agent', 'models'):
                self._note_refresh()
        if not self._closing:
            delay = POLL_MS if (handled or self.runner.active) else POLL_IDLE_MS
            self._poll_after = self.after(delay, self.poll)

    def _apply_models_chunk(self, chunk, done_n, total_n):
        if not hasattr(self, '_model_cards'):
            return
        live_snap = None
        service = getattr(self, 'live_service', None)
        if service is not None:
            try:
                live_snap = service.snapshot()
            except Exception:
                live_snap = None
        active_run = None
        try:
            active_run = self.active_run()
        except Exception:
            active_run = None
        for agent, base in (chunk or {}).items():
            card = self._model_cards.get(agent)
            if card is None:
                continue
            merged = resolve_agent_model_state(base, live_snap, active_run)
            self._resolved_models[agent] = merged
            card.update_snapshot(merged, loading=False)
        self._update_models_filter_rail()
        if hasattr(self, 'models_note') and done_n < total_n:
            prefix = '隔离 Demo · ' if self.preview else ''
            self.models_note.set(f'{prefix}正在读取 Agent 配置 {done_n}/{total_n}…')

    def apply_run_event(self, run):
        existing = self.run_map.get(run['id'])
        if existing is None:
            self.runs.insert(0, run)
            self.run_map[run['id']] = run
        else:
            existing.update(run)
        self._runs_revision += 1

    def refresh_runs(self, reload=False):
        if reload:
            self.runs = self.store.list_snapshot()
            self.run_map = {run['id']: run for run in self.runs}
            self._summary_cache.clear()
            self._ui_db_stamp = db_change_stamp(self.store.db)
            self._runs_revision += 1
            if hasattr(self, '_page_rendered_stamp'):
                self._page_rendered_stamp.clear()
            if hasattr(self, 'agent_page'):
                self.agent_page.note_reload()
        if self.monitor_page.visible:
            self.monitor_page.refresh(render=True)
        self.agent_page.refresh(render=True)

    def reload_runs_if_changed(self, force=False):
        if self.preview or self._closing or self.runner.active:
            return False
        stamp = db_change_stamp(self.store.db)
        if stamp is None:
            self._ui_db_stamp = None
            return False
        if not force and stamp == self._ui_db_stamp:
            return False
        self.refresh_runs(reload=True)
        return True

    # ------------------------------------------------------------------- pages
    def _freeze_redraw(self, widget, fn):
        hwnd = 0
        user32 = None
        if sys.platform == 'win32':
            try:
                import ctypes
                hwnd = int(widget.winfo_id())
                user32 = ctypes.windll.user32
            except Exception:
                hwnd = 0
                user32 = None
        if hwnd and user32 is not None:
            user32.SendMessageW(hwnd, 0x000B, 0, 0)
        try:
            fn()
            if widget.winfo_exists():
                widget.update_idletasks()
        finally:
            if hwnd and user32 is not None:
                try:
                    if widget.winfo_exists():
                        user32.SendMessageW(hwnd, 0x000B, 1, 0)
                        user32.RedrawWindow(
                            hwnd, None, None,
                            0x0001 | 0x0004 | 0x0080 | 0x0100,
                        )
                except Exception:
                    pass

    def select_page(self, key, *, animate=True):
        if key == self.current_page_key():
            return
        mapping = {'monitor': self.monitor_page, 'agent': self.agent_page,
                   'collab': self.collab_page, 'models': self.models_page,
                   'personalize': self.personalize_page}
        page = mapping.get(key)
        if page is not None:
            def _switch():
                # Update topbar chrome before mapping the target tab so the tab
                # container settles its geometry once instead of resizing live.
                self._apply_page_chrome(key)
                self._self_select_pending += 1
                self.tabs.select(page)
                self._on_tab_changed()
                if key == 'models':
                    if self._model_layout_after is not None:
                        try:
                            self.after_cancel(self._model_layout_after)
                        except tk.TclError:
                            pass
                        self._model_layout_after = None
                    self._main.update_idletasks()
                    self._layout_model_cards(force=True)
            reveal = getattr(self, '_page_reveal', None)
            if reveal is not None:
                reveal.transition(
                    self._main, self.tabs, page, _switch,
                    scale=self.ui_scale,
                    animate=animate and self._window_mapped,
                    freeze_fn=self._freeze_redraw,
                )
            else:
                self._freeze_redraw(self._main, _switch)

    def current_page_key(self):
        try:
            index = self.tabs.index('current')
            return PAGE_KEYS[index] if 0 <= index < len(PAGE_KEYS) else 'monitor'
        except (tk.TclError, IndexError):
            return 'monitor'

    def _sync_live_service_pause(self, key=None):
        service = getattr(self, 'live_service', None)
        active_key = self.current_page_key() if key is None else key
        if service is not None and hasattr(service, 'set_paused'):
            should_pause = (not self._window_mapped) or (active_key not in ('monitor', 'agent', 'models'))
            service.set_paused(should_pause)
        self._sync_models_live_timer(active_key)
        self._sync_page_activity(active_key)

    def _sync_page_activity(self, key=None):
        """Suspend background page timers when minimized (Qoder visibilityState pattern)."""
        try:
            minimized = (self.state() == 'iconic')
        except tk.TclError:
            minimized = False
        active = (not minimized) and not self._closing
        for page_name in ('monitor_page', 'agent_page', 'personalize_page'):
            page = getattr(self, page_name, None)
            if page is not None and hasattr(page, 'set_window_active'):
                page.set_window_active(active)

    def _data_stamp(self):
        live_seq = None
        service = getattr(self, 'live_service', None)
        if service is not None:
            try:
                live_seq = self._live_stamp(service.snapshot())
            except Exception:
                live_seq = None
        return (live_seq, self._runs_revision, len(self.models), bool(self._models_refresh_inflight))

    def refresh_ui(self, reason='switch', force=False):
        if self._closing:
            return
        db_changed = self.reload_runs_if_changed(force=force)
        key = self.current_page_key()
        self.monitor_page.set_visible(key == 'monitor', immediate=False)
        self.agent_page.set_visible(key == 'agent', immediate=False)
        self.personalize_page.set_visible(key == 'personalize')
        self._sync_live_service_pause(key)
        stamp = self._data_stamp()
        is_switch = (reason == 'switch') and not force
        need_page_refresh = (not is_switch) or db_changed or (self._page_rendered_stamp.get(key) != stamp)
        if need_page_refresh:
            if key == 'monitor':
                self.monitor_page.refresh()
            elif key == 'agent':
                self.agent_page.refresh()
            elif key == 'models':
                if self.models:
                    self.sync_models_live(force=not is_switch)
            elif key == 'personalize':
                self.personalize_page.refresh(force=not is_switch)
            self._page_rendered_stamp[key] = stamp
        self._sync_run_state()
        if not is_switch or db_changed:
            self._note_refresh()
        if key not in ('monitor', 'agent', 'models'):
            self._schedule_auto_refresh()

    def _set_refreshing_ui(self, refreshing):
        flag = bool(refreshing)
        if hasattr(self, 'topbar') and hasattr(self.topbar, 'set_refreshing'):
            self.topbar.set_refreshing(flag)
        if hasattr(self, 'agent_page') and hasattr(self.agent_page, 'set_refreshing'):
            self.agent_page.set_refreshing(flag)

    def manual_refresh(self, source='topbar'):
        if self._closing:
            return
        # Single-flight coalescing: clicking TopBar or AgentMonitor while a
        # refresh is already in flight joins the active pass instead of
        # spawning duplicate concurrent scans.
        if self._manual_refresh_inflight:
            return
        self._manual_refresh_gen += 1
        gen = self._manual_refresh_gen
        self._manual_refresh_inflight = True
        self._manual_refresh_started = time.monotonic()
        self._set_refreshing_ui(True)

        if self._refresh_timeout_after is not None:
            try:
                self.after_cancel(self._refresh_timeout_after)
            except tk.TclError:
                pass
        self._refresh_timeout_after = self.after(
            REFRESH_SAFETY_TIMEOUT_MS, lambda g=gen: self._finish_manual_refresh(g))

        if getattr(self, '_allow_geo_sync', False) and getattr(self, '_auto_weather_enabled', False):
            snap = getattr(self, '_geo_weather_snapshot', None) or {}
            age = time.time() - float(snap.get('timestamp') or 0.0)
            if age > 20.0 and not getattr(self, '_geo_weather_syncing', False):
                self.sync_geo_weather(reason='topbar_refresh')

        # Immediately refresh local view from cached state while background
        # collector completes, then finalize once the worker finishes.
        self.refresh_ui(reason='manual', force=True)

        service = getattr(self, 'live_service', None)
        if service is not None and hasattr(service, 'refresh_once'):
            def work():
                try:
                    service.refresh_once()
                except Exception:
                    pass
                if not self._closing:
                    try:
                        self.events.put(('manual_refresh_done', gen))
                    except Exception:
                        pass
            self._refresh_thread = threading.Thread(
                target=work, daemon=True, name='coordinated-refresh')
            self._refresh_thread.start()
        else:
            self._handle_manual_refresh_done(gen)

    def _handle_manual_refresh_done(self, gen):
        if self._closing or gen != self._manual_refresh_gen or not self._manual_refresh_inflight:
            return
        if self._refresh_settle_after is not None:
            try:
                self.after_cancel(self._refresh_settle_after)
            except tk.TclError:
                pass
            self._refresh_settle_after = None
        if self.smoke or system_reduced_motion():
            self._finish_manual_refresh(gen)
            return
        elapsed_ms = (time.monotonic() - self._manual_refresh_started) * 1000.0
        remain_ms = max(0, round(MIN_REFRESH_VISUAL_MS - elapsed_ms))
        if remain_ms <= 0:
            self._finish_manual_refresh(gen)
        else:
            self._refresh_settle_after = self.after(
                remain_ms, lambda g=gen: self._finish_manual_refresh(g))

    def _finish_manual_refresh(self, gen):
        if gen != self._manual_refresh_gen:
            return
        self._refresh_settle_after = None
        if self._refresh_timeout_after is not None:
            try:
                self.after_cancel(self._refresh_timeout_after)
            except tk.TclError:
                pass
            self._refresh_timeout_after = None
        self._manual_refresh_inflight = False
        if self._closing:
            return
        self._set_refreshing_ui(False)
        self.refresh_ui(reason='manual_done', force=True)

    def refresh_now(self):
        self.manual_refresh()

    def _schedule_auto_refresh(self):
        if self._closing:
            return
        if self._auto_refresh_after is not None:
            try:
                self.after_cancel(self._auto_refresh_after)
            except tk.TclError:
                pass
        self._auto_refresh_after = self.after(AUTO_REFRESH_MS, self._auto_refresh_tick)

    def _auto_refresh_tick(self):
        self._auto_refresh_after = None
        if self._closing:
            return
        if self.current_page_key() not in ('monitor', 'agent'):
            self.refresh_ui(reason='auto')
        else:
            self._schedule_auto_refresh()

    def _sync_run_state(self):
        current = self.active_run()
        if current and current.get('status') in ('queued', 'preparing', 'running', 'validating'):
            self._set_run_state(
                f"{P.agent_name(current.get('agent'))} · {P.status_name(current.get('status'))}",
                'live')
        elif not self.runner.active and self._run_state_tone == 'live':
            self._set_run_state('空闲', 'ready')

    def _note_refresh(self):
        stamp = '更新于 ' + now()[11:19]
        if hasattr(self, 'sidebar'):
            self.sidebar.note_refresh(stamp)
        if hasattr(self, 'topbar'):
            self.topbar.note_refresh(stamp)

    def _apply_page_chrome(self, key):
        agent_page = key == 'agent'
        if getattr(self, '_agent_chrome', None) == agent_page:
            return
        self._agent_chrome = agent_page
        # Keep tabs horizontal padx=24 constant across all pages so switching
        # views never shrinks/expands page width or triggers card reflow.
        if agent_page:
            self.topbar.grid_remove()
        else:
            self.topbar.grid()

    def _on_tab_changed(self, event=None):
        if event is not None and self._self_select_pending > 0:
            self._self_select_pending -= 1
            return
        key = self.current_page_key()
        self.sidebar.set_active(key)
        self.topbar.set_page(key)
        self._apply_page_chrome(key)
        try:
            self.title('Agent Runtime Monitor · ' + self.topbar.title_var.get())
        except tk.TclError:
            pass
        self._apply_page_min_size(key)
        # Apply tab state synchronously before Tk paints the new tab so
        # switching left-side views never flickers through an un-synced frame.
        self.refresh_ui(reason='switch')

    def _schedule_page_refresh(self):
        if self._closing:
            return
        if self._page_refresh_after is not None:
            try:
                self.after_cancel(self._page_refresh_after)
            except tk.TclError:
                pass
        self._page_refresh_after = self.after(0, self._page_refresh_tick)

    def _page_refresh_tick(self):
        self._page_refresh_after = None
        self.refresh_ui(reason='switch')

    def _apply_page_min_size(self, key):
        if key in ('monitor', 'agent', 'models', 'collab', 'personalize'):
            minimum = self._min_narrow
        else:
            minimum = self._min_wide
        self.minsize(*minimum)
        width, height = self.winfo_width(), self.winfo_height()
        if width < minimum[0] or height < minimum[1]:
            self.geometry(f'{max(width, minimum[0])}x{max(height, minimum[1])}')

    # ---------------------------------------------------------- window restore
    def _on_window_map(self, event):
        if event.widget is not self:
            return
        self._window_mapped = True
        self._sync_live_service_pause()
        theme_window_classes(self)
        # Re-awakening/restoring the window must present the already-rendered
        # view immediately without blanking behind a restore mask or forcing a
        # full data/UI refresh.

    def _on_window_unmap(self, event):
        if event.widget is not self:
            return
        if not self._closing:
            self._window_mapped = False
            self._sync_live_service_pause()

    def _show_restore_mask(self):
        pass

    def _hide_restore_mask(self):
        self._restore_after = None
        if self._restore_mask is not None and self._restore_mask.winfo_exists():
            self._restore_mask.place_forget()

    def _on_window_focus(self, event):
        # Focusing/Alt-Tabbing back to the window preserves the live view
        # as-is instead of triggering an activation refresh.
        return

    def _schedule_activation_refresh(self):
        return

    def _activation_refresh(self):
        self._activation_after = None

    # ----------------------------------------------------------------- actions
    def stop(self):
        """Stop an externally started batch this process is still observing."""
        if self.preview or not self.runner.active:
            return
        if not messagebox.askyesno('停止运行', '停止当前 Agent 及其子进程，并取消剩余队列？'):
            return
        self.runner.cancel()
        self._set_run_state('正在停止', 'warning')

    def _set_run_state(self, text, tone='ready'):
        self._run_state_tone = tone
        if hasattr(self, 'topbar'):
            self.topbar.set_run_status(text, tone)
        if hasattr(self, 'sidebar'):
            self.sidebar.set_status(text, tone)

    def refresh_models(self, catalog=False):
        if self.preview:
            self.footer_text.set('只读预览：不读取或刷新 Agent 配置。')
            return
        self._models_refresh_gen += 1
        gen = self._models_refresh_gen
        self._models_refresh_inflight = True
        has_any_snapshot = bool(self.models)
        if has_any_snapshot:
            self.footer_text.set('正在后台刷新 Agent 配置…')
            prefix = '隔离 Demo · ' if self.preview else ''
            self.models_note.set(f'{prefix}正在同步 Agent 配置与运行模型…')
        else:
            self.footer_text.set('正在读取 Agent 配置…')
            self.models_note.set('正在读取 Agent 配置…')
        for card in getattr(self, '_model_cards', {}).values():
            card.set_loading(True)

        def work():
            try:
                if catalog:
                    refresh_catalog()
                models = {}
                chunk = {}
                total = len(AGENTS)
                for idx, agent in enumerate(AGENTS, 1):
                    if gen != self._models_refresh_gen:
                        return
                    snap = model_snapshot(agent, with_hash=False)
                    models[agent] = snap
                    chunk[agent] = snap
                    if len(chunk) >= MODELS_CHUNK_SIZE and idx < total:
                        self.events.put(('models_chunk', (gen, chunk, idx, total)))
                        chunk = {}
                if gen == self._models_refresh_gen:
                    self.events.put(('models', (gen, models)))
            except Exception as error:
                self.events.put(('error', P.humanize_error(error)))

        threading.Thread(target=work, daemon=True, name='models-refresh').start()

    def _apply_preview_guards(self):
        self.models_btn.configure(state='disabled')
        self.catalog_btn.configure(state='disabled')
        for card in getattr(self, '_model_cards', {}).values():
            card.set_actions_enabled(False)
        if self.monitor_page.visible:
            self.monitor_page.refresh()
        self.agent_page.refresh()

    # -------------------------------------------------------------------- close
    def _cancel_afters(self):
        for attribute in ('_poll_after', '_page_refresh_after', '_activation_after',
                          '_auto_refresh_after', '_restore_after',
                          '_model_layout_after', '_models_live_after',
                          '_refresh_followup_after', '_refresh_settle_after',
                          '_refresh_timeout_after', '_curtain_after'):
            value = getattr(self, attribute, None)
            if value is not None:
                try:
                    self.after_cancel(value)
                except tk.TclError:
                    pass
                setattr(self, attribute, None)

    def close(self):
        if getattr(self, '_closed_done', False):
            return
        # Confirm before tearing down live services/pages so cancelling leaves the app intact.
        if not self.preview and self.runner.active:
            if not messagebox.askyesno('任务仍在运行', '停止本批次并关闭应用？'):
                return
        self._closing = True
        self._cancel_afters()
        if hasattr(self, '_startup_overlay'):
            self._startup_overlay.destroy()
        if hasattr(self, '_page_reveal'):
            self._page_reveal.destroy()
        if hasattr(self, '_theme_transition'):
            self._theme_transition.destroy()
        self._release_theme_curtain()
        for page_attr in ('monitor_page', 'agent_page', 'personalize_page'):
            page = getattr(self, page_attr, None)
            if page is not None and hasattr(page, 'stop'):
                try:
                    page.stop()
                except tk.TclError:
                    pass
        if hasattr(self, 'geo_service'):
            self.geo_service.stop()
        self.live_service.stop()
        if self.preview or not self.runner.active:
            self._closed_done = True
            try:
                if self.winfo_exists():
                    self.destroy()
            except tk.TclError:
                pass
            return
        self.runner.cancel()
        self.footer_text.set('正在停止 Agent，请稍候…')
        self.after(250, self.close_when_idle)

    def close_when_idle(self):
        if self.runner.active:
            self.after(250, self.close_when_idle)
        else:
            self.destroy()


def db_change_stamp(path):
    # A committed WAL update need not touch the base SQLite file.
    try:
        stat = os.stat(path)
    except OSError:
        return None
    try:
        wal = os.stat(str(path) + '-wal')
        wal_stamp = (wal.st_mtime_ns, wal.st_size)
    except OSError:
        wal_stamp = None
    return stat.st_mtime_ns, stat.st_size, wal_stamp


def enable_high_dpi():
    if os.name != 'nt':
        return
    import ctypes
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    for level in (2, 1):
        try:
            if ctypes.windll.shcore.SetProcessDpiAwareness(level) == 0:
                return
        except Exception:
            pass


def main():
    preview = '--preview' in sys.argv
    smoke = '--smoke' in sys.argv or bool(os.environ.get('AGENT_BENCH_SMOKE'))
    if os.name == 'nt' and not os.environ.get('AGENT_BENCH_SMOKE'):
        import ctypes
        enable_high_dpi()
        ctypes.windll.kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool,
                                                        ctypes.c_wchar_p]
        ctypes.windll.kernel32.CreateMutexW.restype = ctypes.c_void_p
        mutex = ('Local\\AgentRuntimeMonitorPreview-20261118' if preview
                 else 'Local\\AgentRuntimeMonitor-20261118')
        ctypes.windll.kernel32.CreateMutexW(None, False, mutex)
        if ctypes.windll.kernel32.GetLastError() == 183:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo('Agent Runtime Monitor 已运行',
                                '预览窗口已在运行，请从任务栏打开现有窗口。' if preview
                                else '应用已在运行，请从任务栏打开现有窗口。')
            root.destroy()
            return
    try:
        app = BenchApp(preview=preview, smoke=smoke)
        # Only the standalone smoke command owns this lifetime. A caller
        # embedding the window must be able to finish an in-flight remount.
        if smoke:
            app.after(3000, app.close)
        app.mainloop()
    except Exception:
        import traceback
        if not preview:
            (APP_HOME / 'startup-error.log').write_text(traceback.format_exc(),
                                                        encoding='utf-8')
        raise


if __name__ == '__main__':
    main()
