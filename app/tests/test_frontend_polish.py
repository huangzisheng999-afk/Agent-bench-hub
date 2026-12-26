"""Frontend polish regressions: dynamic theming, shell clarity, KPI dedup, Personalize controls & a11y."""
import gc
import tkinter as tk

import pytest

from app_shell import MiniChip, PAGE_META, Sidebar, SidebarButton, TopBar
from ui_agent_monitor import STATUS_FILL, STATUS_ROW_BG
from ui_live_scene import LiveScene
from ui_monitor import CollaborationPage
from ui_personalize import PersonalizePage, WARNING_PREVIEW_FRACTION
from ui_snowy import SNOWY
from ui_source_bar import SourceBar
import ui_theme as T
from ui_weather_palette import WEATHER_META, WEATHER_ORDER


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is not None:
        try:
            if not root.winfo_exists():
                tk._default_root = None
                root = None
        except tk.TclError:
            tk._default_root = None
            root = None
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_dynamic_theme_tokens_update_live_across_components():
    prev_season, prev_weather = T.ACTIVE_SEASON, T.ACTIVE_WEATHER
    root = _tk_root()
    try:
        T.apply_weather_palette('clear-day', season='spring')
        bar = SourceBar(root, on_select=lambda _k: None, scale=1.0)
        assert bar.cget('bg') == T.BG
        spring_bg = T.BG

        T.apply_weather_palette(SNOWY, season='winter')
        assert T.BG != spring_bg
        # Dynamic status maps resolve live T.MONITOR / T.INFO without stale imports
        assert STATUS_FILL['queued'] == T.INFO
        assert STATUS_FILL['completed'] == T.MONITOR['accent_text']
        assert STATUS_ROW_BG['running'] == T.MONITOR['success_wash']
        bar.refresh_theme()
        assert bar.cget('bg') == T.BG
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)
        for child in list(root.winfo_children()):
            child.destroy()


def test_shell_has_no_fake_model_and_supports_keyboard_focus():
    root = _tk_root()
    try:
        for _key, (_title, subtitle) in PAGE_META.items():
            assert ' · ' not in subtitle
            assert not any(w in subtitle for w in ('Personalization', 'Real-Time', 'Agent Monitor'))

        top = TopBar(root, on_refresh=lambda: None)
        assert top.model_label.text == ''
        assert not top.model_label.winfo_manager()
        top.set_model('DeepSeek V4.1 Flash')
        assert top.model_label.text == 'DeepSeek V4.1 Flash'
        assert top.model_label.winfo_manager() == 'pack'
        top.set_model('—')
        assert top.model_label.text == ''
        assert not top.model_label.winfo_manager()

        # Clickable MiniChip and SidebarButton are keyboard-focusable
        chip = MiniChip(root, '立即刷新', command=lambda: None)
        assert str(chip.cget('takefocus')) == '1'
        sbtn = SidebarButton(root, '重置视角', command=lambda: None)
        assert str(sbtn.cget('takefocus')) == '1'

        class DummyApp:
            ui_scale = 1.0
            def select_page(self, _k):
                pass
        sb = Sidebar(root, DummyApp(), command=None)
        texts = [c.cget('text') for c in sb.winfo_children() if isinstance(c, tk.Label)]
        assert 'MONITOR' not in texts
        assert not any('DeepSeek' in t for t in texts)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_weather_meta_has_no_internal_jargon_or_filenames():
    forbidden = ('extreme.svg', '方案 A', '方案 B', '60 FPS', '16 FPS', '唯一固定', '唯一动效')
    for w_key in WEATHER_ORDER:
        info = WEATHER_META[w_key]
        joined = ' '.join(str(info.get(k, '')) for k in ('summary', 'detail', 'badge', 'status'))
        for bad in forbidden:
            assert bad not in joined, f'Found internal copy "{bad}" in {w_key}: {joined}'


def test_live_scene_kpis_deduplicate_speed_footer_metrics():
    root = _tk_root()
    try:
        class DummyApp:
            ui_scale = 1.0
        scene = LiveScene(root, DummyApp())
        scene._width = 1100.0
        view = {
            'running': True,
            'agent_name': 'Codex',
            'model': 'gpt-5',
            'status_text': '生成中',
            'title': '测试任务',
            'elapsed_seconds': 42,
            'idle_seconds': 1,
            'turns': 5,
            'tools': {'finished': 12, 'failed': 1, 'pending': 0, 'categories': []},
            'tokens': {
                'input': 184000, 'output': 154200, 'cached': 2560000,
                'context_used': 184000, 'context_limit': 1000000,
                'context_ratio': 0.184, 'tokens_per_second': 81.2,
                'speed_basis': 'measured', 'context_basis': 'measured',
            },
            'health': {},
        }
        scene.view = view
        scene._render()
        texts = [scene.itemcget(i, 'text') for i in scene.find_all() if scene.type(i) == 'text']
        # Output & cached tokens appear once (in the Speed Gauge footer), never duplicated as extra KPI cards
        assert texts.count('输出 Token') == 0
        assert texts.count('缓存 Token') == 1
        assert texts.count('输出累计') == 1
        for expected in ('轮次', '工具调用', '工具失败', '待完成', '输入 Token', '活跃时长'):
            assert expected in texts
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_personalize_preview_controls_keyboard_and_responsive_reflow():
    root = _tk_root()
    try:
        class StubApp:
            ui_scale = 1.0
            _closing = False
            _theme_season = 'spring'
            _weather_mode = SNOWY
            _cloud_variant = None
            _personalize_paused = False
            _personalize_warning = False
            _personalize_show_tokens = False
            footer_text = tk.StringVar(root, value='')

            def apply_personalization(self, *, season=None, weather=None, cloud_variant=..., layout=None):
                if season is not None:
                    self._theme_season = season
                if weather is not None:
                    self._weather_mode = weather
                page.scene.render()

        stub = StubApp()
        page = PersonalizePage(root, stub)
        page.scene._reduced_motion = False
        page.scene._width = 1140.0
        page.scene.render()

        # Default: surface tokens are collapsed (no hex inspector clutter)
        texts_default = [page.scene.itemcget(i, 'text') for i in page.scene.find_all()
                         if page.scene.type(i) == 'text']
        assert not any(t == '画布' for t in texts_default)

        # Toggle tokens -> expands surface swatches cleanly
        page.handle_action(('preview', 'toggle_tokens'))
        assert page.show_tokens is True
        texts_tok = [page.scene.itemcget(i, 'text') for i in page.scene.find_all()
                     if page.scene.type(i) == 'text']
        assert '画布' in texts_tok and '主色' in texts_tok

        # Toggle warning preview -> pins gauges to >=80% warning state
        page.handle_action(('preview', 'toggle_warning'))
        assert page.preview_warning is True
        assert page.scene._preview_fraction() == pytest.approx(WARNING_PREVIEW_FRACTION)
        ctx = page.scene._dials['personalize.context']
        assert page.scene.itemcget(ctx._texts['value'], 'text') == '88.0%'

        # Toggle pause -> freezes loop
        page.handle_action(('preview', 'toggle_warning'))
        page.handle_action(('preview', 'toggle_pause'))
        assert page.preview_paused is True

        # Keyboard navigation cycles through focusable actions and activates cleanly
        page.scene._on_focus_in()
        assert page.scene._has_focus is True
        first_focus = page.scene._focus_id
        page.scene._move_focus(1)
        assert page.scene._focus_id != first_focus

        # Narrow width reflow stacks cleanly without errors or native widgets
        page.scene._width = 680.0
        page.scene.render()
        assert not page.scene.winfo_children()
        assert len(page.scene.find_withtag('instrument')) == 2
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
        try:
            stub.footer_text = None
        except Exception:
            pass
        gc.collect()


def test_collaboration_empty_state_has_navigation_ctas():
    root = _tk_root()
    try:
        navigated = []

        class StubApp:
            ui_scale = 1.0
            def select_page(self, key):
                navigated.append(key)

        page = CollaborationPage(root, StubApp())
        assert hasattr(page, 'go_monitor_btn') and hasattr(page, 'go_agent_btn')
        page.go_monitor_btn.invoke()
        page.go_agent_btn.invoke()
        assert navigated == ['monitor', 'agent']
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
