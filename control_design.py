"""Read the control board's tagged paint and geometry. No changes are persisted."""
import json
from pathlib import Path
import re
HEX = re.compile(r'#[0-9a-fA-F]{6}')

PAGE = 'Agent Bench · 按钮与窗口控制'
BASELINE = Path(__file__).with_name('controls-baseline.json')
TAG = re.compile(r'\[bench\.ui\.([a-z]+)\]$')
PAINTS = {'action', 'hover', 'pressed', 'winring', 'winhover', 'tray', 'segment'}


def read_controls(objects):
    baseline = json.loads(BASELINE.read_text('utf8'))
    values = {}
    for shape in objects:
        tag = TAG.search(str(shape.get('name', '')))
        if not tag:
            continue
        key = tag[1]
        if key not in PAINTS or key in values or shape.get('type') != 'rect':
            raise ValueError('Unexpected control binding')
        channel = 'stroke' if key == 'winring' else 'fill'
        paints = shape.get(channel+'s')
        if not isinstance(paints, list) or len(paints) != 1 or not isinstance(paints[0], dict):
            raise ValueError('A single paint is required')
        paint = paints[0]
        color = paint.get(channel+'Color')
        if (not isinstance(color, str) or not HEX.fullmatch(color) or
                paint.get(channel+'Opacity', 1) != 1 or paint.get(channel+'ColorGradient') or
                paint.get(channel+'Image')):
            raise ValueError('Use opaque RGB colors')
        values[key] = color.lower()
        if key in ('action', 'winring'):
            corners = [shape.get('r'+str(i), 0) for i in range(1,5)]
            radius = corners[0]
            if type(radius) not in (int,float) or not 0 <= radius <= 14 or corners != [radius]*4:
                raise ValueError('Use uniform corners up to 14px')
            values['winradius' if key == 'winring' else 'radius'] = f'{radius:g}px'
        if key == 'winring':
            width = paint.get('strokeWidth')
            if type(width) not in (int,float) or not 1 <= width <= 4:
                raise ValueError('Focus stroke must be 1–4px')
            values['winwidth'] = f'{width:g}px'
    if set(values) != PAINTS | {'winwidth', 'winradius', 'radius'}:
        raise ValueError('Incomplete control board')
    return {k:v for k,v in values.items() if baseline[k] != v}
