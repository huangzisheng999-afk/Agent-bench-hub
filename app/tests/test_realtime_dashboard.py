"""Unit tests for real-time visualization & operational dashboard upgrades (P0-P2)."""
import time
import tkinter as tk

import pytest

from ui_agent_monitor import OverviewScene
from ui_live_scene import LiveScene
from ui_monitor import MonitorPage
from ui_precision import downsample_series, outline_photo, sparkline_photo


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_downsample_series_preserves_endpoints_and_extrema():
    pts = [(float(i), float(i % 10)) for i in range(200)]
    pts[37] = (37.0, 999.0)
    pts[122] = (122.0, -50.0)
    out = downsample_series(pts, max_points=48)
    assert len(out) <= 48
    assert out[0] == pts[0]
    assert out[-1] == pts[-1]
    ys = [v for _t, v in out]
    assert 999.0 in ys and -50.0 in ys
    # Chronological order preserved
    assert all(out[i][0] <= out[i + 1][0] for i in range(len(out) - 1))


def test_aa_sparkline_and_outline_photo_generation():
    root = _tk_root()
    try:
        pts = [(0.0, 10.0), (10.0, 42.0), (20.0, 88.0), (30.0, 65.0)]
        sp = sparkline_photo(120, 24, pts, '#456E84', '#D8E6F1',
                             threshold=80.0, threshold_color='#B45309')
        assert sp.width() == 120 and sp.height() == 24
        ol = outline_photo(220, 140, 15, '#456E84')
        assert ol.width() == 220 and ol.height() == 140
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_monitor_last_known_good_staleness_and_zero_hidden_polling():
    root = _tk_root()
    try:
        class FlakyService:
            def __init__(self):
                self.fail = False
                self.last_event = time.time() - 5.0

            def snapshot(self):
                if self.fail:
                    raise RuntimeError('collector timeout')
                return {
                    'sources': [{'key': 'wb', 'label': 'WorkBuddy',
                                 'count': 1, 'running_sessions': 1,
                                 'last_event_at': self.last_event}],
                    'agents': [{'id': 'wb:1', 'agent': 'wb', 'agent_label': 'WorkBuddy',
                                'running': True, 'journal': True, 'last_event_at': self.last_event}],
                    'events': [],
                    'totals': {},
                }

        class DummyApp:
            ui_scale = 1.0
            _closing = False
            live_service = FlakyService()

            class runner:
                active = False

            def active_run(self):
                return None

            def stop(self):
                pass

            def monitor_snapshot(self):
                return None

            class monitor_service:
                @staticmethod
                def empty_snapshot():
                    return {}

        app = DummyApp()
        page = MonitorPage(root, app)
        snap1 = page._live_snapshot()
        assert len(snap1['agents']) == 1 and not snap1.get('_stale_fallback')

        # Transient collector exception retains last-known-good snapshot with explicit fallback flag
        app.live_service.fail = True
        snap2 = page._live_snapshot()
        assert len(snap2['agents']) == 1
        assert snap2.get('_stale_fallback') is True
        assert snap2.get('error') == 'RuntimeError'

        # Staleness status distinguishes fresh vs silent >= 30s vs silent >= 120s
        app.live_service.fail = False
        app.live_service.last_event = time.time() - 185.0
        snap3 = page._live_snapshot()
        page._render_sources(snap3)
        assert '已静默 3m' in page._source_bar._status[0]

        # Hiding page cancels background data timer cleanly (0 background polling)
        page.set_visible(True)
        assert page._data_after is not None
        page.set_visible(False)
        assert page._data_after is None
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_live_scene_alert_strip_trend_ring_buffer_and_honest_footer():
    root = _tk_root()
    try:
        class DummyApp:
            ui_scale = 1.0

        scene = LiveScene(root, DummyApp())
        scene._width = 1140.0
        now_t = time.time()

        # Healthy view -> zero alert strip, honest data-age footer + export button
        base_view = {
            'running': True,
            'agent_id': 'wb:1',
            'agent': 'workbuddy',
            'agent_name': 'WorkBuddy',
            'model': 'deepseek-v4.2',
            'status_text': '生成中',
            'title': '正常会话',
            'last_event_at': now_t - 8.0,
            '_poll_ms': 1000,
            'elapsed_seconds': 30,
            'idle_seconds': 8,
            'turns': 3,
            'speed': {'tps': 81.2, 'available': True, 'basis': 'model', 'generating': True,
                      'series': [(now_t - 40, 50.0), (now_t - 20, 75.0), (now_t - 5, 81.2)]},
            'tools': {'total': 10, 'finished': 10, 'success': 10, 'failed': 0, 'pending': 0,
                      'failure_rate': 0.0, 'by_category': []},
            'tokens': {'input': 12000, 'output': 4000, 'cached': 50000,
                       'last_input': 180000, 'context_window': 1000000, 'context_ratio': 0.18},
            'health': {'stalled': False, 'loop_state': 'normal'},
        }
        scene.view = base_view
        scene._record_trend_samples(base_view)
        assert scene._active_alert(base_view) is None
        scene._render()
        texts = [scene.itemcget(i, 'text') for i in scene.find_all() if scene.type(i) == 'text']
        assert any('导出快照 JSON' in t for t in texts)
        assert any('最近数据' in t and '轮询 1s' in t for t in texts)
        assert any('近 60s' in t for t in texts)

        # High-occupancy warning view -> surfaces above-the-fold alert strip
        warn_view = {**base_view, 'tokens': {**base_view['tokens'], 'context_ratio': 0.88}}
        alert = scene._active_alert(warn_view)
        assert alert is not None and alert[0] == 'warning' and '88.0%' in alert[1]
        scene.view = warn_view
        scene._render()
        warn_texts = [scene.itemcget(i, 'text') for i in scene.find_all() if scene.type(i) == 'text']
        assert any('上下文占用 88.0%' in t for t in warn_texts)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_overview_scene_uses_aa_charts_single_point_pill_and_click_filter():
    root = _tk_root()
    try:
        drilled = []

        class DummyApp:
            ui_scale = 1.0

        ov = OverviewScene(root, DummyApp(), on_filter_status=drilled.append)
        ov._width = 1120.0
        now_t = time.time()
        ov.view = {
            '_sample_state': 'ready',
            '_tool_total_known': True,
            'window': '24h',
            'first_response': {'available': True, 'median': 2.5,
                               'series': [(now_t - 60, 2.0), (now_t - 30, 3.0), (now_t, 2.5)]},
            'time': {'model_available': True, 'model_ratio': 15.0,
                     'tool_available': True, 'tool_ratio': 20.0},
            'speed': {'available': True, 'tokens_per_second': 70.0,
                      'series': [(now_t, 70.0)]},  # single point -> pill
            'cost': {'available': True, 'usd_per_minute': 0.0015,
                     'series': [(now_t - 60, 0.002), (now_t, 0.001)]},
            'tools': {'total': 9, 'success': 6, 'failed': 3,
                      'success_rate': 66.7, 'failure_rate': 33.3,
                      'by_category': [{'key': 'filesystem', 'label': '文件', 'count': 5},
                                      {'key': 'terminal', 'label': '终端', 'count': 4}]},
            'health': {'error_rate': 25.0, 'anomalies': 2, 'interruptions': 1,
                       'loop_state': 'suspected',
                       'series': [(now_t - 60, 1), (now_t, 2)]},
        }
        ov._render()
        # Zero jagged native polygons or ovals on OverviewScene
        assert not [item for item in ov.find_all() if ov.type(item) in ('oval', 'polygon')]
        texts = [ov.itemcget(i, 'text') for i in ov.find_all() if ov.type(i) == 'text']
        assert any('单次采样' in t for t in texts)
        # Click-to-filter callbacks registered for failure/error/interrupted metrics
        assert len(ov._buttons) >= 3
        for _x0, _y0, _x1, _y1, cb in ov._buttons:
            cb()
        assert 'failed' in drilled and 'interrupted' in drilled
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
