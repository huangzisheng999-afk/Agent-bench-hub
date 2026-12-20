"""Theme-independent clear-day endpoint for the native precision dials."""
from functools import lru_cache
from math import ceil, hypot
from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw


CLEAR_DAY = 'clear-day'
SUN_PERIOD = 20.0  # One clockwise revolution, with the original update cadence.
SUN_FPS = 12
SUN_STEPS = round(SUN_PERIOD * SUN_FPS)
SUN_CORE_RATIO = 44.5 / 128  # Core diameter including the SVG stroke.
SUN_ORBIT_DIAMETER = 28.0  # Orbiting clear-day tile size (logical px at 272 dial).
SUN_ORBIT_GAP = 9.5  # Radial offset outside the outer edge of the track.
SUN_ACCENT = '#f59e0b'  # Vivid amber sun rays and progress tip.
SUN_CORE_DEFAULTS = ('#fde047', '#f59e0b', '#d97706')
SUN_BEAM = (251, 191, 36)  # Lighter gold from the logo's own gradient.
SUN_BLEND_SWEEP = 52.0  # Degrees of the filled arc immediately behind the sun.
SUN_BLEND_RATIO = 0.55  # Never wash out the leading 45% of a short filled arc.
SUN_PHASE_OFFSET_RING = SUN_STEPS // 16  # 22.5 deg (half a ray pitch) on the ring.
_ASSETS = Path(__file__).resolve().parent / 'assets' / 'weather'


def sun_endpoint(center, endpoint, stroke, ds=1.0):
    """Position the orbiting clear-day emblem outside the outer track rim."""
    cx, cy = center
    sx, sy = endpoint
    length = hypot(sx - cx, sy - cy)
    if not length:
        return sx, sy
    offset = stroke / 2.0 + SUN_ORBIT_GAP * ds
    return sx + (sx - cx) / length * offset, sy + (sy - cy) / length * offset


def transition_start(start, end):
    """Cap the terminal transition by both max degrees and share of the filled arc."""
    filled = start - end
    if filled <= 0:
        return start
    return end + min(SUN_BLEND_SWEEP, filled * SUN_BLEND_RATIO)


def _axial_projection(box, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length2 = dx * dx + dy * dy
    if not length2:
        return None
    left, top, right, bottom = box
    ax, ay = 255 * dx / length2, 255 * dy / length2
    offset = ax * (left - start[0]) + ay * (top - start[1])
    w, h = right - left, bottom - top
    projections = [offset + ax * x + ay * y for x in (0, w) for y in (0, h)]
    # Extend the first and last stops far enough to cover the complete mask.
    pre = max(1, ceil(-min(projections)) + 1)
    post = max(1, ceil(max(projections) - 255) + 1)
    return (w, h), (ax, ay, pre + .5 + offset, 0, 0, .5), pre, post


@lru_cache(maxsize=64)
def _ramp(start_ink, tip_ink):
    start, tip = map(ImageColor.getrgb, (start_ink, tip_ink))
    return bytes(round(a + (b - a) * t / 255)
                 for t in range(256) for a, b in zip(start, tip))


def shade_progress(image, mask, start, end, start_ink, tip_ink):
    """Apply the same clamped, chord-aligned linear ramp as the Penpot stroke."""
    box = mask.getbbox()
    if not box:
        return
    proj = _axial_projection(box, start, end)
    if proj is None:
        return
    size, matrix, pre, post = proj
    colors = _ramp(start_ink, tip_ink)
    strip = Image.frombytes('RGB', (pre + 256 + post, 1),
                           colors[:3]*pre + colors + colors[-3:]*post)
    gradient = strip.transform(size, Image.Transform.AFFINE,
                               matrix, Image.Resampling.BILINEAR)
    image.paste(gradient, box[:2], mask.crop(box))


@lru_cache(maxsize=16)
def _alpha_ramp(peak_alpha):
    return bytes(round(peak_alpha * t / 255) for t in range(256))


def _shade_beam(image, points, start, end, color, peak_alpha):
    """Fade the cylindrical beam smoothly from the sun endpoint to 0 at the pivot."""
    if peak_alpha <= 0:
        return
    mask = Image.new('L', image.size, 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    box = mask.getbbox()
    if not box:
        return
    proj = _axial_projection(box, start, end)
    if proj is None:
        return
    size, matrix, pre, post = proj
    ramp = _alpha_ramp(peak_alpha)
    strip = Image.frombytes('L', (pre + 256 + post, 1),
                            b'\x00' * pre + ramp + bytes([peak_alpha]) * post)
    fade = strip.transform(size, Image.Transform.AFFINE,
                           matrix, Image.Resampling.BILINEAR)
    alpha = ImageChops.multiply(mask.crop(box), fade)
    image.paste(color, box, alpha)


@lru_cache(maxsize=2)
def _layer(name):
    with Image.open(_ASSETS / f'clear-day-{name}.png') as image:
        return image.convert('RGBA')


@lru_cache(maxsize=12)
def _tinted_layer(layer, colors):
    sprite = _layer(layer)
    if layer == 'rays':
        if colors == (SUN_ACCENT,):
            return sprite
        tint = Image.new('RGBA', sprite.size, colors[0])
        tint.putalpha(sprite.getchannel('A'))
        return tint
    if colors == SUN_CORE_DEFAULTS:
        return sprite
    top, bottom, edge = map(ImageColor.getrgb, colors)
    side = sprite.width
    result = Image.new('RGB', sprite.size, edge)
    mask = Image.new('L', sprite.size)
    center, radius = side / 2, side * 18.75 / 128
    ImageDraw.Draw(mask).ellipse((center - radius, center - radius,
                                  center + radius, center + radius), fill=255)
    draw = ImageDraw.Draw(result)
    for y in range(side):
        t = max(0, min(1, ((y + .5) * 128 / side - 43.5) / 41.0))
        draw.line((0, y, side - 1, y), fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    outline = Image.new('RGB', sprite.size, edge)
    outline.paste(result, (0, 0), mask)
    outline.putalpha(sprite.getchannel('A'))
    return outline


@lru_cache(maxsize=2 * SUN_STEPS)
def sun_tile(diameter, phase, design=None):
    """Rotate only the rays, preserving the stationary core and its gradient."""
    stack = (_tinted_layer('rays', design[:1]), _tinted_layer('core', design[1:])) if design else (
             _layer('rays'), _layer('core'))
    rays = stack[0].rotate(-360 * phase / SUN_STEPS, resample=Image.Resampling.BICUBIC)
    rays.alpha_composite(stack[1])
    return rays.resize((diameter, diameter), Image.Resampling.LANCZOS)


def beam_layers(center, endpoint, stroke, *, dense=False):
    """Shared native/board side projection, retaining the old sun-side base."""
    cx, cy = center
    sx, sy = endpoint
    length = hypot(sx - cx, sy - cy)
    if not length:
        return
    px, py = -(sy - cy) / length, (sx - cx) / length
    bands = ((.46, 56), (.30, 88)) if dense else ((.36, 44), (.23, 68))
    for role, (half_width, alpha) in zip(('beam-outer', 'beam-inner'), bands):
        w = stroke * half_width
        dx, dy = px*w, py*w
        yield role, ((cx - dx, cy - dy), (sx - dx, sy - dy),
                     (sx + dx, sy + dy), (cx + dx, cy + dy)), alpha


def paint_clear_day(image, center, endpoint, stroke, phase, ss, *, beam=False,
                    dense=False, demo_style=None, ds=1.0):
    """Orbit the clear-day sun outside the track; beam still aims to progress tip."""
    cx, cy = (coord * ss for coord in center)
    sx, sy = (coord * ss for coord in endpoint)
    if beam:
        for role, points, alpha in beam_layers((cx, cy), (sx, sy), stroke*ss, dense=dense):
            ink = (demo_style or {}).get(role)
            color = ImageColor.getrgb(ink['color']) if ink else SUN_BEAM
            alpha = round(255 * ink['alpha']) if ink else alpha
            _shade_beam(image, points, (cx, cy), (sx, sy), color, alpha)
    ox, oy = sun_endpoint((cx, cy), (sx, sy), stroke * ss, ds * ss)
    diameter = max(1, round(SUN_ORBIT_DIAMETER * ds * ss))
    core = (demo_style or {}).get('sun-core')
    rays = (demo_style or {}).get('sun-rays')
    design = (rays['color'], core['top'], core['bottom'], core['outline']) if core and rays else None
    tile = sun_tile(diameter, phase, design)
    image.paste(tile, (ceil(ox - diameter / 2 - .5),
                       ceil(oy - diameter / 2 - .5)), tile)
