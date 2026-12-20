"""Unit tests for UI and text clarity refinements."""
import tkinter as tk

from ui_precision import (
    Dial, SS_SURFACE, capsule_photo, chevron_photo, diamond_photo, dot_photo,
    layers_icon_photo, ui_icon_photo,
)
from ui_source_bar import SourceBar
from ui_theme import (
    BG, FAINT, FONT, FONT_BOLD, FONT_MEDIUM, FONT_NUM, INK, MUTED, SOURCE_CHIP,
    SOURCE_CHIP_SELECTED, SOURCE_SELECTION_INK, SOURCE_STATUS_INK,
    SOURCE_STATUS_SURFACE, SOURCE_SURFACE, SURFACE, TYPE_AUX, TYPE_CONTROL,
    _HAS_NOTO, has_cjk, make_font, resolve_font_family, text_font_family, ui_font,
)


def _luminance(hex_color):
    hex_color = hex_color.lstrip('#')
    rgb = [int(hex_color[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(fg, bg):
    l1, l2 = _luminance(fg), _luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_text_contrast_and_typography_floor_clear_wcag_aa():
    assert TYPE_AUX >= 10
    assert TYPE_CONTROL >= 10
    assert SS_SURFACE >= 4
    for fg, bg in (
        (INK, BG),
        (INK, SURFACE),
        (INK, SOURCE_CHIP),
        (MUTED, SURFACE),
        (FAINT, SURFACE),
        (FAINT, SOURCE_SURFACE),
        (SOURCE_SELECTION_INK, SOURCE_CHIP_SELECTED),
        (SOURCE_STATUS_INK, SOURCE_STATUS_SURFACE),
    ):
        assert _contrast(fg, bg) >= 4.5, f'{fg} on {bg} contrast too low'


def test_text_font_family_selects_segoe_for_ascii_and_yahei_for_cjk():
    assert text_font_family('Qoder') == FONT_NUM
    assert text_font_family('WorkBuddy AI') == FONT_NUM
    assert text_font_family('18:41:09') == FONT_NUM
    assert text_font_family('deepseek-v4.2-preview · max') == FONT_NUM
    assert text_font_family('—') == FONT_NUM
    assert text_font_family('自动') == FONT
    assert text_font_family('最近事件') == FONT
    assert not has_cjk('deepseek-v4.2-preview · max')
    assert has_cjk('实时监控')


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_global_font_harmony_tabular_figures_and_baseline_consistency():
    assert resolve_font_family(FONT, 'normal') == FONT_MEDIUM
    assert resolve_font_family(FONT_NUM, 'normal') == FONT_MEDIUM
    assert resolve_font_family(FONT, 'bold') == FONT_BOLD
    assert resolve_font_family(FONT_NUM, 'bold') == FONT_BOLD
    assert ui_font(10) == (FONT_MEDIUM, 10)
    assert ui_font(11, 'bold') == (FONT_BOLD, 11, 'bold')

    root = _tk_root()
    try:
        for size in (9, 10, 11, 13, 15, 24):
            reg = make_font(root, family=FONT, size=size, weight='normal')
            bold = make_font(root, family=FONT, size=size, weight='bold')
            # Regular (Medium 500) and Bold (700) share vertical metrics (exact on Noto Sans SC;
            # fallback Windows fonts such as Microsoft YaHei UI may round metrics by 1 px).
            if _HAS_NOTO:
                assert reg.metrics('linespace') == bold.metrics('linespace')
                assert reg.metrics('ascent') == bold.metrics('ascent')
            else:
                assert abs(reg.metrics('linespace') - bold.metrics('linespace')) <= 1
                assert abs(reg.metrics('ascent') - bold.metrics('ascent')) <= 1
            # Strictly tabular figures so live telemetry never jitters or reflows
            assert reg.measure('111,111') == reg.measure('888,888')
            assert bold.measure('111,111') == bold.measure('888,888')

        d = Dial(None, None)
        d.configure(262, mode='dial', maximum=0.02)
        d.set_value(0.018, True)
        size_6char, key_6char, _ = d._value_style('0.0180', 262)
        size_4char, key_4char, _ = d._value_style('81.2', 262)
        assert size_6char <= 20 < size_4char
        assert key_6char == key_4char == 'dial-value'

        # Exercise every supersampled raster icon helper
        assert layers_icon_photo(16, '#355E43').width() == 16
        assert diamond_photo(10, fill='#1B3626', outline='#1B3626').width() == 10
        assert dot_photo(7.5, '#3B6648').width() >= 8
        assert chevron_photo(9, '#242119').width() == 9
        assert capsule_photo(120, 7, '#578266').width() == 120
        for name in ('gauge', 'desktop', 'network', 'chip', 'time', 'speed',
                     'tools', 'health', 'tasks', 'search', 'refresh'):
            assert ui_icon_photo(name, 18, '#355E43').width() == 18

        selected = []
        bar = SourceBar(root, on_select=selected.append, scale=1.0)
        bar.set_sources([
            {'key': 'qoder', 'label': 'Qoder', 'session_count': 2, 'running': True, 'running_sessions': 0},
            {'key': 'workbuddy', 'label': 'WorkBuddy', 'session_count': 1, 'running': True, 'running_sessions': 1},
            {'key': 'workbuddy-ai', 'label': 'WorkBuddy AI', 'session_count': 0, 'running': False, 'running_sessions': 0},
        ], 'auto', False, ('最近事件 18:41:09', '#355E43'))
        bar._width = 1138
        bar._render()

        # No un-antialiased oval dots or raw polygon icons in SourceBar
        assert not [item for item in bar.find_all() if bar.type(item) in ('oval', 'polygon')]
        assert bar.itemcget(bar._status_prefix, 'text') == '最近事件'
        assert bar.itemcget(bar._status_clock, 'text') == '18:41:09'
        assert bar.itemcget(bar._items['qoder']['label'], 'fill') == INK
        assert bar.itemcget(bar._items['auto']['label'], 'fill') == SOURCE_SELECTION_INK

        # Non-clock fallback status stays single-item and visible
        bar.set_sources([], 'auto', False, ('采集异常', '#A44708'))
        bar._render()
        assert bar.itemcget(bar._status_prefix, 'text') == '采集异常'
        assert bar.itemcget(bar._status_clock, 'state') == 'hidden'
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
