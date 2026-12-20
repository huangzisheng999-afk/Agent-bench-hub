"""Automated Design System governance tests: 3-layer tokens, state matrices, and compliance."""
import json
from pathlib import Path
import re
import tkinter as tk

from app_shell import MiniChip, SidebarButton
from rounded_controls import RoundButton
from ui_snowy import SNOWY
import ui_theme as T

APP_DIR = Path(__file__).resolve().parents[1]
DEMO_DIR = APP_DIR.parent
TOKENS_JSON = DEMO_DIR / 'design-tokens.json'

MUTABLE_COLOR_TOKENS = (
    'BG', 'SURFACE', 'SURFACE_ALT', 'BORDER', 'PRIMARY', 'PRIMARY_STRONG',
    'PRIMARY_HOVER', 'PRIMARY_ACTIVE', 'ACCENT_HOVER', 'ON_ACCENT',
    'SIDEBAR_BG', 'APP_BG', 'APP_SURFACE', 'APP_SURFACE_ALT', 'APP_ACCENT',
    'SOURCE_SURFACE', 'SOURCE_CHIP', 'SOURCE_CHIP_SELECTED',
    'SOURCE_CHIP_SELECTED_HOVER', 'SOURCE_CHIP_PRESSED',
    'SOURCE_SELECTION_BORDER', 'SOURCE_SELECTION_INK', 'SOURCE_FOCUS',
    'NAV_ACTIVE', 'NAV_HOVER', 'BUTTON_BG', 'BUTTON_HOVER', 'TABLE_HEAD',
)

GUARDED_COMPONENT_FILES = (
    'app.py',
    'app_shell.py',
    'rounded_controls.py',
    'ui_agent_cards.py',
    'ui_agent_controls.py',
    'ui_agent_monitor.py',
    'ui_live_scene.py',
    'ui_monitor.py',
    'ui_monitor_shared.py',
    'ui_personalize.py',
    'ui_progress.py',
    'ui_run_scene.py',
    'ui_source_bar.py',
)


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_single_canonical_token_scale_and_no_dead_cockpit_table():
    assert not hasattr(T, 'COCKPIT')
    assert not hasattr(T, 'FONT_SIZE_PAGE')
    assert hasattr(T, 'TYPE_PAGE') and T.TYPE_PAGE == 16
    assert hasattr(T, 'RADIUS_CARD') and T.RADIUS_CARD == 14
    assert hasattr(T, 'fit_text') and callable(T.fit_text)


def test_weather_palette_updates_primary_button_and_snowy_needle_tokens():
    prev_season, prev_weather = T.ACTIVE_SEASON, T.ACTIVE_WEATHER
    try:
        T.apply_weather_palette('clear-day', season='spring')
        sunny_primary = T.PRIMARY
        sunny_needle = T.GAUGE['needle']

        T.apply_weather_palette(SNOWY, season='spring')
        assert T.PRIMARY == T.SOURCE_CHIP_SELECTED
        assert T.PRIMARY != sunny_primary
        assert T.ACCENT_HOVER == T.SOURCE_CHIP_SELECTED_HOVER
        assert T.GAUGE['needle'] == T.MONITOR['accent_text']
        assert T.GAUGE['needle'] != sunny_needle
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)


def test_three_layer_design_tokens_json_matches_live_export():
    prev_season, prev_weather = T.ACTIVE_SEASON, T.ACTIVE_WEATHER
    try:
        T.apply_weather_palette(SNOWY, season='spring')
        exported = T.export_design_tokens()
        assert exported['schema'] == 'agent-bench/design-tokens/v1'
        assert set(('primitive', 'semantic', 'component')).issubset(exported)
        assert set(exported['primitive']['seasons']) == {'spring', 'summer', 'autumn', 'winter'}
        assert set(exported['component']['button']['states']) == {
            'default', 'hover', 'pressed', 'focus', 'disabled',
        }
        assert TOKENS_JSON.is_file(), 'Missing generated design-tokens.json'
        saved = json.loads(TOKENS_JSON.read_text(encoding='utf-8'))
        assert saved['schema'] == exported['schema']
        assert saved['primitive']['typography']['scale_pt'] == exported['primitive']['typography']['scale_pt']
        if T._HAS_NOTO:
            assert saved['primitive']['typography']['family'] == exported['primitive']['typography']['family']
        else:
            assert exported['primitive']['typography']['family'] == {
                'ui': 'Microsoft YaHei UI',
                'bold': 'Microsoft YaHei UI',
                'numeric': 'Segoe UI',
                'mono': 'Cascadia Mono',
            }
        assert saved['primitive']['radius'] == exported['primitive']['radius']
        assert saved['component']['button']['states'] == exported['component']['button']['states']
    finally:
        T.apply_weather_palette(prev_weather, season=prev_season)


def test_shared_button_primitives_implement_full_five_state_matrix():
    root = _tk_root()
    try:
        clicks = []
        rb = RoundButton(root, text='测试按钮', command=lambda: clicks.append('rb'))
        assert rb._pressed is False
        rb._press(None)
        assert rb._pressed is True
        rb.configure(state='disabled')
        rb.invoke()
        assert clicks == []

        sb = SidebarButton(root, '目录', command=lambda: clicks.append('sb'))
        assert sb.pressed is False and sb.disabled is False
        sb._press(None)
        assert sb.pressed is True
        sb.set_disabled(True)
        assert sb.disabled is True and sb.pressed is False
        sb._invoke()
        assert clicks == []

        chip = MiniChip(root, '刷新', command=lambda: clicks.append('chip'))
        assert chip.pressed is False and chip.disabled is False
        chip._press(None)
        assert chip.pressed is True
        chip.set_disabled(True)
        assert chip.disabled is True
        chip._invoke()
        assert clicks == []
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
        root.destroy()


def test_guarded_components_have_no_frozen_color_imports_or_stray_hex():
    frozen_pat = re.compile(
        r'from\s+ui_theme\s+import\s+\(?[^)]*\b(?:'
        + '|'.join(MUTABLE_COLOR_TOKENS)
        + r')\b',
        re.DOTALL,
    )
    hex_pat = re.compile(r'#[0-9a-fA-F]{6}\b')
    for fname in GUARDED_COMPONENT_FILES:
        src = (APP_DIR / fname).read_text(encoding='utf-8')
        assert not frozen_pat.search(src), f'Frozen mutable color import in {fname}'
        assert not hex_pat.search(src), f'Hardcoded hex literal in {fname}: {hex_pat.findall(src)}'
