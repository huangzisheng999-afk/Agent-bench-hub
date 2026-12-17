"""Explicitly imported visual properties for the isolated desktop Demo."""
import json
import math
import re
from pathlib import PurePosixPath
from zipfile import ZipFile


ROLES = {
    'speed': {'card', 'track', 'rim', 'progress', 'major', 'minor', 'needle',
              'hub', 'sun-core', 'sun-rays', 'beam-inner', 'beam-outer', 'period'},
    'context': {'card', 'track', 'rim', 'progress', 'major', 'minor',
                'sun-core', 'sun-rays'},
}
LEGACY_WEATHER_ROLES = {'speed': {'beam-inner', 'beam-outer', 'period'}, 'context': set()}
WEATHER_ROLES = {side: roles | {'rim'} for side, roles in LEGACY_WEATHER_ROLES.items()}
SUNNY_ROLES = {side: roles | {'progress', 'sun-core', 'sun-rays'}
               for side, roles in WEATHER_ROLES.items()}
# Season reference (palette-v2 Spring) and landed weather-specific surfaces.
SEASON_BASE_SPRING = {
    'canvas': '#f8fbf5',
    'surface': '#ffffff',
    'sidebar': '#edf2e6',
    'border': '#cdd9be',
    'source': '#edf2e6',
    'track': '#dee7d3',
}
CLOUDY_COOL_DEFAULTS = {
    'canvas': '#f4f8f7',
    'surface': '#fcfefe',
    'sidebar': '#eaf0ec',
    'border': '#cbd7c6',
    'source': '#eaf0ec',
    'track': '#dce6da',
}
THEME_DEFAULTS = {
    'canvas': '#faf6ee',
    'surface': '#fffdf8',
    'sidebar': '#f3ebdc',
    'border': '#e6dcc9',
    'source': '#f6efe2',
    'track': '#eae3d5',
}
HEX = re.compile(r'^#[0-9a-fA-F]{6}$')
LAYER = re.compile(r'\[bench\.(speed|context|theme)\.([a-z-]+)\]$')
PAGE_NAME = 'Bench Demo · 可编辑双仪表'
BOARD_NAME = 'Bench Demo · Token 与上下文 [bench-demo-gauges-v1]'
CLOUD_PAGE = 'Bench Demo · 多云三版'
CLOUD_BOARD = r'\[bench-cloud-([abc])\]$'
CLOUD_LAYER = re.compile(r'\[bench\.cloud\.([abc])\.(behind|front)\]$')
CLOUD_DEPTHS = {'behind', 'front'}
CLOUD_FPS = 60
CLOUD_FPS_LAYER = '[bench.cloud.motion.fps]'
PALETTE_LAYER = re.compile(r'\[bench\.(season|theme)\.([a-z-]+)\]$')
PALETTE_BOARD = re.compile(r'\[bench-weather-(season|theme)\]$')
PALETTE_SECTIONS = {'season': CLOUDY_COOL_DEFAULTS, 'theme': THEME_DEFAULTS}
STYLE = {}


def value(side, role, key, default):
    return STYLE.get(side, {}).get(role, {}).get(key, default)


def theme_values(style):
    return {role: style.get('theme', {}).get(role, {}).get('color', default)
            for role, default in THEME_DEFAULTS.items()}


def color(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError('请使用 6 位 RGB 颜色。')
    return value.lower()


def number(value, lower, upper):
    if type(value) not in (float, int) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError(f'数值必须介于 {lower} 和 {upper}。')
    return value


def paint(shape, plural):
    values = shape.get(plural)
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        raise ValueError('每个连接图层必须保留一个填充或描边。')
    return values[0]


def shape_text(shape):
    def spans(node):
        if 'text' in node:
            yield node['text']
        for child in node.get('children', ()):
            yield from spans(child)
    label = shape.get('characters')
    return label if isinstance(label, str) else ''.join(spans(shape.get('content', {})))


def decode_cloud_motion(shapes):
    fps_layers = [shape for shape in shapes if shape.get('name','').endswith(CLOUD_FPS_LAYER)]
    if not fps_layers:
        return {}
    if len(fps_layers) != 1:
        raise ValueError('请保留唯一的多云帧率设置。')
    try:
        fps = int(shape_text(fps_layers[0]).strip())
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError('多云帧率必须是 24–60 的整数。') from exc
    return {'cloud-motion': {'fps': number(fps, 24, 60)}}


def decode(shape, role):
    if role == 'period':
        return dict(seconds=number(float(shape_text(shape).strip()), 2, 20))
    if role in {'track', 'rim', 'progress', 'major', 'minor'}:
        stroke = paint(shape, 'strokes')
        if role != 'progress':
            return dict(color=color(stroke.get('strokeColor')))
        width = number(stroke.get('strokeWidth'), 3, 20)
        gradient = stroke.get('strokeColorGradient')
        if gradient is None:
            return dict(color=color(stroke.get('strokeColor')), width=width)
        start, end = endpoints(gradient)
        return dict(color=start, tip=end, width=width)
    f = paint(shape, 'fills')
    if role == 'sun-core':
        outline = color(paint(shape, 'strokes').get('strokeColor'))
        grad = f.get('fillColorGradient')
        if not isinstance(grad, dict):
            c = color(f.get('fillColor'))
            return dict(top=c, bottom=c, outline=outline)
        top, bottom = endpoints(grad)
        return dict(top=top, bottom=bottom, outline=outline)
    if role.startswith('beam-'):
        grad = f.get('fillColorGradient')
        scale = (number(f.get('fillOpacity', 1), 0, 1) *
                 number(shape.get('opacity', 1), 0, 1))
        if isinstance(grad, dict):
            stops = _linear_stops(grad)
            for stop in stops:
                color(stop.get('color'))
                number(stop.get('opacity', 1), 0, 1)
            head = max(stops, key=lambda stop: stop.get('opacity', 1))
            return dict(color=color(head.get('color')),
                        alpha=number(head.get('opacity', 1), 0, 1) * scale)
        return dict(color=color(f.get('fillColor')), alpha=scale)
    out = dict(color=color(f.get('fillColor')))
    if role == 'card':
        out['border'] = color(paint(shape, 'strokes').get('strokeColor'))
    return out


def _linear_stops(gradient):
    stops = gradient.get('stops')
    if gradient.get('type') != 'linear' or not isinstance(stops, list) or len(stops) != 2:
        raise ValueError('请保留两端色的线性渐变。')
    stops = sorted(stops, key=lambda stop: number(stop.get('offset'), 0, 1))
    if [stop['offset'] for stop in stops] != [0, 1]:
        raise ValueError('请将渐变色标保留在渐变的 0% 和 100%。')
    return stops


def endpoints(gradient):
    stops = _linear_stops(gradient)
    if any(stop.get('opacity', 1) != 1 for stop in stops):
        raise ValueError('请将不透明色标保留在渐变的 0% 和 100%。')
    return tuple(color(stop.get('color')) for stop in stops)


def decode_layers(shapes):
    shapes = tuple(shapes)
    named = tuple(s for s in shapes if isinstance(s, dict) and isinstance(s.get('name'), str))
    if (any(CLOUD_LAYER.search(s['name']) for s in named)
            or any(s['name'].endswith(CLOUD_FPS_LAYER) for s in named)
            or any(s['name'].rsplit('[', 1)[-1].startswith('bench.season.') for s in named)):
        result = decode_cloud_motion(named)
        if cloud := [s for s in named if CLOUD_LAYER.search(s['name'])]:
            result.update(decode_cloud_layers(cloud))
        if palettes := [s for s in named if PALETTE_LAYER.search(s['name'])]:
            result.update(decode_palette_layers(palettes))
        return validate_saved(result)
    result = {side: {} for side in ROLES}
    for shape in shapes:
        if not isinstance(shape, dict) or not isinstance(shape.get('name'), str):
            continue
        m = LAYER.search(shape['name'])
        if not m:
            continue
        side, role = m.groups()
        allowed = THEME_DEFAULTS if side == 'theme' else ROLES[side]
        fields = result.setdefault(side, {})
        if role not in allowed or role in fields:
            raise ValueError(f'重复或不支持的连接图层：{shape["name"]}')
        try:
            if side == 'theme':
                kind = 'stroke' if role in {'track', 'border'} else 'fill'
                fields[role] = dict(color=color(paint(shape, kind+'s').get(kind+'Color')))
            else:
                fields[role] = decode(shape, role)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f'{shape["name"]}：{exc}') from exc
    validate_scope(result)
    return result


def decode_palette_layers(shapes):
    palettes = {}
    for shape in shapes:
        tag = PALETTE_LAYER.search(shape.get('name', ''))
        if not tag:
            continue
        scope, role = tag.groups()
        entries = palettes.setdefault(scope, {})
        if role not in PALETTE_SECTIONS[scope] or role in entries:
            raise ValueError(f'重复或不支持的配色图层：{shape["name"]}')
        kind = 'stroke' if role in {'track','border'} else 'fill'
        entries[role] = dict(color=color(paint(shape, kind+'s').get(kind+'Color')))
    return validate_saved(palettes)


def decode_cloud_layers(shapes):
    variants = {}
    for shape in shapes:
        if not isinstance(shape, dict) or not isinstance(shape.get('name'), str):
            continue
        tag = CLOUD_LAYER.search(shape['name'])
        if not tag:
            continue
        variant, depth = tag.groups()
        layers = variants.setdefault(variant, {})
        if depth in layers:
            raise ValueError(f'重复的多云连接图层：{shape["name"]}')
        try:
            fill = paint(shape, 'fills')
            gradient = fill.get('fillColorGradient')
            top, bottom = (endpoints(gradient) if isinstance(gradient, dict)
                           else (color(fill.get('fillColor')),)*2)
            layers[depth] = dict(top=top, bottom=bottom,
                                 outline=color(paint(shape, 'strokes').get('strokeColor')),
                                 alpha=number(shape.get('opacity', 1), 0, 1))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f'{shape["name"]}：{exc}') from exc
    return validate_saved({'clouds': variants})


def validate_scope(style):
    if not isinstance(style, dict):
        raise ValueError('无效的 Demo 样式。')
    if 'clouds' in style:
        variants = style['clouds']
        if not isinstance(variants, dict) or not variants or variants.keys() - {'a', 'b', 'c'}:
            raise ValueError('多云方案必须为 A、B 或 C。')
        for layers in variants.values():
            if not isinstance(layers, dict) or layers.keys() != CLOUD_DEPTHS:
                raise ValueError('请保留方案的前景与后景连接图层。')
    for scope, defaults in PALETTE_SECTIONS.items():
        if scope in style and (not isinstance(style[scope], dict)
                                or style[scope].keys() != defaults.keys()):
            raise ValueError(f'缺少配色连接图层：{scope}。')
    accessory = {*PALETTE_SECTIONS, 'clouds', 'cloud-motion'}
    if style and not set(style) - accessory:
        return
    if set(style) - accessory != set(ROLES):
        raise ValueError('保存的 Demo 样式缺少双表。')
    if not any(all(isinstance(style[side], dict) and style[side].keys() == roles
                   for side, roles in scope.items())
               for scope in (ROLES, SUNNY_ROLES, WEATHER_ROLES, LEGACY_WEATHER_ROLES)):
        raise ValueError('缺少连接图层：请保留该版本画板的全部连接图层。')


def validate_saved(style):
    validate_scope(style)
    if 'cloud-motion' in style:
        motion = style['cloud-motion']
        if (not isinstance(motion, dict) or motion.keys() != {'fps'}
                or type(motion['fps']) is not int):
            raise ValueError('多云帧率必须是 24–60 的整数。')
        number(motion['fps'], 24, 60)
    for layers in style.get('clouds', {}).values():
        for props in layers.values():
            if not isinstance(props, dict) or props.keys() != {'top', 'bottom', 'outline', 'alpha'}:
                raise ValueError('多云图层属性无效。')
            for key in ('top', 'bottom', 'outline'):
                color(props[key])
            number(props['alpha'], 0, 1)
    for scope in PALETTE_SECTIONS:
        for props in style.get(scope, {}).values():
            if not isinstance(props, dict) or set(props) != {'color'}:
                raise ValueError('全局配色仅支持 RGB 颜色。')
            color(props['color'])
    for side in ROLES:
        for role, props in style.get(side, {}).items():
            keys = {'period': {'seconds'}, 'card': {'color', 'border'},
                    'progress': {'color', 'width'}, 'sun-core': {'top', 'bottom', 'outline'},
                    'beam-inner': {'color', 'alpha'}, 'beam-outer': {'color', 'alpha'}}.get(role, {'color'})
            allowed = (keys, keys | {'tip'}) if role == 'progress' else (keys,)
            if not isinstance(props, dict) or set(props) not in allowed:
                raise ValueError('保存的 Demo 样式属性无效。')
            numeric = {'seconds': (2, 20), 'width': (3, 20), 'alpha': (0, 1)}
            for key, prop in props.items():
                if key in numeric:
                    number(prop, *numeric[key])
                else:
                    color(prop)
    return style


def read_penpot(path):
    """Read one specific editable board from a standard Penpot JSON ZIP."""
    with ZipFile(path) as z:
        # Never extract a zip or load image/script payloads.
        def read(info):
            if info.file_size > 2_000_000:
                raise ValueError('设计 JSON 过大。')
            return json.loads(z.read(info))

        manifest = read(z.getinfo('manifest.json'))
        if manifest.get('type') != 'penpot/export-files' or manifest.get('version') != 1:
            raise ValueError('请选择 Penpot 导出的标准 .penpot 文件。')
        members = [(info, PurePosixPath(info.filename).parts) for info in z.infolist()
                   if info.filename.endswith('.json')]
        pages = []
        cloud_pages = []
        for info, p in members:
            if len(p) == 4 and p[0] == 'files' and p[2] == 'pages':
                name = read(info).get('name')
                path = (*p[:3], p[3].removesuffix('.json'))
                if name == PAGE_NAME:
                    pages.append(path)
                elif name == CLOUD_PAGE:
                    cloud_pages.append(path)
        if cloud_pages and not pages:
            if len(cloud_pages) != 1:
                raise ValueError('请保留唯一的多云试验页面。')
            shapes = [read(info) for info, parts in members
                      if len(parts) == 5 and parts[:-1] == cloud_pages[0]]
            tagged_boards = [(s, re.search(CLOUD_BOARD, s.get('name', '')))
                             for s in shapes if s.get('type') == 'frame']
            selected = [(s, m.group(1)) for s, m in tagged_boards if m]
            if sorted(v for _, v in selected) != ['a', 'b', 'c']:
                raise ValueError('请保留 A/B/C 三版试验画板。')
            variants = {}
            for board, variant in selected:
                decoded = decode_cloud_layers(s for s in shapes if s.get('frameId') == board['id'])
                if decoded['clouds'].keys() != {variant}:
                    raise ValueError('多云连接图层不在对应方案里。')
                variants.update(decoded['clouds'])
            motion_shapes = [s for s in shapes if s.get('name', '').endswith(CLOUD_FPS_LAYER)]
            active_board = next(s for s,v in selected if v == 'c')
            if any(s.get('frameId') != active_board['id'] for s in motion_shapes):
                raise ValueError('帧率设置必须在 C 版画板上。')
            result = {'clouds': variants, **decode_cloud_motion(motion_shapes)}
            palette_boards = [(s, PALETTE_BOARD.search(s.get('name', '')))
                              for s in shapes if s.get('type') == 'frame']
            palette_boards = [(s, m.group(1)) for s, m in palette_boards if m]
            if palette_boards:
                if sorted(key for _, key in palette_boards) != ['season', 'theme']:
                    raise ValueError('请保留春季和晴天两套配色画板。')
                for board, key in palette_boards:
                    values = decode_palette_layers(s for s in shapes
                                                   if s.get('frameId') == board['id'])
                    if values.keys() != {key}:
                        raise ValueError('配色连接图层不在对应画板。')
                    result.update(values)
            return validate_saved(result)
        if len(pages) != 1:
            raise ValueError('文件必须有一个「Bench Demo · 可编辑双仪表」页面。')
        shapes = [read(info) for info, parts in members
                  if len(parts) == 5 and parts[:-1] == pages[0]]
        boards = [s for s in shapes if s.get('name') == BOARD_NAME and s.get('type') == 'frame']
        if len(boards) != 1:
            raise ValueError('缺少双仪表连接画板。')
        return decode_layers(s for s in shapes if s.get('frameId') == boards[0]['id'])
