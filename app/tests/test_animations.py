"""Animation craft & performance regression tests aligned with STANDARDS.md."""
import time
import tkinter as tk

import pytest

from ui_agent_cards import AgentConfigCard
from ui_agent_controls import CapsuleRail
from ui_agent_monitor import OverviewScene
from ui_bars import CapsuleTooltip, ease_drawer, ease_out_ui
from ui_source_bar import SourceBar
import ui_theme as T
from ui_widgets import SideDrawer, SoftScrollbar


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_ui_duration_budgets_and_custom_bezier_curves():
    # Sub-300ms UI ceiling (STANDARDS.md)
    assert T.BAR_ENTRANCE_MS <= 300
    assert T.BAR_UPDATE_MS <= 300
    assert T.BAR_PULSE_MS <= 300
    assert T.SCROLL_TRANSITION_MS <= 180
    # Asymmetric drawer timing: close snaps faster than open
    assert T.DRAWER_CLOSE_MS < T.DRAWER_OPEN_MS <= 300
    # Strong ease-out & drawer curves start fast (> linear at t=0.25) and land cleanly
    assert ease_out_ui(0.0) == pytest.approx(0.0, abs=1e-4)
    assert ease_out_ui(0.25) > 0.55
    assert ease_out_ui(1.0) == pytest.approx(1.0, abs=1e-4)
    assert ease_drawer(0.25) > 0.50
    assert ease_drawer(1.0) == pytest.approx(1.0, abs=1e-4)


def test_keyboard_and_hover_controls_have_zero_multi_frame_raster_churn():
    root = _tk_root()
    try:
        bar = SourceBar(root, on_select=lambda _k: None, scale=1.0)
        bar.set_sources(
            [{'key': 'wb', 'label': 'WorkBuddy', 'session_count': 1, 'running_sessions': 1},
             {'key': 'qoder', 'label': 'Qoder', 'session_count': 2, 'running_sessions': 0}],
            active='auto', running=False,
        )
        # No pending multi-frame transition timer on selection or hover
        assert bar._after is None
        assert not bar._transitions
        bar.set_sources(
            [{'key': 'wb', 'label': 'WorkBuddy', 'session_count': 1, 'running_sessions': 1}],
            active='wb', running=False,
        )
        assert bar._after is None and not bar._transitions

        rail = CapsuleRail(root, select=lambda _k: None, scale=1.0)
        rail.set_options([('all', '全部'), ('failed', '失败'), ('running', '运行中')], 'all')
        rail._key(1)
        assert rail._active == 'failed'
        assert rail._after is None and not rail._motions

        card = AgentConfigCard(root, 'codebuddy', scale=1.0)
        card._set_hover(True)
        assert card._fade_after is None
        card._set_hover(False)
        assert card._fade_after is None

        class DummyApp:
            ui_scale = 1.0
        ov = OverviewScene(root, DummyApp())
        ov._width = 1080.0
        ov._render()
        ov._set_hover(0)
        assert not ov._edge_fades
        # Hovering across all 4 cards caches at most one outline per unique card size
        before_photos = len(ov._photos)
        for idx in range(4):
            ov._set_hover(idx)
        assert len(ov._photos) - before_photos <= 2
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_reduced_motion_honored_on_slide_drawer_and_scrollbar(monkeypatch):
    root = _tk_root()
    try:
        monkeypatch.setattr('ui_widgets.system_reduced_motion', lambda: True)
        drawer = SideDrawer(root, width=320)
        done = []
        drawer._slide_to(100, done=lambda: done.append(True))
        assert drawer._after is None
        assert done == [True]

        sb = SoftScrollbar(root, orient='vertical')
        rest = sb._rest_w
        sb._set_hover(True)
        assert sb._anim_after is None
        assert sb._width_now == rest
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_tooltip_uses_warm_window_for_instant_consecutive_shows(monkeypatch):
    root = _tk_root()
    try:
        clock = {'t': 100.0}
        monkeypatch.setattr('ui_bars.time.monotonic', lambda: clock['t'])
        monkeypatch.setattr('ui_bars.system_reduced_motion', lambda: False)
        tip = CapsuleTooltip(root, animated=True)
        # First show animates
        tip.show('第一个提示', 50, 50)
        assert tip._after is not None
        tip.hide()
        # Consecutive show within warm window (0.12s <= 0.30s) skips animation
        clock['t'] = 100.12
        tip.show('第二个提示', 80, 50)
        assert tip._after is None
        tip.destroy()
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
