"""Unit tests for the Sidebar Personalization module (Scheme B), 4 seasons, and weather dress-ups."""
import tkinter as tk

import pytest

from app_shell import NAV_ITEMS, PAGE_META
from ui_cloudy import CLOUDY, DEFAULT_VARIANT
from ui_gauge_weather import CLEAR_DAY
from ui_snowy import SNOWY
from ui_personalize import PREVIEW_LOOP_PERIOD, PersonalizePage, preview_loop_fraction
from ui_precision import ui_icon_photo
import ui_theme as T
from ui_weather_palette import (
    SEASON_META, SEASON_ORDER, WEATHER_META, WEATHER_ORDER, core_colors,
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


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_sidebar_includes_personalize_entry_and_icons():
    keys = [key for key, _label, _icon in NAV_ITEMS]
    assert 'personalize' in keys
    assert ('personalize', '个性化', 'palette') in NAV_ITEMS
    assert 'personalize' in PAGE_META
    assert PAGE_META['personalize'][0] == '个性化'


def test_four_seasons_and_weather_dress_ups_contract_and_wcag():
    assert SEASON_ORDER == ('spring', 'summer', 'autumn', 'winter')
    assert WEATHER_ORDER == ('clear-day', 'cloudy', 'rainy', 'snowy')
    implemented = [k for k in WEATHER_ORDER if WEATHER_META[k]['implemented']]
    reserved = [k for k in WEATHER_ORDER if not WEATHER_META[k]['implemented']]
    assert implemented == ['clear-day', 'cloudy', 'rainy', 'snowy']
    assert reserved == []

    prev_season = T.ACTIVE_SEASON
    prev_weather = T.ACTIVE_WEATHER
    prev_theme = dict(T.ACTIVE_THEME)
    try:
        seen_canvases = set()
        seen_accents = set()
        for season in SEASON_ORDER:
            for weather in (CLEAR_DAY, CLOUDY, 'rainy', SNOWY):
                base = T.apply_weather_palette(weather, season=season)
                assert base == core_colors(weather, {}, season=season)
                assert T.ACTIVE_SEASON == season
                assert _contrast(T.INK, T.BG) >= 4.5
                assert _contrast(T.INK, T.SURFACE) >= 4.5
                assert _contrast(T.MUTED, T.SURFACE) >= 4.5
                assert _contrast(T.FAINT, T.SURFACE) >= 4.5
                assert _contrast(T.SOURCE_SELECTION_INK, T.SOURCE_CHIP_SELECTED) >= 4.5
            seen_canvases.add(T.BG)
            seen_accents.add(T.MONITOR['accent'])
        assert len(seen_canvases) == 4
        assert len(seen_accents) == 4
    finally:
        section = 'theme' if prev_weather == CLEAR_DAY else 'season'
        T.apply_weather_palette(
            prev_weather,
            {section: {k: {'color': v} for k, v in prev_theme.items()}},
            season=prev_season,
        )


def test_personalize_page_scheme_b_enable_only_weather_and_season_selection():
    root = _tk_root()
    try:
        for icon in ('palette', 'sun', 'cloud', 'rain', 'snow', 'leaf'):
            photo = ui_icon_photo(icon, 18, '#355E43')
            assert photo.width() == 18 and photo.height() == 18

        applied = []

        class StubApp:
            ui_scale = 1.0
            _closing = False
            _theme_season = 'spring'
            _weather_mode = 'rainy'
            _cloud_variant = None
            footer_text = tk.StringVar(root, value='')

            def apply_personalization(self, *, season=None, weather=None, cloud_variant=..., layout=None):
                if season is not None:
                    self._theme_season = season
                if weather is not None:
                    self._weather_mode = weather
                if cloud_variant is not ...:
                    self._cloud_variant = cloud_variant
                applied.append((self._theme_season, self._weather_mode, self._cloud_variant))
                page.scene.render()

        stub = StubApp()
        page = PersonalizePage(root, stub)
        page.pack(fill='both', expand=True)
        page.scene._width = 1140.0
        page.scene.render()

        # Single-Canvas architecture: no native child widgets inside scene
        assert not page.scene.winfo_children()
        # No raw aliased oval or polygon items on the scene canvas
        assert not [item for item in page.scene.find_all()
                    if page.scene.type(item) in ('oval', 'polygon')]
        texts = [page.scene.itemcget(item, 'text')
                 for item in page.scene.find_all()
                 if page.scene.type(item) == 'text']
        assert not any('LIVE STAGE' in t for t in texts)
        assert not any('01 ·' in t or '02 ·' in t for t in texts)
        assert not any('OKLCH' in t for t in texts)
        assert any(t == '四季主题色' for t in texts)
        assert any(t == '天气装扮' for t in texts)
        for s_key in SEASON_ORDER:
            assert any(SEASON_META[s_key]['name'] in t for t in texts)
        for w_key in WEATHER_ORDER:
            assert any(WEATHER_META[w_key]['title'] in t for t in texts)
        assert len(page.scene.find_withtag('instrument')) == 2

        # Season, weather, geo-auto sync, and interactive preview controls (no motion sub-variant toggles)
        hit_kinds = {box[4][0] for box in page.scene._hit_boxes}
        assert hit_kinds == {'season', 'weather', 'preview', 'geo'}
        weather_targets = {box[4][1] for box in page.scene._hit_boxes if box[4][0] == 'weather'}
        assert weather_targets == {'clear-day', 'cloudy', 'rainy', SNOWY}
        geo_targets = {box[4][1] for box in page.scene._hit_boxes if box[4][0] == 'geo'}
        assert geo_targets == {'sync_now', 'toggle_auto'}

        # Season selection is independent; weather selection is enable-only with fixed canonical motion
        page.handle_action(('season', 'autumn'))
        assert stub._theme_season == 'autumn'
        assert stub._weather_mode == 'rainy'
        page.handle_action(('weather', 'clear-day'))
        assert stub._weather_mode == 'clear-day'
        assert stub._cloud_variant is None
        page.handle_action(('weather', 'cloudy'))
        assert stub._weather_mode == 'cloudy'
        assert stub._cloud_variant == DEFAULT_VARIANT
        page.handle_action(('weather', 'rainy'))
        assert stub._weather_mode == 'rainy'
        assert stub._cloud_variant is None
        page.handle_action(('weather', SNOWY))
        assert stub._weather_mode == SNOWY
        assert stub._cloud_variant is None
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_personalize_live_stage_3s_zero_to_max_loop(monkeypatch):
    assert PREVIEW_LOOP_PERIOD == pytest.approx(3.0)
    assert preview_loop_fraction(0.0) == 0.0
    assert 0.45 < preview_loop_fraction(1.5) < 0.65
    assert preview_loop_fraction(2.8) == 1.0
    assert preview_loop_fraction(3.0) == 0.0

    root = _tk_root()
    try:
        class StubApp:
            ui_scale = 1.0
            _closing = False
            _theme_season = 'spring'
            _weather_mode = 'rainy'
            _cloud_variant = None
            footer_text = tk.StringVar(root, value='')

            def apply_personalization(self, **_kwargs):
                pass

        clock = {'t': 100.0}
        monkeypatch.setattr('ui_personalize.time.monotonic', lambda: clock['t'])

        stub = StubApp()
        page = PersonalizePage(root, stub)
        page.pack(fill='both', expand=True)
        page.scene._reduced_motion = False
        page.scene._width = 1140.0
        page.scene.reset_preview_loop()
        page.scene.render()

        spd = page.scene._dials['personalize.speed']
        ctx = page.scene._dials['personalize.context']
        assert page.scene.itemcget(spd._texts['value'], 'text') == '0.0'
        assert page.scene.itemcget(ctx._texts['value'], 'text') == '0.0%'

        # Mid-cycle -> advances cleanly toward max and enters warning color >= 80%, keeping canvas image bound
        clock['t'] = 102.75  # 2.75s -> >= 0.88 of 3.0s cycle -> 1.0 (max)
        assert page.scene.advance() is True
        assert spd._shown == pytest.approx(1.0)
        assert ctx._shown == pytest.approx(1.0)
        assert ctx._base is not None and ctx._photo is not None and ctx._item is not None
        assert page.scene.itemcget(ctx._item, 'image') == str(ctx._photo)
        assert page.scene.itemcget(spd._texts['value'], 'text') == '200.0'
        assert page.scene.itemcget(ctx._texts['value'], 'text') == '100.0%'
        assert '高占用' in page.scene.itemcget(ctx._texts['status'], 'text')

        # Exactly 3.0s later -> restarts from 0 and restores non-warning image cleanly
        clock['t'] = 103.0
        assert page.scene.advance() is True
        assert spd._shown == pytest.approx(0.0)
        assert ctx._shown == pytest.approx(0.0)
        assert ctx._base is not None and ctx._photo is not None
        assert page.scene.itemcget(ctx._item, 'image') == str(ctx._photo)
        assert page.scene.itemcget(spd._texts['value'], 'text') == '0.0'
        assert page.scene.itemcget(ctx._texts['value'], 'text') == '0.0%'

        # Same binding holds across Sunny, Cloudy, and Snowy weather switches
        for w_mode in (CLEAR_DAY, CLOUDY, SNOWY):
            stub._weather_mode = w_mode
            stub._cloud_variant = DEFAULT_VARIANT if w_mode == CLOUDY else None
            clock['t'] = 100.0
            page.scene.reset_preview_loop()
            page.scene.render()
            for t_val in (102.75, 103.0):
                clock['t'] = t_val
                assert page.scene.advance() is True
                ctx_w = page.scene._dials['personalize.context']
                assert ctx_w._photo is not None and ctx_w._item is not None
                assert page.scene.itemcget(ctx_w._item, 'image') == str(ctx_w._photo)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()
