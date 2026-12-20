"""Bound, local-only Penpot properties for the WebView2 instrument pair."""
from copy import deepcopy
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

try:
    import ui_demo_style as ui  # run_demo places the bundled app directory on sys.path.
except ModuleNotFoundError:
    from app import ui_demo_style as ui  # Standalone Penpot checks.

HERE = Path(__file__).resolve().parent
LEGACY_RAIN_PAGE = 'Bench · 卡片流雨与弧缘水花双仪表'
RAIN_PAGE = 'Bench · 风过双表与弧缘汇滴'
SNOW_PAGE = 'Bench · 极简动漫雪落双仪表'
FLOW_BOUNDS = dict(gust=(0, 32), swell=(0, 60), delay=(0, 800), hold=(80, 550))
LEVEL_BOUNDS = dict(streaks=(4,60), speed=(60,400), slant=(0,38), hits=(1,8),
                    beads=(1,6), glide=(10,60), length=(6,35), drips=(1,60))
SNOW_FLOW_BOUNDS = dict(gust=(0, 32), swell=(0, 60), delay=(0, 800), glint=(12, 60))
SNOW_LEVEL_BOUNDS = dict(flakes=(4, 60), crystals=(1, 16), speed=(12, 90), sway=(0, 36),
                         drift=(10, 110), sparkles=(0, 10), sheds=(2, 40))
PAGE = 'Bench · 晴天与多云双仪表'
TAG = re.compile(r'\[bench\.dial\.([a-z-]+)\.([a-z]+)\.([a-z-]+)\]$')


@lru_cache(maxsize=1)
def defaults():
    return json.loads((HERE / 'instrument-design.json').read_text(encoding='utf8'))


@lru_cache(maxsize=1)
def bootstrap():
    # Only read the bundled SVG, never a path or markup supplied by a design.
    from ui_cloudy import VARIANTS, CLOUD_PATH
    svg = ET.parse(HERE / 'app/assets/weather/clear-day.svg')
    rays = svg.find(".//*[@id='Rays']")
    return dict(styles=defaults(), variants=VARIANTS, cloud=CLOUD_PATH,
                rays=' '.join(el.get('d') for el in rays if el.tag.endswith('}path')))


def read_original(blob, page):
    """Original isolated Bench boards: reuse their property-only decoder."""
    if page not in (ui.PAGE_NAME, ui.CLOUD_PAGE):
        return None
    style = ui.read_penpot(BytesIO(blob))
    key = 'cloudy' if page == ui.CLOUD_PAGE else 'clear-day'
    result = deepcopy(defaults()[key])
    palette = style.get('season' if key == 'cloudy' else 'theme', {})
    if palette:
        result['canvas'] = palette['canvas']['color']
    for side in ('speed', 'context'):
        props = result[side]
        if palette:
            props['card'] = dict(color=palette['surface']['color'], border=palette['border']['color'])
            props['track'] = palette['track']
        for role, value in style.get(side, {}).items():
            if role in props:
                props[role] = value
    if key == 'cloudy':
        result['clouds'] = style['clouds']
        result['fps'] = style.get('cloud-motion', {}).get('fps', result['fps'])
    return {key: result}


def board_defaults(rain=False, snow=False):
    if snow:
        return {'snowy': defaults()['snowy']}
    if rain:
        return {'rainy': defaults()['rainy']}
    return {k: v for k, v in defaults().items() if k not in ('rainy', 'snowy')}


def read_instruments(shapes, rain=False, legacy=False, snow=False):
    """Read each bound layer once. Ignore artwork and live measurement strings."""
    result = deepcopy(board_defaults(rain=rain, snow=snow))
    required = {(weather, side, role) for weather, spec in result.items()
                for side in ('speed', 'context') for role in spec[side]}
    if rain:
        required.update(('rainy', level, key) for level in result['rainy']['levels'] for key in LEVEL_BOUNDS)
        if not legacy:
            required.update(('rainy', 'flow', key) for key in FLOW_BOUNDS)
    elif snow:
        required.update(('snowy', level, key) for level in result['snowy']['levels'] for key in SNOW_LEVEL_BOUNDS)
        required.update(('snowy', 'flow', key) for key in SNOW_FLOW_BOUNDS)
    else:
        required.update(('cloudy', v, depth) for v in 'abc' for depth in ('behind', 'front'))
    required.add(('snowy' if snow else 'rainy' if rain else 'cloudy', 'motion', 'fps'))
    required.update((weather, 'paper', 'canvas') for weather in result)
    for item in shapes:
        match = TAG.search(str(item.get('name', '')))
        if not match:
            continue
        key = match.groups()
        if key not in required:
            raise ValueError('Unknown or duplicate dial layer')
        required.remove(key)
        weather, side, role = key
        dest = result[weather]
        kind = item.get('type')
        if (rain or snow) and side == 'flow':
            if kind != 'text':
                raise ValueError('Numeric weather flow setting required')
            bounds = SNOW_FLOW_BOUNDS if snow else FLOW_BOUNDS
            dest['flow'][role] = ui.number(int(ui.shape_text(item).strip()), *bounds[role])
            continue
        if (rain or snow) and side in dest['levels']:
            if kind != 'text':
                raise ValueError('Numeric preset required')
            bounds = SNOW_LEVEL_BOUNDS if snow else LEVEL_BOUNDS
            dest['levels'][side][role] = ui.number(int(ui.shape_text(item).strip()), *bounds[role])
            continue
        if rain and role in ('streak','film','splash','bead','glint','drip','alert'):
            filled = role in ('bead','glint','drip')
            if filled:
                if kind not in ('circle', 'path'):
                    raise ValueError('Invalid rim primitive')
            elif kind != 'path':
                raise ValueError('Invalid rim primitive')
            channel = 'fill' if (filled and item.get('fills')) else 'stroke'
            paint = ui.paint(item, channel+'s')
            if paint.get(channel+'ColorGradient'):
                raise ValueError('Solid color required')
            dest[side][role] = dict(color=ui.color(paint.get(channel+'Color')))
            continue
        if snow and role in ('flake','crystal','drift','shade','sparkle','glint','alert'):
            filled = role in ('flake','drift','glint')
            if filled:
                if kind not in ('circle', 'path'):
                    raise ValueError('Invalid snow primitive')
            elif kind != 'path':
                raise ValueError('Invalid snow primitive')
            channel = 'fill' if (filled and item.get('fills')) else 'stroke'
            paint = ui.paint(item, channel+'s')
            if paint.get(channel+'ColorGradient'):
                raise ValueError('Solid color required')
            dest[side][role] = dict(color=ui.color(paint.get(channel+'Color')))
            continue
        if role == 'canvas':
            if kind != 'rect':
                raise ValueError('Expected paper swatch')
            dest[role] = ui.color(ui.paint(item, 'fills').get('fillColor'))
            continue
        if role in ('period', 'fps', 'label', 'value', 'unit', 'status'):
            if kind != 'text':
                raise ValueError('Text required')
            if role == 'fps':
                dest['fps'] = ui.number(int(ui.shape_text(item).strip()), 24, 60)
            elif role == 'period':
                dest[side][role] = ui.decode(item, role)
            else:
                line = item['content']['children'][0]['children'][0]['children'][0]
                bounds = (26, 35) if role == 'value' else (12, 14)
                size = ui.number(float(line['fontSize']), *bounds)
                weight = ui.number(float(line['fontWeight']), 400, 700)
                if weight not in (400, 500, 600, 700):
                    raise ValueError('Unsupported font weight')
                dest[side][role] = dict(color=ui.color(ui.paint(line, 'fills').get('fillColor')),
                                        size=size, weight=int(weight))
            continue
        if kind != {'card': 'rect', 'sun-core': 'circle', 'hub': 'circle'}.get(role, 'path'):
            raise ValueError('Invalid instrument layer type')
        if role in ('behind', 'front'):
            fill = ui.paint(item, 'fills')
            gradient = fill.get('fillColorGradient')
            top, bottom = (ui.endpoints(gradient) if isinstance(gradient, dict)
                           else (ui.color(fill.get('fillColor')),)*2)
            dest['clouds'][side][role] = dict(
                top=top, bottom=bottom, outline=ui.color(ui.paint(item, 'strokes').get('strokeColor')),
                alpha=ui.number(item.get('opacity', 1), 0, 1)*ui.number(fill.get('fillOpacity', 1), 0, 1))
        else:
            dest[side][role] = ui.decode(item, role)
    if required:
        raise ValueError('Missing dial layers')
    return result
