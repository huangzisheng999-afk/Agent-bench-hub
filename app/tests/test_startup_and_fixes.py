"""Regression tests for startup animation, Win32 shield cleanup, and chart text separation."""
from __future__ import annotations

import os
import sys
import time
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

import pytest

import ui_startup as US
import ui_theme as T
import ui_transition as UT
from ui_agent_monitor import OverviewScene
from ui_live_scene import LiveScene


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_startup_stage_render_and_overlay_lifecycle():
    from PIL import Image

    root = _tk_root()
    for p in (0.0, 0.35, 1.0):
        img = US.render_splash_stage(380, 310, p, scale=1.0, season='spring', weather='clear-day')
        assert img is not None
        assert img.size == (380, 310)
        assert img.mode == 'RGB'

    # Reduced motion skips immediately without mounting canvas
    ctrl_rm = US.StartupRevealOverlay(root, reduced_motion_fn=lambda: True)
    done_calls = []
    assert ctrl_rm.start(on_done=lambda: done_calls.append(1)) is False
    assert done_calls == [1]
    assert ctrl_rm.active is False

    # Normal startup progression completes Beat 1 -> Beat 2 and cleans up overlay
    root.deiconify()
    root.geometry('480x360+80+80')
    root.update()
    try:
        live = Image.new('RGB', (root.winfo_width(), root.winfo_height()), T.BG)
        finished = []
        ctrl = US.StartupRevealOverlay(
            root, intro_ms=80, exit_ms=60, alpha_ms=40, reduced_motion_fn=lambda: False,
        )
        assert ctrl.start(scale=1.0, live_img=live, on_done=lambda: finished.append(1)) is True
        assert ctrl.active is True
        assert ctrl.phase == 'intro'
        deadline = time.monotonic() + 1.5
        while ctrl.active and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert ctrl.active is False
        assert ctrl.phase == 'idle'
        assert finished == [1]
        assert ctrl._canvas is None
    finally:
        ctrl_rm.destroy()
        root.withdraw()


def test_live_scene_gauge_trend_caption_does_not_overlap_sparkline():
    root = _tk_root()
    scene = LiveScene(root, type('App', (), {'ui_scale': 1.0})())
    scene._width = 560.0
    now_t = time.time()
    pts = [(now_t - 40, 40.0), (now_t - 20, 82.0), (now_t - 5, 76.4)]
    scene._draw_gauge_trend(400.0, 37.0, 104.0, 16.0, pts, T.MONITOR['gauge_primary'], '近 60s · 峰 82')

    text_items = [item for item in scene.find_withtag('content') if scene.type(item) == 'text']
    img_items = [item for item in scene.find_withtag('content') if scene.type(item) == 'image']
    assert len(text_items) == 1
    assert len(img_items) == 1
    tb = scene.bbox(text_items[0])
    ib = scene.bbox(img_items[0])
    assert tb is not None and ib is not None
    # Bottom of caption text must sit strictly above top of sparkline image
    assert tb[3] <= ib[1], f'caption bbox {tb} overlaps sparkline bbox {ib}'
    scene.destroy()


def test_overview_scene_health_card_has_no_text_or_chart_overlap():
    root = _tk_root()
    ov = OverviewScene(root, type('App', (), {'ui_scale': 1.0})())
    ov._width = 1120.0
    now_t = time.time()
    ov.view = {
        '_sample_state': 'ready',
        '_tool_total_known': True,
        'first_response': {'available': True, 'median': 2.7, 'series': [(now_t - 60, 2.4), (now_t, 3.0)]},
        'time': {'model_available': True, 'model_ratio': 15.0, 'tool_available': True, 'tool_ratio': 17.6},
        'speed': {'available': True, 'tokens_per_second': 70.0, 'series': [(now_t - 60, 65.0), (now_t, 70.0)]},
        'cost': {'available': True, 'usd_per_minute': 0.0015, 'total': 0.003, 'series': [(now_t - 60, 0.002), (now_t, 0.001)]},
        'tools': {
            'total': 9, 'success_rate': 66.7, 'failure_rate': 33.3,
            'repeat_rate': 22.2, 'no_effect_rate': 55.6, 'timeout_rate': 0.0,
            'by_category': [{'key': 'filesystem', 'label': '文件', 'count': 4}, {'key': 'terminal', 'label': '终端', 'count': 3}],
        },
        'health': {
            'no_progress_seconds': None, 'error_rate': 25.0, 'anomalies': 5,
            'stalls': 0, 'recoveries': 0, 'loop_state': 'suspected', 'interruptions': 1,
            'series': [(now_t - 60, 0), (now_t - 30, 2), (now_t, 3)],
        },
    }
    ov._render()

    # Check within card 3 (4th card box) that text items never overlap each other or sparkline image
    card_x, card_y, card_w, card_h = ov._card_boxes[3]
    scale = ov._scale
    x0, y0, x1, y1 = card_x * scale, card_y * scale, (card_x + card_w) * scale, (card_y + card_h) * scale
    texts = []
    sparks = []
    for item in ov.find_withtag('content'):
        bbox = ov.bbox(item)
        if not bbox:
            continue
        cx = (bbox[0] + bbox[2]) / 2.0
        cy = (bbox[1] + bbox[3]) / 2.0
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            continue
        if ov.type(item) == 'text':
            texts.append((ov.itemcget(item, 'text'), bbox))
        elif ov.type(item) == 'image':
            # Sparkline image inside card 3 is wide (> 100px) and shorter than card height
            if (bbox[2] - bbox[0]) > 100 and (bbox[3] - bbox[1]) < 40:
                sparks.append(bbox)

    assert len(sparks) == 1
    sb = sparks[0]
    for label, tb in texts:
        # No text inside card 3 may overlap the sparkline bitmap
        horiz = tb[0] < sb[2] and tb[2] > sb[0]
        vert = tb[1] < sb[3] and tb[3] > sb[1]
        assert not (horiz and vert), f'Text {label!r} {tb} overlaps sparkline {sb}'
    ov.destroy()
