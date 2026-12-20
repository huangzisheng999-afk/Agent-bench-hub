"""Cloudy logo placement and raster composition for the isolated dial pair."""
from dataclasses import dataclass
from functools import lru_cache
from math import cos, pi, radians, degrees
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image, ImageColor
import ui_demo_style
from ui_demo_style import CLOUD_FPS
from ui_vector import polar

CLOUDY = 'cloudy'
ASSETS = Path(__file__).with_name('assets') / 'weather'
# Keep the supplied path, gradient and outline, including its y-translation range.
SVG = ET.parse(ASSETS / 'cloudy.svg').getroot()
_BY_ID = {el.get('id'): el for el in SVG.iter() if el.get('id')}
CLOUD_PATH = _BY_ID['Cloud_2'].get('d')
_gradient = _BY_ID[_BY_ID['Cloud_2'].get('fill')[5:-1]]
TOP, BOTTOM = (stop.get('stop-color') for stop in _gradient)
OUTLINE = _BY_ID['Cloud_2'].get('stroke')
GRAD_Y = tuple(float(_gradient.get(axis)) for axis in ('y1', 'y2'))
CENTER = (64, 64)
PERIOD = 3.0
STEPS = round(CLOUD_FPS * PERIOD)
DEFAULT_VARIANT = 'c'
SUBPIXEL_STEPS = 32


def target_fps():
    return ui_demo_style.STYLE.get('cloud-motion', {}).get('fps', CLOUD_FPS)

# Distance along the arc, radial offset, SVG viewBox width, layer.
# Repeat art direction at longer fills while using the same fixed anchors as it grows.
VARIANTS = {
    'a': ('交错穿插', 166, (
        (18, 5, 41, 'behind'), (57, -1, 35, 'front'),
        (99, -4, 43, 'behind'), (142, 4, 38, 'front'))),
    'b': ('沿外侧掠过', 153, (
        (23, 8, 43, 'behind'), (72, 7, 39, 'front'),
        (125, 7, 44, 'behind'))),
    'c': ('双云叠搭', 112, (
        (24, 7, 47, 'behind'), (40, -1, 39, 'front'),
        (88, 6, 34, 'behind'))),
}


@dataclass(frozen=True)
class Cloud:
    x: float
    y: float
    width: float
    depth: str
    reveal: float


def lift(index, phase, ring=False):
    """The source logo's 0 → -3 → 0 float, with staggered copies."""
    t = phase / STEPS + index * .17 + (.21 if ring else 0)
    return -1.5 * (1 - cos(2 * pi * t))


def layout(variant, center, radius, start, sweep, fraction, scale, phase=0, *, ring=False):
    _, repeat, slots = VARIANTS[variant]
    filled = radians(abs(sweep)) * radius * max(0, min(1, fraction))
    distance_scale = min(1, radius / (112 * scale)) * scale
    icon_scale = min(1, radius / (98 * scale)) * scale
    # On short fills show only the anchors that fit; never squeeze or pile up
    # several copies at the cap. Ease in just after the arc passes an anchor.
    index = 0
    progress = filled / distance_scale
    for band in range(int(progress / repeat) + 1):
        for distance, offset, width, depth in slots:
            distance += repeat * band
            reveal = max(0, min(1, (progress - distance - 5) / 12))
            if not reveal:
                return
            theta = start + degrees(distance * distance_scale / radius) * (1 if sweep > 0 else -1)
            x, y = polar(*center, radius + offset * icon_scale, theta)
            yield Cloud(x, y + lift(index, phase, ring) * width * icon_scale / 128,
                        width * icon_scale, depth, reveal)
            index += 1


@lru_cache(maxsize=2)
def _mask(name):
    with Image.open(ASSETS / f'cloudy-{name}.png') as m:
        return m.convert('L')


@lru_cache(maxsize=96)
def _tile(width, top, bottom, outline):
    fill = _mask('fill')
    edge = _mask('outline')
    a, b = map(ImageColor.getrgb, (top, bottom))
    side = fill.width
    colors = []
    for y in range(side):
        t = max(0, min(1, ((y+.5)*128/side-GRAD_Y[0])/(GRAD_Y[1]-GRAD_Y[0])))
        colors.extend(round(a0+(b0-a0)*t) for a0,b0 in zip(a,b))
    rgb = Image.frombytes('RGB', (1, side), bytes(colors)).resize(fill.size)
    rgb.putalpha(fill)
    stroke = Image.new('RGBA', fill.size, outline)
    stroke.putalpha(edge)
    return Image.alpha_composite(rgb, stroke).resize((width, width), Image.Resampling.LANCZOS)


@lru_cache(maxsize=256)
def _opacity(alpha):
    return [round(i * alpha / 255) for i in range(256)]


@lru_cache(maxsize=192)
def _shifted_tile(width, colors, subpixel):
    """Keep vertical travel smooth even below one logical pixel."""
    tile = _tile(width, *colors)
    if subpixel:
        tile = tile.transform(tile.size, Image.Transform.AFFINE,
                              (1, 0, 0, 0, 1, -subpixel/SUBPIXEL_STEPS),
                              Image.Resampling.BILINEAR)
    return tile, tile.getchannel('A')


def paint(image, clouds, depth, ss, style):
    props = style.get(depth, {})
    colors = tuple(props.get(key, default) for key, default in
                   zip(('top', 'bottom', 'outline'), (TOP, BOTTOM, OUTLINE)))
    for icon in clouds:
        if icon.depth == depth:
            width = max(1, round(icon.width * ss))
            y0 = icon.y * ss - width / 2
            y, subpixel = divmod(round(y0 * SUBPIXEL_STEPS), SUBPIXEL_STEPS)
            tile, mask = _shifted_tile(width, colors, subpixel)
            alpha = round(props.get('alpha', 1) * icon.reveal * 255)
            if alpha != 255:
                mask = mask.point(_opacity(alpha))
            image.paste(tile, (round(icon.x * ss - width / 2), y), mask)
