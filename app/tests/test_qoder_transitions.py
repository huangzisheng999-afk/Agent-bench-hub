"""Regression tests for Qoder-aligned transitions: theme crossfade, sliding tabs, scroll memory, and visibility pause."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path

import pytest

import ui_theme as T
import ui_transition as UT
from ui_agent_controls import CapsuleRail
from ui_canvas_page import CanvasPage


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_qoder_motion_tokens_and_theme_crossfade():
    from PIL import Image

    assert T.THEME_FADE_MS == 160
    assert T.TABS_SLIDE_MS == 250
    assert T.TABS_SLIDE_EASE == (0.22, 1.0, 0.36, 1.0)
    assert T.DRAWER_OPEN_MS == 240
    assert T.DRAWER_CLOSE_MS == 200
    assert T.DRAWER_EASE == (0.2, 0.8, 0.2, 1.0)
    assert UT.QODER_THEME_FADE_MS == 160
    assert UT.qoder_theme_ease(0.0) == 0.0
    assert UT.qoder_theme_ease(1.0) == 1.0
    assert UT.qoder_theme_ease(0.25) > 0.25

    root = _tk_root()
    ctrl_rm = UT.ThemeCrossfadeController(root, reduced_motion_fn=lambda: True)
    assert ctrl_rm.can_animate() is False
    ctrl_rm.destroy()

    root.deiconify()
    root.geometry('320x200+80+80')
    root.update()
    try:
        ctrl = UT.ThemeCrossfadeController(root, duration_ms=60, reduced_motion_fn=lambda: False)
        old_img = Image.new('RGB', (320, 200), '#FAF8F2')
        new_img = Image.new('RGB', (320, 200), '#EEF3F7')
        ctrl.start_from_images(old_img, new_img, '#EEF3F7')
        assert ctrl.active is True
        assert ctrl._overlay is not None
        deadline = time.monotonic() + 1.2
        while ctrl.active and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert ctrl.active is False
        assert ctrl._overlay is None
        ctrl.destroy()
    finally:
        root.withdraw()


def test_capsule_rail_joined_sliding_pill_animation():
    root = _tk_root()
    root.deiconify()
    root.geometry('480x140+80+80')
    rail = CapsuleRail(root, lambda _k: None, 1.0, joined=True, height=34, scroll=False)
    rail._reduced = False
    rail.set_options([('1h', '1 小时'), ('24h', '24 小时'), ('7d', '7 天'), ('all', '全部')], '24h')
    rail.pack(padx=12, pady=12)
    root.update()
    try:
        assert rail._pill_item is not None
        box_24h = rail._items['24h']['box']
        box_7d = rail._items['7d']['box']
        assert rail._pill_rect == box_24h

        rail.set_active('7d')
        assert rail._pill_anim is not None
        deadline = time.monotonic() + 1.2
        while rail._pill_anim is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert rail._pill_anim is None
        assert rail._pill_rect == box_7d

        # Reduced motion snaps immediately without scheduling animation
        rail._reduced = True
        rail.set_active('1h')
        assert rail._pill_anim is None
        assert rail._pill_rect == rail._items['1h']['box']
    finally:
        rail.destroy()
        root.withdraw()


def test_canvas_page_remembers_scroll_per_subview():
    root = _tk_root()
    try:
        page = CanvasPage(root)
        page.pack(fill='both', expand=True)
        f1 = tk.Frame(page.canvas, width=600, height=1600)
        f2 = tk.Frame(page.canvas, width=600, height=1600)
        page.add('run', f1, y=0)
        page.add('live', f2, y=0)
        page.show('live')
        page._sync_heights()
        page._update_region()
        page.canvas.yview_moveto(0.4)
        saved_live = page.canvas.yview()[0]
        assert saved_live > 0.1

        # First switch to 'run' starts at 0.0
        page.show('run')
        assert page.canvas.yview()[0] == pytest.approx(0.0, abs=1e-4)

        # Returning to 'live' restores its saved scroll offset
        page.show('live')
        assert page.canvas.yview()[0] == pytest.approx(saved_live, abs=0.02)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_visibility_pause_noop_theme_and_card_single_flight(tmp_path):
    app_dir = Path(__file__).resolve().parent.parent
    script = """
from unittest.mock import patch
from pathlib import Path
import app as app_mod
from bench_core import Store

tmp_home = Path(%r)
Store(home=tmp_home)

with (patch.object(app_mod, 'APP_HOME', tmp_home),
      patch.object(app_mod, 'Store', lambda read_only=False: Store(home=tmp_home, read_only=read_only))):
    app = app_mod.BenchApp(preview=True, smoke=True)
    app.withdraw()
    try:
        assert app_mod.MIN_REFRESH_VISUAL_MS == 500
        app.select_page('monitor')
        app.update()
        assert app.monitor_page.visible is True
        assert app.monitor_page._data_after is not None

        # Minimizing (state == 'iconic') suspends active page timers; restoring resumes only active page
        with patch.object(app, 'state', return_value='iconic'):
            app._on_window_unmap(type('E', (), {'widget': app})())
        assert app.monitor_page._data_after is None
        assert app.monitor_page._anim_after is None
        with patch.object(app, 'state', return_value='normal'):
            app._on_window_map(type('E', (), {'widget': app})())
        assert app.monitor_page._data_after is not None

        # No-op personalization call skips remount_theme
        remounts = []
        app.remount_theme = lambda *a, **kw: remounts.append(1)
        app.apply_personalization(season=app._theme_season, weather=app._weather_mode)
        assert remounts == []

        # Single-flight guard on refresh_agent ignores duplicate while loading
        app.preview = False
        card = next(iter(app._model_cards.values()))
        card._loading = True
        threads = []
        with patch('app.threading.Thread', lambda *a, **kw: threads.append(1) or type('T', (), {'start': lambda self: None})()):
            app.refresh_agent(card.agent)
        assert threads == []
        print('OK')
    finally:
        app.close()
""" % str(tmp_path)
    env = dict(os.environ, AGENT_BENCH_HOME=str(tmp_path), AGENT_BENCH_SMOKE='1')
    res = subprocess.run(
        [sys.executable, '-X', 'utf8', '-c', script],
        cwd=str(app_dir), env=env, capture_output=True, text=True, timeout=20,
    )
    assert res.returncode == 0, res.stderr + '\n' + res.stdout
    assert 'OK' in res.stdout


def test_startup_overlay_waits_for_geo_ready_and_times_out_safely():
    from PIL import Image
    import ui_startup as US

    root = _tk_root()
    root.deiconify()
    root.geometry('480x360+80+80')
    root.update()
    try:
        # 1. Holds in intro while waiting_for_ready, then resolves & exits on notify_ready
        finished = []
        ctrl = US.StartupRevealOverlay(
            root, intro_ms=80, exit_ms=60, alpha_ms=40,
            max_wait_ms=1500, ready_settle_ms=60, reduced_motion_fn=lambda: False,
        )
        live = Image.new('RGB', (root.winfo_width(), root.winfo_height()), T.BG)
        assert ctrl.start(
            scale=1.0, season='spring', weather='clear-day', live_img=live,
            wait_for_ready=True, status_text='正在定位本机位置与天气…',
            on_done=lambda: finished.append('done'),
        ) is True
        assert ctrl.waiting_for_ready is True
        for _ in range(6):
            root.update()
            time.sleep(0.015)
        assert ctrl.active is True
        assert ctrl.phase == 'intro'
        assert ctrl.waiting_for_ready is True

        ctrl.notify_ready(season='autumn', weather='rainy', status_text='上海 · 秋季 · 小雨 16.5°C')
        assert ctrl.waiting_for_ready is False
        assert ctrl._season == 'autumn'
        assert ctrl._weather == 'rainy'
        assert ctrl._status_text == '上海 · 秋季 · 小雨 16.5°C'
        deadline = time.monotonic() + 1.5
        while ctrl.active and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert ctrl.active is False
        assert finished == ['done']
        ctrl.destroy()

        # 2. Offline timeout guarantees startup never hangs if notify_ready never arrives
        timed_out = []
        ctrl2 = US.StartupRevealOverlay(
            root, intro_ms=80, exit_ms=50, alpha_ms=40,
            max_wait_ms=120, ready_settle_ms=50, reduced_motion_fn=lambda: False,
        )
        assert ctrl2.start(
            scale=1.0, live_img=live, wait_for_ready=True,
            status_text='正在定位本机位置与天气…',
            on_done=lambda: timed_out.append('timeout_done'),
        ) is True
        deadline = time.monotonic() + 1.5
        while ctrl2.active and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert ctrl2.active is False
        assert timed_out == ['timeout_done']
        ctrl2.destroy()
    finally:
        root.withdraw()


def test_geo_weather_remounts_silently_under_active_startup_overlay(tmp_path):
    app_dir = Path(__file__).resolve().parent.parent
    script = """
import time
from unittest.mock import patch
from pathlib import Path
from PIL import Image
import app as app_mod
from bench_core import Store

tmp_home = Path(%r)
Store(home=tmp_home)

with (patch.object(app_mod, 'APP_HOME', tmp_home),
      patch.object(app_mod, 'Store', lambda read_only=False: Store(home=tmp_home, read_only=read_only))):
    app = app_mod.BenchApp(preview=True, smoke=True)
    app.deiconify()
    app.geometry('640x480+60+60')
    app.update()
    try:
        app._allow_geo_sync = True
        app._auto_weather_enabled = True
        app._startup_overlay._reduced_motion = lambda: False
        app._startup_overlay._intro_s = 0.08
        app._startup_overlay._exit_s = 0.06
        app._startup_overlay._ready_settle_s = 0.06
        app._startup_overlay._max_wait_s = 1.5
        app._startup_overlay.start(
            scale=1.0, season='spring', weather='clear-day',
            wait_for_ready=True, status_text='正在定位本机位置与天气…',
        )
        assert app._startup_overlay.active is True
        assert app._startup_overlay.waiting_for_ready is True

        # Simulated geo_weather arrival during startup must remount silently underneath
        # without cancelling _startup_overlay, then notify_ready with resolved theme.
        app.apply_geo_weather_snapshot({
            'ok': True, 'status': 'synced', 'location_name': '上海',
            'season': 'autumn', 'weather': 'rainy', 'weather_label': '小雨',
            'temperature_c': 16.5, 'timestamp': time.time(),
        })
        assert app._theme_season == 'autumn'
        assert app._weather_mode == 'rainy'
        assert app._startup_overlay.active is True
        assert app._startup_overlay.waiting_for_ready is False
        assert app._startup_overlay._season == 'autumn'
        assert app._startup_overlay._weather == 'rainy'
        assert '上海' in (app._startup_overlay._status_text or '')
        assert app._startup_overlay._live_img is None

        deadline = time.monotonic() + 2.0
        while app._startup_overlay.active and time.monotonic() < deadline:
            app.update()
            time.sleep(0.01)
        assert app._startup_overlay.active is False
        assert app.winfo_exists(), 'smoke watchdog destroyed the window during remount'
        print('OK')
    finally:
        app.close()
""" % str(tmp_path)
    env = dict(os.environ, AGENT_BENCH_HOME=str(tmp_path), AGENT_BENCH_SMOKE='1')
    res = subprocess.run(
        [sys.executable, '-X', 'utf8', '-c', script],
        cwd=str(app_dir), env=env, capture_output=True, text=True, timeout=25,
    )
    assert res.returncode == 0, res.stderr + '\n' + res.stdout
    assert 'OK' in res.stdout

