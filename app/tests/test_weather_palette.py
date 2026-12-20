import json
from pathlib import Path
from zipfile import ZipFile

import ui_demo_style as design
import ui_theme as theme
from ui_cloudy import CLOUDY, OUTLINE, TOP
from ui_gauge_weather import CLEAR_DAY
from ui_weather_palette import core_colors

PACKAGE = Path(__file__).resolve().parent/'fixtures'/'bench-cloudy-c-cool.penpot'


def test_palette_isolation_and_native_defaults():
    current = dict(theme.ACTIVE_THEME)
    was_sunny = theme.ACTIVE_THEME == design.THEME_DEFAULTS
    defaults = design.read_penpot(PACKAGE)
    warning = theme.MONITOR['warning']
    gauge = theme.MONITOR['gauge_primary']
    try:
        assert theme.apply_weather_palette(CLOUDY, defaults) == design.CLOUDY_COOL_DEFAULTS
        assert theme.MONITOR['panel'] == '#fcfefe'
        assert theme.SIDEBAR_BG == '#eaf0ec'
        assert theme.GAUGE['track'] == '#dce6da'
        assert theme.SOURCE_STATUS_SURFACE == '#f4f8f7'
        assert theme.apply_weather_palette(CLEAR_DAY, defaults) == design.THEME_DEFAULTS
        assert theme.MONITOR['panel'] == '#fffdf8'
        assert theme.SIDEBAR_BG == '#f3ebdc'
        assert theme.GAUGE['track'] == '#eae3d5'
        assert theme.SOURCE_STATUS_SURFACE == '#FBF8F1'
        assert theme.MONITOR['warning'] == warning and theme.MONITOR['gauge_primary'] == gauge
        assert (TOP, OUTLINE) == ('#F3F7FE', '#E6EFFC')
    finally:
        section = 'theme' if was_sunny else 'season'
        theme.apply_weather_palette(CLEAR_DAY if was_sunny else CLOUDY,
                                    {section: {k: {'color':v} for k,v in current.items()}})


def test_edited_season_and_sun_native_values_decode_independently(tmp_path):
    archive = tmp_path/'changed.penpot'
    with ZipFile(PACKAGE) as source, ZipFile(archive, 'w') as dest:
        for obj in source.infolist():
            data = source.read(obj)
            if len(obj.filename.split('/')) == 5 and obj.filename.endswith('.json'):
                shape = json.loads(data)
                if shape['name'].endswith('[bench.season.canvas]'):
                    assert shape['type'] == 'rect'
                    shape['fills'][0]['fillColor'] = '#eef5e7'
                elif shape['name'].endswith('[bench.theme.track]'):
                    assert shape['type'] == 'path'
                    shape['strokes'][0]['strokeColor'] = '#e5c8a9'
                data = json.dumps(shape).encode()
            dest.writestr(obj.filename, data)
    returned = design.read_penpot(archive)
    assert core_colors(CLOUDY, returned) == design.CLOUDY_COOL_DEFAULTS | {'canvas':'#eef5e7'}
    assert core_colors(CLEAR_DAY, returned) == design.THEME_DEFAULTS | {'track':'#e5c8a9'}
    assert core_colors(None, returned) == design.SEASON_BASE_SPRING


def test_cloud_is_a_small_cooling_not_a_blue_theme():
    for role, previous in design.SEASON_BASE_SPRING.items():
        red, green, blue = bytes.fromhex(previous[1:])
        r, g, b = bytes.fromhex(core_colors(CLOUDY, {})[role][1:])
        assert b-r > blue-red
        assert max(abs(r-red), abs(g-green), abs(b-blue)) <= 8
