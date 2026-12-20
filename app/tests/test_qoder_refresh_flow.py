"""Regression tests for Qoder-inspired frontend refresh and loading coordination."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

import pytest

import live_agents as LA
import ui_agent_cards as AC
from app_shell import TopBar
from ui_agent_controls import CapsuleRail
from ui_canvas_page import CanvasPage
import ui_transition as UT


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_live_service_publishes_lock_free_snapshot_and_notifies(tmp_path):
    notified = []
    adapter = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex',
                         root=tmp_path, sessions_subdir='sessions',
                         session_glob='*/*/*/rollout-*.jsonl')
    svc = LA.LiveAgentService(adapters=(adapter,), on_refresh=notified.append)
    with patch.object(LA, 'discover_processes', return_value={}):
        svc.refresh_once()

    assert notified == [1]
    assert svc._published_snapshot is not None
    # Subsequent UI snapshot() must return the pre-built atomic snapshot without
    # re-running _build_snapshot on the Tk main thread.
    with patch.object(svc, '_build_snapshot', side_effect=AssertionError('must not run on UI thread')):
        snap = svc.snapshot()
    assert snap is svc._published_snapshot
    assert len(snap['sources']) == 1


def test_agent_config_card_preserves_snapshot_when_refreshing():
    root = _tk_root()
    try:
        card = AC.AgentConfigCard(root, 'codex', scale=1.0)
        card._size = (310, 420)

        # Initial load (no snapshot yet) -> explicit loading state
        card.set_loading(True)
        card._render()
        assert card.runtime_text == '读取中'
        assert card.source_mode_text == '同步中'
        assert card.install_text == '读取中'
        assert str(card._refresh_btn.cget('state')) == 'disabled'

        # Populate real running snapshot -> ready state
        live_snap = {
            'agent': 'codex', 'kind': 'Desktop + CLI', 'installed': True,
            'cli_version': 'codex-cli 0.163.0', 'active_model': 'gpt-6-luna',
            'default_model': 'gpt-6.2-sol', 'provider': 'openai_http',
            'protocol': 'OpenAI Responses', 'context_window': 258400,
            'context_ratio': 0.25, 'max_output_tokens': 128000,
            'reasoning_effort': 'high', 'runtime_active': True,
            'runtime_state': 'running', 'model_source': 'live',
            'runtime_status_text': '运行中 · 模型生成中',
            'live_tps': 88.5, 'live_pid': 4200, 'live_sessions': 1,
        }
        card.update_snapshot(live_snap, loading=False)
        card._render()
        assert card.runtime_text == '● 运行中'
        assert card.source_mode_text == '实时模型'
        assert card.install_text == '已安装'
        assert str(card._refresh_btn.cget('state')) == 'normal'

        # Refresh with existing snapshot -> keep real values & status pills intact
        card.set_loading(True)
        card._render()
        assert card.runtime_text == '● 运行中'
        assert card.install_text == '已安装'
        assert card.source_mode_text == '刷新中…'
        assert card._refresh_btn.cget('text') == '刷新中…'
        assert str(card._refresh_btn.cget('state')) == 'disabled'

        # Finish refresh -> restores idle labels cleanly
        card.update_snapshot(live_snap, loading=False)
        card._render()
        assert card.source_mode_text == '实时模型'
        assert card._refresh_btn.cget('text') == '重新读取'
        assert str(card._refresh_btn.cget('state')) == 'normal'
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_topbar_and_capsule_rail_refreshing_feedback_keeps_stable_width():
    root = _tk_root()
    try:
        top = TopBar(root, on_refresh=lambda: None)
        top.pack()
        root.update_idletasks()
        assert top.refresh_button.text == '立即刷新'
        top.set_refreshing(True)
        assert top.refresh_button.refreshing is True
        assert top.refresh_button.text == '刷新中…'
        locked_w = int(top.refresh_button.cget('width'))
        assert locked_w >= 60
        top.set_refreshing(False)
        assert top.refresh_button.refreshing is False
        assert top.refresh_button.text == '立即刷新'

        rail = CapsuleRail(root, lambda _k: None, 1.0, height=34, scroll=False,
                           single=True, icon='refresh', size=10)
        rail.set_options([('refresh', '刷新')], None)
        rail.pack()
        root.update_idletasks()
        box_before = rail._items['refresh']['box']
        rail.set_busy(True, '刷新中')
        assert rail._busy is True
        assert rail.canvas.itemcget(rail._items['refresh']['label'], 'text') == '刷新中'
        assert rail._items['refresh']['box'] == box_before
        rail.set_busy(False, '刷新')
        assert rail._busy is False
        assert rail.canvas.itemcget(rail._items['refresh']['label'], 'text') == '刷新'
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_canvas_page_preserves_scroll_on_same_scene_show():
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
        page.canvas.yview_moveto(0.35)
        pos_before = page.canvas.yview()[0]
        assert pos_before > 0.1
        # Showing the same active tag must not jump scroll back to 0
        page.show('live')
        assert page.canvas.yview()[0] == pytest.approx(pos_before, abs=0.02)
        # Switching to another tag resets scroll to 0
        page.show('run')
        assert page.canvas.yview()[0] == pytest.approx(0.0, abs=1e-4)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_coordinated_manual_refresh_coalesces_and_avoids_duplicate_tab_refresh(tmp_path):
    app_dir = Path(__file__).resolve().parent.parent
    script = """
import json, threading, time
from unittest.mock import patch
from pathlib import Path
import app as app_mod
from bench_core import Store

tmp_home = Path(%r)
Store(home=tmp_home)
gate = threading.Event()
calls = []

class SlowLiveService:
    def __init__(self, on_refresh=None):
        self._on_refresh = on_refresh
        self._snap = {
            'generated_at': 100.0, 'scan_seconds': 0.01,
            'sources': [], 'agents': [], 'events': [],
            'totals': {'sources': 0, 'running': 0, 'agents': 0, 'live_agents': 0,
                       'tool_calls': 0, 'output_tokens': 0},
            'error': '',
        }
    def start(self): pass
    def stop(self): pass
    def set_paused(self, _paused): pass
    def snapshot(self): return {**self._snap, 'generated_at': time.time()}
    def refresh_once(self):
        calls.append(threading.current_thread().name)
        gate.wait(timeout=1.5)
        if callable(self._on_refresh):
            self._on_refresh(len(calls))

with (patch.object(app_mod, 'APP_HOME', tmp_home),
      patch.object(app_mod, 'Store', lambda read_only=False: Store(home=tmp_home, read_only=read_only)),
      patch('app.LiveAgentService', SlowLiveService)):
    app = app_mod.BenchApp(preview=True, smoke=True)
    app.withdraw()
    try:
        app.select_page('monitor')
        assert app.monitor_page.visible is True
        assert app.monitor_page._data_after is not None

        app.manual_refresh(source='topbar')
        assert app._manual_refresh_inflight is True
        assert app.topbar.refresh_button.refreshing is True
        assert app.agent_page.refresh_chip._busy is True
        gen1 = app._manual_refresh_gen

        app.agent_page.manual_refresh()
        assert app._manual_refresh_gen == gen1
        assert len(calls) == 1

        gate.set()
        for _ in range(30):
            app.update()
            try:
                while True:
                    typ, data = app.events.get_nowait()
                    if typ == 'manual_refresh_done':
                        app._handle_manual_refresh_done(data)
            except Exception:
                pass
            if not app._manual_refresh_inflight:
                break
            time.sleep(0.02)

        assert app._manual_refresh_inflight is False
        assert app.topbar.refresh_button.refreshing is False
        assert app.agent_page.refresh_chip._busy is False

        app._models_refresh_gen = 5
        app.events.put(('models', (4, {'codex': {'agent': 'codex', 'installed': False}})))
        app.poll()
        assert 'codex' not in app.models

        # 1. Re-awakening / focusing the window must not blank-mask or trigger refresh_ui
        refresh_reasons = []
        orig_refresh_ui = app.refresh_ui
        def spy_refresh_ui(reason='switch', force=False):
            refresh_reasons.append((reason, force))
            return orig_refresh_ui(reason=reason, force=force)
        app.refresh_ui = spy_refresh_ui

        app._on_window_unmap(type('E', (), {'widget': app})())
        assert app._window_mapped is False
        app._on_window_map(type('E', (), {'widget': app})())
        assert app._window_mapped is True
        assert app._restore_mask is None
        app._on_window_focus(type('E', (), {'widget': app})())
        app.update()
        assert not any(r == 'activate' for r, _ in refresh_reasons)

        # 2. Clicking active sidebar item is a no-op; switching back to already-rendered tabs skips duplicate refresh
        app.select_page('personalize')
        app.update()
        app.select_page('monitor')
        app.update()
        # Now both 'monitor' and 'personalize' have rendered stamps for current data
        assert 'monitor' in app._page_rendered_stamp
        assert 'personalize' in app._page_rendered_stamp

        mon_calls = []
        pers_calls = []
        orig_mon = app.monitor_page.refresh
        orig_pers = app.personalize_page.refresh
        app.monitor_page.refresh = lambda *a, **kw: (mon_calls.append(1), orig_mon(*a, **kw))[1]
        app.personalize_page.refresh = lambda *a, **kw: (pers_calls.append(1), orig_pers(*a, **kw))[1]

        # Clicking current active page ('monitor') does nothing
        pending_before = app._self_select_pending
        app.select_page('monitor')
        assert app._self_select_pending == pending_before
        assert mon_calls == []

        # Switching to already-rendered 'personalize' and back to 'monitor' with unchanged data skips redundant refresh
        # even when snapshot() emits changing wall-clock generated_at timestamps.
        stamp_before = app.topbar.refresh_label.text
        app.select_page('personalize')
        app.update()
        app.select_page('monitor')
        app.update()
        assert pers_calls == []
        assert mon_calls == []
        assert app.topbar.refresh_label.text == stamp_before

        # Models page also keeps its cached state & timestamp when live snapshot content is unchanged
        app.models = {'codex': {'agent': 'codex', 'installed': True, 'active_model': 'gpt-6.2-sol'}}
        app.select_page('models')
        app.update()
        note_before = app.models_note.get()
        time.sleep(0.05)
        app.sync_models_live()
        assert app.models_note.get() == note_before

        # 3. Switching between agent <-> models keeps tabs horizontal padx constant,
        # lays out model cards across rows (never overlapping row 0), and keeps cards crisp at ss_max.
        padx_monitor = str(app.tabs.grid_info().get('padx'))
        initial_rows = {int(c.grid_info()['row']) for c in app._model_cards.values() if c.grid_info()}
        assert max(initial_rows) > 0
        app.select_page('agent')
        app.update()
        padx_agent = str(app.tabs.grid_info().get('padx'))
        assert padx_agent == padx_monitor
        app.select_page('models')
        app.update()
        assert str(app.tabs.grid_info().get('padx')) == padx_monitor
        first_card = next(iter(app._model_cards.values()))
        first_card._on_configure(type('E', (), {'widget': first_card, 'width': 320, 'height': 390})())
        first_card.update_idletasks()
        assert first_card._surface.ss == first_card._surface.ss_max

        # OverviewScene & PersonalizeScene <Map> events skip redraw when state/width unchanged
        app.personalize_page.scene._width = 900.0
        app.personalize_page.scene.render(force=True)
        pers_render_calls = []
        orig_scene_render = app.personalize_page.scene.render
        app.personalize_page.scene.render = lambda *a, **kw: (pers_render_calls.append(kw.get('force', True)), orig_scene_render(*a, **kw))[1]
        app.personalize_page.scene._on_map()
        assert pers_render_calls == []
        assert hasattr(app, '_page_reveal')
        assert app._page_reveal is not None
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


def test_qoder_reveal_bezier_and_frame_progression():
    from PIL import Image
    import time

    assert UT.QODER_REVEAL_MS == 180
    assert UT.QODER_REVEAL_OFFSET_PX == 8
    assert UT.qoder_reveal_ease(0.0) == 0.0
    assert UT.qoder_reveal_ease(1.0) == 1.0
    early = UT.qoder_reveal_ease(0.25)
    mid = UT.qoder_reveal_ease(0.5)
    assert 0.65 < early < mid < 1.0

    a0, dy0 = UT.reveal_frame_params(0.0, 8)
    a1, dy1 = UT.reveal_frame_params(1.0, 8)
    amid, dymid = UT.reveal_frame_params(0.3, 8)
    assert (a0, dy0) == (0.0, 8)
    assert (a1, dy1) == (1.0, 0)
    assert 0.0 < amid < 1.0 and 0 <= dymid < 8

    root = _tk_root()
    container = tk.Frame(root, width=320, height=200)
    tabs = tk.Frame(container, width=320, height=200)
    page = tk.Frame(tabs, width=320, height=200)
    container.pack()

    # Reduced motion skips transition immediately and executes switch_fn
    called = []
    ctrl_rm = UT.PageRevealController(root, reduced_motion_fn=lambda: True)
    started = ctrl_rm.transition(container, tabs, page, lambda: called.append(1), animate=True)
    assert started is False
    assert called == [1]

    # Synthetic reveal image progression completes smoothly and cleans up
    ctrl = UT.PageRevealController(root, duration_ms=60, reduced_motion_fn=lambda: False)
    img = Image.new('RGB', (120, 80), '#2563EB')
    prev = Image.new('RGB', (120, 80), '#DC2626')
    ctrl.start_from_image(container, page, img, '#FAF8F2', rx=0, ry=0, shift_px=8, prev_img=prev)
    assert ctrl.active is True
    assert ctrl._overlay is not None
    assert ctrl._current_dy > 0
    # _base_img must remain the clean theme background so prior-page pixels never
    # ghost or flash back over the emerging target page.
    assert ctrl._base_img.getextrema() == ((250, 250), (248, 248), (242, 242))
    for _ in range(15):
        root.update()
        if not ctrl.active:
            break
        time.sleep(0.01)
    assert ctrl.active is False

    if sys.platform == 'win32':
        import ctypes
        root.deiconify()
        root.geometry('320x200+80+80')
        root.update()
        ctrl._show_shield('#FAF8F2', 80, 80, 240, 160, prev)
        assert ctrl._shield is not None
        assert ctrl._shield.winfo_ismapped() == 1
        assert ctrl._shield.state() == 'normal'
        outer_hwnd = UT._toplevel_hwnd(ctrl._shield)
        assert ctypes.windll.user32.IsWindowVisible(int(ctrl._shield.winfo_id())) == 1
        assert ctypes.windll.user32.IsWindowVisible(outer_hwnd) == 1
        # keep_shield=True must preserve shield visibility until overlay is painted
        ctrl.start_from_image(container, page, img, '#FAF8F2', rx=0, ry=0, shift_px=8, keep_shield=True)
        assert ctypes.windll.user32.IsWindowVisible(outer_hwnd) == 1
        ctrl._hide_shield()
        assert ctypes.windll.user32.IsWindowVisible(int(ctrl._shield.winfo_id())) == 0
        assert ctypes.windll.user32.IsWindowVisible(outer_hwnd) == 0
        assert ctrl._shield.state() == 'withdrawn'
        root.withdraw()

    ctrl.destroy()
    container.destroy()
