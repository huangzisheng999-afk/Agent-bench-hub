"""Snowy weather 2D anime film rendering & physics engine.

Core direction: thin curved snow crust, natural wind-driven snowfall, and
delicate frosted tracks ("弧面薄雪、自然落雪、微霜轨道") inspired by clean
2D animation film aesthetics.

All physics run in a scale-independent canonical 220px dial coordinate frame
with a fixed-cap object pool and an 8-state particle lifecycle:
SPAWN -> FALLING -> CONTACT -> SETTLING -> ACCUMULATED -> SLIDING -> DETACHED -> RECYCLE.
"""
from __future__ import annotations

from functools import lru_cache
from math import atan2, ceil, cos, degrees, hypot, pi, radians, sin, sqrt
from pathlib import Path
import random
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageColor, ImageDraw

from ui_vector import blend, polar

ASSETS = Path(__file__).with_name('assets') / 'weather'
SNOWY_SVG_PATH = ASSETS / 'snowy.svg'

SNOWY = 'snowy'
SNOW_FPS = 60
SNOW_MAX_DT = 0.05
SNOW_SUBSTEP_DT = 0.02

# Snowy auxiliary palette (Scheme B · Glacier Ice Blue, preserving 4-season base character)
SNOW_FROST_BLUE = '#628CA6'   # 冰霜蓝
SNOW_ICE_LIGHT = '#B7D4E3'    # 冰晶浅蓝
SNOW_WHITE = '#FAFCFF'        # 积雪白
SNOW_SHADOW = '#D0E0EC'       # 积雪阴影
SNOW_WARNING_INK = '#A44708'
SNOW_CEL_OUTLINE = '#8FAAC0'  # Crisp subtle 2D cel edge for snow/flake legibility

# Canonical 220 CSS px dial reference geometry
SNOW_REF_DIAMETER = 220.0
SNOW_REF_RADIUS = 94.0
SNOW_REF_STROKE = 11.32
SNOW_REF_INNER_R = SNOW_REF_RADIUS - SNOW_REF_STROKE

SNOW_NODE_COUNT = 49
SNOW_POOL_CAPACITY = 42
SNOW_BASE_PARTICLE_COUNT = 26  # Within 18..35 reference range at 220px
SNOW_MIN_PARTICLE_COUNT = 18
SNOW_MAX_PARTICLE_COUNT = 34

SNOW_MIN_THICK_RATIO = 0.15
SNOW_MAX_THICK_RATIO = 0.39    # Outer protrusion strictly within 15%..40% of track width
SNOW_APEX_CAP_RATIO = 0.34     # Outer snow protrusion over active progress bar
SNOW_INNER_OVERHANG = 1.45     # Slight inner overhang beyond progress bar inner width (canonical px)
SNOW_OUTER_OVERHANG = 1.55     # Minimum outer snow overhang beyond progress bar outer edge (canonical px)

# Hexagonal SVG snowflake endpoint sizing (calm weather marker, not dominant)
SNOW_ENDPOINT_DIAMETER = 21.0  # Logical px at 272px reference dial
SNOW_ENDPOINT_GAP = 7.5        # Radial gap outside outer track rim

# Particle state machine constants
STATE_SPAWN = 'SPAWN'
STATE_FALLING = 'FALLING'
STATE_CONTACT = 'CONTACT'
STATE_SETTLING = 'SETTLING'
STATE_ACCUMULATED = 'ACCUMULATED'
STATE_SLIDING = 'SLIDING'
STATE_DETACHED = 'DETACHED'
STATE_RECYCLE = 'RECYCLE'

VALID_STATES = frozenset((
    STATE_SPAWN, STATE_FALLING, STATE_CONTACT, STATE_SETTLING,
    STATE_ACCUMULATED, STATE_SLIDING, STATE_DETACHED, STATE_RECYCLE,
))

_FROST_SPECK_FRACS = (0.14, 0.31, 0.49, 0.67, 0.84)


def snow_text_ink(*, available=True, warning=False, fallback='#595042',
                  value_default='#242119', warning_ink=SNOW_WARNING_INK):
    """Preserve crisp high-contrast typography across all four seasons."""
    if not available:
        return fallback
    return warning_ink if warning else value_default


def snow_endpoint_position(center, endpoint, stroke, ds=1.0, *, float_dy=0.0):
    """Position the hexagonal snowflake cleanly outside the outer progress rim."""
    cx, cy = center
    sx, sy = endpoint
    length = hypot(sx - cx, sy - cy)
    if not length:
        return sx, sy + float_dy
    offset = stroke / 2.0 + SNOW_ENDPOINT_GAP * ds
    return (
        sx + (sx - cx) / length * offset,
        sy + (sy - cy) / length * offset + float_dy,
    )


# ---------------------------------------------------------------- SVG Loader & Rasterizer
def _tokenize_svg_path(d_str):
    tokens = []
    buf = ''
    for ch in str(d_str or ''):
        if ch in 'MLHVCSQTAZmlhvcsqtaz':
            if buf:
                tokens.append(float(buf))
                buf = ''
            tokens.append(ch)
        elif ch in ' ,\t\r\n':
            if buf:
                tokens.append(float(buf))
                buf = ''
        elif ch == '-' and buf and buf[-1] not in 'eE':
            tokens.append(float(buf))
            buf = ch
        else:
            buf += ch
    if buf:
        tokens.append(float(buf))
    return tokens


def parse_svg_subpaths(d_str, transform=lambda x, y: (x, y)):
    """Parse M/L/Z SVG path string into list of subpaths [(x, y), ...] and closed flags."""
    toks = _tokenize_svg_path(d_str)
    subpaths = []
    cur = []
    closed = False
    cx = cy = sx = sy = 0.0
    cmd = ''
    i = 0
    while i < len(toks):
        if isinstance(toks[i], str):
            cmd = toks[i]
            i += 1
            if cmd in ('Z', 'z'):
                if cur:
                    closed = True
                    cx, cy = sx, sy
                continue
        if cmd in ('M', 'm'):
            if cur:
                subpaths.append((cur, closed))
                cur = []
                closed = False
            nx, ny = toks[i], toks[i + 1]
            cx, cy = (cx + nx, cy + ny) if cmd == 'm' else (nx, ny)
            sx, sy = cx, cy
            cur.append(transform(cx, cy))
            i += 2
            cmd = 'l' if cmd == 'm' else 'L'
        elif cmd in ('L', 'l'):
            nx, ny = toks[i], toks[i + 1]
            cx, cy = (cx + nx, cy + ny) if cmd == 'l' else (nx, ny)
            cur.append(transform(cx, cy))
            i += 2
        else:
            i += 1
    if cur:
        subpaths.append((cur, closed))
    return subpaths


def _load_snowy_svg_spec(svg_path=SNOWY_SVG_PATH):
    """Parse snowy.svg for paths, strokes, fills, and linear gradients."""
    root = ET.parse(svg_path).getroot()
    by_id = {el.get('id'): el for el in root.iter() if el.get('id')}
    grads = {}
    for el in root.iter():
        if el.tag.split('}')[-1] == 'linearGradient':
            gid = el.get('id')
            stops = []
            for st in el:
                if st.tag.split('}')[-1] == 'stop':
                    stops.append((float(st.get('offset', 0.0)), st.get('stop-color')))
            stops.sort(key=lambda pair: pair[0])
            grads[gid] = {
                'x1': float(el.get('x1', 64.0)),
                'y1': float(el.get('y1', 0.0)),
                'x2': float(el.get('x2', 64.0)),
                'y2': float(el.get('y2', 128.0)),
                'stops': tuple(stops),
            }

    def path_info(pid):
        el = by_id[pid]
        fill_attr = str(el.get('fill', ''))
        stroke_attr = str(el.get('stroke', ''))
        fill_grad = grads[fill_attr[5:-1]] if fill_attr.startswith('url(#') else None
        stroke_grad = grads[stroke_attr[5:-1]] if stroke_attr.startswith('url(#') else None
        return {
            'd': el.get('d', ''),
            'fill': None if (not fill_attr or fill_attr == 'none' or fill_grad) else fill_attr,
            'fill_grad': fill_grad,
            'stroke': None if (not stroke_attr or stroke_attr == 'none' or stroke_grad) else stroke_attr,
            'stroke_grad': stroke_grad,
            'stroke_width': float(el.get('stroke-width', 1.0)),
        }

    vb = [float(tok) for tok in str(root.get('viewBox', '0 0 128 128')).split()]
    return {
        'viewbox': float(vb[2]) if len(vb) >= 4 else 128.0,
        'outline': path_info('SnowflakeOutline'),
        'arms': path_info('SnowflakeArms'),
        'core': path_info('SnowflakeCore'),
    }


SNOWY_SVG_SPEC = _load_snowy_svg_spec()


def _stroke_round_subpaths(draw, subpaths, rgba, width):
    r = width / 2.0
    w_i = max(1, int(round(width)))
    for pts, closed in subpaths:
        if len(pts) < 2:
            continue
        draw_pts = pts + [pts[0]] if closed else pts
        draw.line(draw_pts, fill=rgba, width=w_i, joint='curve')
        for px, py in pts:
            draw.ellipse((px - r, py - r, px + r, py + r), fill=rgba)


@lru_cache(maxsize=24)
def _base_snowflake_sprite(tile_px):
    """Supersampled RGBA sprite of the hexagonal snowy.svg emblem."""
    ov = 4
    side = max(16, int(tile_px)) * ov
    scale_k = side / SNOWY_SVG_SPEC['viewbox']
    img = Image.new('RGBA', (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, 'RGBA')

    outline = SNOWY_SVG_SPEC['outline']
    out_subs = parse_svg_subpaths(outline['d'], lambda x, y: (x * scale_k, y * scale_k))
    _stroke_round_subpaths(
        draw, out_subs,
        ImageColor.getrgb(outline['stroke']) + (225,),
        outline['stroke_width'] * scale_k,
    )

    arms = SNOWY_SVG_SPEC['arms']
    arm_subs = parse_svg_subpaths(arms['d'], lambda x, y: (x * scale_k, y * scale_k))
    arm_mask = Image.new('L', (side, side), 0)
    _stroke_round_subpaths(ImageDraw.Draw(arm_mask), arm_subs, 255, arms['stroke_width'] * scale_k)
    grad = arms['stroke_grad']
    c_top = ImageColor.getrgb(grad['stops'][0][1])
    c_bot = ImageColor.getrgb(grad['stops'][-1][1])
    y1, y2 = grad['y1'] * scale_k, grad['y2'] * scale_k
    span = max(1.0, y2 - y1)
    strip = bytearray()
    for py in range(side):
        t = max(0.0, min(1.0, (py + 0.5 - y1) / span))
        strip.extend(round(a + (b - a) * t) for a, b in zip(c_top, c_bot))
    grad_rgb = Image.frombytes('RGB', (1, side), bytes(strip)).resize(
        (side, side), Image.Resampling.NEAREST).convert('RGBA')
    grad_rgb.putalpha(arm_mask)
    img.alpha_composite(grad_rgb)

    core = SNOWY_SVG_SPEC['core']
    core_subs = parse_svg_subpaths(core['d'], lambda x, y: (x * scale_k, y * scale_k))
    if core_subs:
        core_pts = core_subs[0][0]
        draw.polygon(core_pts, fill=ImageColor.getrgb(SNOW_WHITE) + (250,))
        _stroke_round_subpaths(
            draw, core_subs,
            ImageColor.getrgb(core['stroke']) + (235,),
            core['stroke_width'] * scale_k,
        )

    return img.resize((max(8, int(tile_px)), max(8, int(tile_px))), Image.Resampling.LANCZOS)


@lru_cache(maxsize=180)
def snowflake_tile(diameter, angle_deg=0.0):
    """Return rotated supersampled snowflake tile quantized to 0.5-deg bins for 60 FPS cache reuse."""
    diam = max(8, int(round(diameter)))
    # Render at 2x target size before rotating, then downsample for crisp rotated stems
    hi = _base_snowflake_sprite(diam * 2)
    q_deg = (round(float(angle_deg) * 2.0) / 2.0) % 360.0
    if abs(q_deg) > 0.01:
        hi = hi.rotate(-q_deg, resample=Image.Resampling.BICUBIC, expand=False)
    return hi.resize((diam, diam), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------- Wind & Gravity Field
def sample_wind_field(x, y, t, seed_offset=0.0):
    """Continuous low-frequency 2D airflow field (px/s in canonical 220px frame)."""
    p = float(t) + float(seed_offset)
    wx = (
        1.6 * sin(0.31 * p + 0.011 * y)
        + 2.4 * sin(0.53 * p - 0.015 * x + 1.1)
        + 1.1 * cos(0.19 * p + 0.008 * (x + y))
    )
    wy = 0.85 * sin(0.41 * p + 0.014 * x + 0.7)
    return wx, wy


def _arc_angles(start, sweep, count=SNOW_NODE_COUNT):
    return [start + sweep * (i / float(count - 1)) for i in range(count)]


def _gravity_capacity(angle_deg, stroke_c, organic_mod=1.0):
    """Snow capacity over progress arc: lush on top, gentle cap on upper sides, zero at steep bottom."""
    up = sin(radians(angle_deg))
    if up <= -0.18:
        return 0.0
    taper = ((up + 0.18) / 1.18) ** 1.12
    return min(SNOW_MAX_THICK_RATIO * stroke_c,
               SNOW_APEX_CAP_RATIO * stroke_c * (0.30 + 0.70 * taper) * organic_mod)


def _norm_angle_in_arc(angle_deg, start, sweep):
    """Normalize atan2 screen angle into continuous [min_ang, max_ang] around arc midpoint."""
    lo = min(start, start + sweep)
    hi = max(start, start + sweep)
    mid = 0.5 * (lo + hi)
    return mid + (((angle_deg - mid + 180.0) % 360.0) - 180.0)


def _downhill_sign(angle_deg):
    """Return angular step sign (+1 or -1) moving downward (+Y) along the circular arc."""
    # Wait: in polar(cx, cy, r, ang): y = cy - r*sin(ang). Increasing ang increases y iff cos(ang) < 0.
    c = cos(radians(angle_deg))
    if abs(c) < 0.03:
        return 1.0 if angle_deg >= 90.0 else -1.0
    return 1.0 if c < 0.0 else -1.0


def _node_at_angle(state, angle_deg):
    """Interpolate node index and local heightfield metrics for angle_deg."""
    start = state['start']
    sweep = state['sweep']
    u = (angle_deg - start) / sweep
    u_c = max(0.0, min(1.0, u))
    idx_f = u_c * (SNOW_NODE_COUNT - 1)
    i0 = min(SNOW_NODE_COUNT - 2, int(idx_f))
    frac = idx_f - i0
    h0 = state['h'][i0]
    h1 = state['h'][i0 + 1]
    c0 = state['cap'][i0]
    c1 = state['cap'][i0 + 1]
    return idx_f, h0 + (h1 - h0) * frac, c0 + (c1 - c0) * frac


def _deposit_snow(state, angle_deg, mass):
    """Deposit settled snow across nearby nodes with compaction and hard-cap clamping."""
    idx_f, _, _ = _node_at_angle(state, angle_deg)
    center = round(idx_f)
    weights = ((-1, 0.22), (0, 0.56), (1, 0.22))
    hard_cap = SNOW_MAX_THICK_RATIO * state['stroke_c']
    for off, w in weights:
        idx = center + off
        if 0 <= idx < SNOW_NODE_COUNT:
            cap_i = state['cap'][idx]
            if cap_i <= 0.05:
                continue
            headroom = max(0.0, min(hard_cap, cap_i * 1.12) - state['h'][idx])
            gain = mass * w * (headroom / max(0.2, cap_i * 1.12))
            state['h'][idx] = min(hard_cap, state['h'][idx] + gain)
            state['deposit'][idx] = min(1.0, state['deposit'][idx] + 0.14 * w)
            state['compaction'][idx] = min(1.0, state['compaction'][idx] + 0.025 * w)


# ---------------------------------------------------------------- State Machine & Pool
def _new_slot():
    return {
        'state': STATE_RECYCLE,
        'layer': 'near',
        'kind': 'grain',
        'x': 0.0,
        'y': -SNOW_REF_RADIUS,
        'prev_x': 0.0,
        'prev_y': -SNOW_REF_RADIUS,
        'vx': 0.0,
        'vy': 12.0,
        'size': 1.5,
        'v_term': 14.0,
        'drag': 3.2,
        'sway_amp': 4.0,
        'sway_freq': 1.0,
        'sway_phase': 0.0,
        'rot': 0.0,
        'rot_speed': 15.0,
        'alpha': 0.0,
        'target_alpha': 0.75,
        'age': 0.0,
        'max_age': 16.0,
        'state_t': 0.0,
        'arc_ang': 90.0,
        'slide_speed': 0.0,
        'slide_dir': 1.0,
        'no_collide_t': 0.0,
    }


def _spawn_particle(slot, state, *, initial_scatter=False):
    rng = state['rng']
    is_far = rng.random() < 0.28
    slot['state'] = STATE_SPAWN
    slot['layer'] = 'far' if is_far else 'near'
    slot['kind'] = 'crystal'

    span_x = SNOW_REF_RADIUS * 1.12
    slot['x'] = rng.uniform(-span_x, span_x)
    if initial_scatter:
        slot['y'] = rng.uniform(-SNOW_REF_RADIUS * 1.18, SNOW_REF_RADIUS * 0.90)
    else:
        slot['y'] = rng.uniform(-SNOW_REF_RADIUS * 1.18, -SNOW_REF_RADIUS * 0.96)
    slot['prev_x'] = slot['x']
    slot['prev_y'] = slot['y']

    if is_far:
        slot['size'] = rng.uniform(3.8, 5.4)
        slot['v_term'] = rng.uniform(8.5, 13.5)
        slot['sway_amp'] = rng.uniform(2.0, 4.6)
        slot['target_alpha'] = rng.uniform(0.46, 0.66)
    else:
        slot['size'] = rng.uniform(5.8, 9.0)
        slot['v_term'] = rng.uniform(10.5, 20.5)
        slot['sway_amp'] = rng.uniform(2.8, 7.6)
        slot['target_alpha'] = rng.uniform(0.78, 0.96)

    slot['drag'] = rng.uniform(2.2, 4.2)
    slot['sway_freq'] = rng.uniform(0.60, 1.45)
    slot['sway_phase'] = rng.uniform(0.0, 2.0 * pi)
    slot['rot'] = rng.uniform(0.0, 360.0)
    slot['rot_speed'] = rng.uniform(-36.0, 36.0)
    wx, wy = sample_wind_field(slot['x'], slot['y'], state['elapsed'], state['wind_offset'])
    slot['vx'] = wx * 0.5
    slot['vy'] = slot['v_term'] * 0.72 + wy * 0.3
    slot['alpha'] = slot['target_alpha'] * 0.85 if initial_scatter else 0.04
    slot['age'] = 0.0
    slot['max_age'] = rng.uniform(13.0, 22.0)
    slot['state_t'] = 0.0
    slot['arc_ang'] = 90.0
    slot['slide_speed'] = 0.0
    slot['slide_dir'] = 1.0
    slot['no_collide_t'] = 0.0

    # Immediately enter FALLING cleanly without visual snap
    slot['state'] = STATE_FALLING


def _trigger_slide_particle(state, node_idx):
    """Promote one idle slot into SLIDING at an over-threshold snow node on the progress bar."""
    pool = state['pool']
    slot = next((p for p in pool if p['state'] == STATE_RECYCLE), None)
    if slot is None:
        return False
    rng = state['rng']
    ang = state['angles'][node_idx]
    r_surf = SNOW_REF_RADIUS + state['h'][node_idx] * 0.85 + SNOW_OUTER_OVERHANG * 0.6
    px, py = polar(0.0, 0.0, r_surf, ang)
    slot['state'] = STATE_SLIDING
    slot['layer'] = 'near'
    slot['kind'] = 'crystal'
    slot['x'] = px
    slot['y'] = py
    slot['prev_x'] = px
    slot['prev_y'] = py
    slot['vx'] = 0.0
    slot['vy'] = 0.0
    slot['size'] = rng.uniform(3.2, 4.6)
    slot['v_term'] = rng.uniform(13.0, 19.5)
    slot['drag'] = rng.uniform(2.5, 4.0)
    slot['sway_amp'] = rng.uniform(1.8, 3.8)
    slot['sway_freq'] = rng.uniform(0.8, 1.3)
    slot['sway_phase'] = rng.uniform(0.0, 2.0 * pi)
    slot['rot'] = 0.0
    slot['rot_speed'] = rng.uniform(-24.0, 24.0)
    slot['target_alpha'] = rng.uniform(0.75, 0.94)
    slot['alpha'] = slot['target_alpha']
    slot['age'] = 0.0
    slot['max_age'] = 12.0
    slot['state_t'] = 0.0
    slot['arc_ang'] = ang
    slot['slide_speed'] = 0.0
    slot['slide_dir'] = _downhill_sign(ang)
    slot['no_collide_t'] = 0.65
    return True


def create_snow_state(*, start=200.0, sweep=-220.0, seed=101, warm_up=True):
    """Create isolated per-Dial snowfall, heightfield, and snowflake endpoint state."""
    rng = random.Random(int(seed))
    angles = _arc_angles(float(start), float(sweep), SNOW_NODE_COUNT)

    # Smooth organic static node modulation (non-periodic gentle variation)
    raw_noise = [rng.uniform(0.86, 1.14) for _ in range(SNOW_NODE_COUNT)]
    smooth_mod = []
    for i in range(SNOW_NODE_COUNT):
        acc = 0.0
        wsum = 0.0
        for off, w in ((-2, 0.15), (-1, 0.22), (0, 0.26), (1, 0.22), (2, 0.15)):
            j = max(0, min(SNOW_NODE_COUNT - 1, i + off))
            acc += raw_noise[j] * w
            wsum += w
        smooth_mod.append(acc / wsum)

    caps = [_gravity_capacity(a, SNOW_REF_STROKE, m) for a, m in zip(angles, smooth_mod)]
    # Start with a clear thin snow crust (~78% equilibrium -> ~28% of track width at apex)
    h = [c * 0.78 for c in caps]
    compaction = [0.48 if c > 0.0 else 0.0 for c in caps]
    stability = [0.68 if c > 0.0 else 1.0 for c in caps]

    pool = [_new_slot() for _ in range(SNOW_POOL_CAPACITY)]
    state = {
        'seed': int(seed),
        'rng': rng,
        'start': float(start),
        'sweep': float(sweep),
        'stroke_c': SNOW_REF_STROKE,
        'angles': angles,
        'cap': caps,
        'h': h,
        'deposit': [0.35 if c > 0.0 else 0.0 for c in caps],
        'compaction': compaction,
        'stability': stability,
        'slide_pending': [0.0] * SNOW_NODE_COUNT,
        'pool': pool,
        'active_budget': SNOW_BASE_PARTICLE_COUNT,
        'elapsed': 0.0,
        'last_now': None,
        'wind_offset': rng.uniform(0.0, 50.0),
        'slide_cooldown': rng.uniform(1.4, 2.8),
        'ema_paint_ms': 4.0,
        'endpoint_phase': rng.uniform(0.0, 2.0 * pi),
        'endpoint_tilt': 0.0,
        'endpoint_tilt_vel': 0.0,
        'last_frac': None,
        'active_frac': 0.406,
        'height_dirty': True,
    }

    for i in range(SNOW_BASE_PARTICLE_COUNT):
        _spawn_particle(pool[i], state, initial_scatter=True)

    if warm_up:
        for k in range(90):
            _advance_physics_substep(state, 1.0 / 30.0)
        state['last_now'] = None
    return state


def reconfigure_snow_arc(state, start, sweep):
    """Adapt arc span if Dial mode changes without recreating existing snow/particle state."""
    if state is None:
        return
    if abs(state['start'] - start) < 1e-4 and abs(state['sweep'] - sweep) < 1e-4:
        return
    state['start'] = float(start)
    state['sweep'] = float(sweep)
    state['angles'] = _arc_angles(float(start), float(sweep), SNOW_NODE_COUNT)
    state['cap'] = [_gravity_capacity(a, state['stroke_c'], 1.0) for a in state['angles']]
    state['h'] = [min(h_i, c_i * 1.1) for h_i, c_i in zip(state['h'], state['cap'])]
    state['height_dirty'] = True


def _check_arc_collision(slot, state):
    """Detect localized collision between a falling particle and the arc/snow surface."""
    if slot['layer'] != 'near' or slot['no_collide_t'] > 0.0:
        return False

    x, y = slot['x'], slot['y']
    px, py = slot['prev_x'], slot['prev_y']
    r_prev = hypot(px, py)
    r_cur = hypot(x, y)

    max_reach = SNOW_REF_RADIUS + SNOW_MAX_THICK_RATIO * state['stroke_c'] + 1.8
    if max(r_prev, r_cur) < SNOW_REF_INNER_R - 1.8 or min(r_prev, r_cur) > max_reach:
        return False

    start, sweep = state['start'], state['sweep']
    lo_a, hi_a = min(start, start + sweep), max(start, start + sweep)
    ang = _norm_angle_in_arc(degrees(atan2(-y, x)), start, sweep)
    if ang < lo_a or ang > hi_a:
        return False

    u_arc = (ang - start) / sweep
    active_frac = float(state.get('active_frac', 1.0))
    on_progress = 0.04 <= u_arc <= active_frac

    _, h_local, cap_local = _node_at_angle(state, ang)
    r_surf = SNOW_REF_RADIUS + ((SNOW_OUTER_OVERHANG * 0.6 + h_local * 0.72) if on_progress else 0.0)
    rad = radians(ang)
    nx, ny = cos(rad), -sin(rad)  # Outward unit normal
    upwardness = -ny  # > 0 means surface normal faces skyward

    # Case 1: Outer-rim crossing from outside inward
    dot_out = slot['vx'] * nx + slot['vy'] * ny
    if r_prev >= r_surf - 1.3 and r_cur <= r_surf + 0.4 and dot_out < 0.0:
        hx, hy = polar(0.0, 0.0, r_surf, ang)
        speed = hypot(slot['vx'], slot['vy'])
        # Only accumulate snow on the active progress bar; empty inactive track never builds snow
        if on_progress and upwardness > 0.02 and cap_local > 0.08:
            slot['state'] = STATE_CONTACT
            slot['state_t'] = 0.0
            slot['x'], slot['y'] = hx, hy
            slot['prev_x'], slot['prev_y'] = hx, hy
            slot['arc_ang'] = ang
            if h_local < cap_local * 1.12 and speed < 29.0:
                slot['state'] = STATE_SETTLING
                slot['vx'] *= 0.22
                slot['vy'] *= 0.22
            else:
                slot['state'] = STATE_SLIDING
                slot['slide_dir'] = _downhill_sign(ang)
                slot['slide_speed'] = min(14.0, max(2.5, speed * 0.35))
            return True

        if on_progress and upwardness > -0.10 and state['rng'].random() < 0.35:
            slot['state'] = STATE_SLIDING
            slot['state_t'] = 0.0
            slot['x'], slot['y'] = hx, hy
            slot['prev_x'], slot['prev_y'] = hx, hy
            slot['arc_ang'] = ang
            slot['slide_dir'] = _downhill_sign(ang)
            slot['slide_speed'] = max(3.5, speed * 0.45)
            return True

        # Empty track or vertical/downward rim: deflect cleanly outward and keep FALLING (no stick!)
        ox, oy = polar(0.0, 0.0, r_surf + 0.55, ang)
        slot['x'], slot['y'] = ox, oy
        slot['prev_x'], slot['prev_y'] = ox, oy
        slot['vx'] -= dot_out * nx * 1.06
        slot['vy'] -= dot_out * ny * 1.06
        slot['vx'] += nx * 1.2
        slot['no_collide_t'] = 0.70
        return False

    # Case 2: Particle falling inside the inner window approaches lower track wall -> deflect off inner rim
    if r_prev < SNOW_REF_INNER_R - 0.8 and r_cur >= SNOW_REF_INNER_R - 0.6 and dot_out > 0.0:
        ix, iy = polar(0.0, 0.0, SNOW_REF_INNER_R - 0.7, ang)
        slot['x'], slot['y'] = ix, iy
        slot['prev_x'], slot['prev_y'] = ix, iy
        slot['vx'] -= dot_out * nx * 1.08
        slot['vy'] -= dot_out * ny * 1.08
        slot['no_collide_t'] = 0.75
        return False

    return False


def _advance_physics_substep(state, dt):
    rng = state['rng']
    state['elapsed'] += dt
    t = state['elapsed']
    start, sweep = state['start'], state['sweep']
    lo_a, hi_a = min(start, start + sweep), max(start, start + sweep)
    exit_bound = SNOW_REF_RADIUS * 1.22

    # 1. Update heightfield relaxation, compaction, smoothing, and threshold micro-slides
    h = state['h']
    cap = state['cap']
    comp = state['compaction']
    stab = state['stability']
    pend = state['slide_pending']

    # Apply smooth easing of pending slide relief & gentle natural settling
    for i in range(SNOW_NODE_COUNT):
        if pend[i] > 1e-4:
            step_rel = min(pend[i], pend[i] * min(1.0, dt * 4.5) + 0.05 * dt)
            h[i] = max(0.0, h[i] - step_rel)
            pend[i] -= step_rel
            state['height_dirty'] = True
        if h[i] > 0.0:
            h[i] = max(0.0, h[i] - 0.0028 * h[i] * dt)
            comp[i] = max(0.25, comp[i] - 0.015 * dt)
            ratio = h[i] / max(0.20, cap[i]) if cap[i] > 0.05 else 0.0
            stab[i] = max(0.0, min(1.0, 1.05 - 0.88 * ratio))

    # Gentle lateral smoothing keeps the snow crust rounded and continuous
    if SNOW_NODE_COUNT >= 3:
        h_prev = list(h)
        k_diff = min(0.14, 0.55 * dt)
        for i in range(1, SNOW_NODE_COUNT - 1):
            if cap[i] <= 0.05:
                h[i] = 0.0
                continue
            avg_nb = 0.5 * (h_prev[i - 1] + h_prev[i + 1])
            blended = h_prev[i] + (avg_nb - h_prev[i]) * k_diff
            h[i] = max(0.0, min(SNOW_MAX_THICK_RATIO * state['stroke_c'], min(cap[i] * 1.12, blended)))
        state['height_dirty'] = True

    # Occasional stability-threshold micro-slide release on active progress bar
    state['slide_cooldown'] -= dt
    if state['slide_cooldown'] <= 0.0:
        active_frac = float(state.get('active_frac', 1.0))
        candidates = []
        for i in range(2, SNOW_NODE_COUNT - 2):
            u_arc = (state['angles'][i] - start) / sweep
            if u_arc <= active_frac and cap[i] > 0.45 and h[i] >= cap[i] * 0.80:
                tilt_weight = 0.35 + abs(cos(radians(state['angles'][i])))
                candidates.append((stab[i] / tilt_weight, i))
        if candidates:
            candidates.sort(key=lambda pair: pair[0])
            _, pick_i = candidates[rng.randrange(min(3, len(candidates)))]
            drop_mass = min(h[pick_i] * 0.14, cap[pick_i] * 0.15)
            for off, w in ((-1, 0.25), (0, 0.50), (1, 0.25)):
                j = pick_i + off
                if 0 <= j < SNOW_NODE_COUNT:
                    pend[j] += drop_mass * w
            state['compaction'][pick_i] = min(1.0, state['compaction'][pick_i] + 0.08)
            spawned = _trigger_slide_particle(state, pick_i)
            if spawned and rng.random() < 0.45 and pick_i + 1 < SNOW_NODE_COUNT:
                _trigger_slide_particle(state, pick_i + 1)
            state['slide_cooldown'] = rng.uniform(2.2, 3.8)
        else:
            state['slide_cooldown'] = 1.2

    # 2. Advance every active particle through the 8-state machine
    active_falling_target = state['active_budget']
    current_falling = sum(
        1 for p in state['pool']
        if p['state'] in (STATE_SPAWN, STATE_FALLING, STATE_CONTACT, STATE_SETTLING, STATE_DETACHED)
    )

    for slot in state['pool']:
        st = slot['state']
        if st == STATE_RECYCLE:
            if current_falling < active_falling_target and rng.random() < 0.35:
                _spawn_particle(slot, state, initial_scatter=False)
                current_falling += 1
            continue

        slot['age'] += dt
        slot['state_t'] += dt
        slot['no_collide_t'] = max(0.0, slot['no_collide_t'] - dt)
        slot['prev_x'] = slot['x']
        slot['prev_y'] = slot['y']

        if st in (STATE_SPAWN, STATE_FALLING):
            slot['state'] = STATE_FALLING
            slot['sway_phase'] += 2.0 * pi * slot['sway_freq'] * dt
            wx, wy = sample_wind_field(slot['x'], slot['y'], t, state['wind_offset'])
            sway_vx = slot['sway_amp'] * slot['sway_freq'] * cos(slot['sway_phase']) * 1.85
            target_vx = wx + sway_vx
            target_vy = slot['v_term'] + wy
            k = min(1.0, slot['drag'] * dt)
            slot['vx'] += (target_vx - slot['vx']) * k
            slot['vy'] += (target_vy - slot['vy']) * k
            slot['x'] += slot['vx'] * dt
            slot['y'] += slot['vy'] * dt
            slot['rot'] = (slot['rot'] + slot['rot_speed'] * dt) % 360.0

            # Smooth fade in & boundary fade out
            fade_in = min(1.0, slot['age'] / 0.28)
            dist_y = max(0.0, (slot['y'] - SNOW_REF_RADIUS * 0.92) / (SNOW_REF_RADIUS * 0.28))
            fade_out = max(0.0, 1.0 - dist_y)
            slot['alpha'] = slot['target_alpha'] * fade_in * fade_out

            _check_arc_collision(slot, state)

            if (slot['y'] > exit_bound or abs(slot['x']) > exit_bound
                    or slot['age'] > slot['max_age']):
                slot['state'] = STATE_RECYCLE

        elif st == STATE_SETTLING:
            u = min(1.0, slot['state_t'] / 0.24)
            slot['vx'] *= max(0.0, 1.0 - 9.0 * dt)
            slot['vy'] *= max(0.0, 1.0 - 9.0 * dt)
            slot['x'] += slot['vx'] * dt
            slot['y'] += slot['vy'] * dt
            _, h_loc, _ = _node_at_angle(state, slot['arc_ang'])
            r_target = SNOW_REF_RADIUS + h_loc * (1.0 - 0.15 * u)
            hx, hy = polar(0.0, 0.0, r_target, slot['arc_ang'])
            slot['x'] += (hx - slot['x']) * min(1.0, 8.0 * dt)
            slot['y'] += (hy - slot['y']) * min(1.0, 8.0 * dt)
            if u >= 1.0:
                mass = 0.24 + 0.06 * slot['size']
                _deposit_snow(state, slot['arc_ang'], mass)
                state['height_dirty'] = True
                if rng.random() < 0.42:
                    slot['state'] = STATE_ACCUMULATED
                    slot['state_t'] = 0.0
                    slot['size'] = min(2.6, slot['size'] * 0.42)
                else:
                    slot['state'] = STATE_RECYCLE

        elif st == STATE_ACCUMULATED:
            # Tiny adhering crust grain briefly visible on surface before blending away
            _, h_loc, _ = _node_at_angle(state, slot['arc_ang'])
            slot['x'], slot['y'] = polar(0.0, 0.0, SNOW_REF_RADIUS + h_loc * 0.92, slot['arc_ang'])
            life_u = slot['state_t'] / 1.4
            slot['alpha'] = slot['target_alpha'] * max(0.0, 1.0 - life_u)
            if life_u >= 1.0:
                slot['state'] = STATE_RECYCLE

        elif st == STATE_SLIDING:
            # Brief loosen pause (0.14s), then accelerate along downhill tangent
            if slot['state_t'] < 0.14:
                ang_step = 0.0
            else:
                slope = abs(cos(radians(slot['arc_ang'])))
                grav_tan = 36.0 * max(0.28, slope)
                slot['slide_speed'] = min(38.0, slot['slide_speed'] + (grav_tan - 0.55 * slot['slide_speed']) * dt)
                ang_step = slot['slide_dir'] * degrees(slot['slide_speed'] * dt / SNOW_REF_RADIUS)

            slot['arc_ang'] += ang_step
            _, h_loc, _ = _node_at_angle(state, slot['arc_ang'])
            r_slide = SNOW_REF_RADIUS + h_loc * 0.85 + 0.4
            px, py = polar(0.0, 0.0, r_slide, slot['arc_ang'])
            slot['x'], slot['y'] = px, py
            slot['rot'] = (slot['rot'] + slot['rot_speed'] * 0.5 * dt) % 360.0

            # Detach smoothly when reaching equator / steep overhang or open end of arc
            upward = sin(radians(slot['arc_ang']))
            out_of_arc = slot['arc_ang'] <= lo_a + 1.5 or slot['arc_ang'] >= hi_a - 1.5
            if upward <= 0.08 or out_of_arc or slot['state_t'] > 2.2:
                # Preserve exact tangential velocity into DETACHED free-fall!
                rad = radians(slot['arc_ang'])
                tx_dir = -sin(rad) * slot['slide_dir']
                ty_dir = -cos(rad) * slot['slide_dir']
                spd = max(6.0, slot['slide_speed'])
                slot['vx'] = tx_dir * spd + cos(rad) * 1.8
                slot['vy'] = max(4.0, ty_dir * spd)
                slot['state'] = STATE_DETACHED
                slot['state_t'] = 0.0
                slot['no_collide_t'] = 1.0

        elif st == STATE_DETACHED:
            wx, wy = sample_wind_field(slot['x'], slot['y'], t, state['wind_offset'])
            slot['sway_phase'] += 2.0 * pi * slot['sway_freq'] * dt
            target_vx = wx + slot['sway_amp'] * cos(slot['sway_phase'])
            target_vy = slot['v_term'] * 1.15 + wy
            k = min(1.0, slot['drag'] * 0.75 * dt)
            slot['vx'] += (target_vx - slot['vx']) * k
            slot['vy'] += (target_vy - slot['vy']) * k
            slot['x'] += slot['vx'] * dt
            slot['y'] += slot['vy'] * dt
            slot['rot'] = (slot['rot'] + slot['rot_speed'] * dt) % 360.0

            dist_y = max(0.0, (slot['y'] - SNOW_REF_RADIUS * 0.88) / (SNOW_REF_RADIUS * 0.30))
            slot['alpha'] = slot['target_alpha'] * max(0.0, 1.0 - dist_y)
            if slot['y'] > exit_bound or abs(slot['x']) > exit_bound or slot['alpha'] <= 0.02:
                slot['state'] = STATE_RECYCLE


def step_snow_state(state, now, *, visible, reduced_motion, available,
                    mode='dial', target_frac=0.0, shown_frac=None):
    """Advance snow particle pool, heightfield equilibrium, and snowflake sway on independent clock.

    Returns (need_repaint, timer_active).
    """
    if state is None:
        return False, False
    if reduced_motion or not available:
        state['last_now'] = None
        state['last_frac'] = target_frac if available else None
        return False, False
    if not visible:
        state['last_now'] = None
        return False, False

    dt = 0.0
    if state['last_now'] is not None:
        raw = float(now) - state['last_now']
        if 0.0 <= raw < 0.25:
            dt = min(SNOW_MAX_DT, raw)
    state['last_now'] = float(now)

    # Dynamic adaptive budget based on smoothed render time
    ema_ms = state.get('ema_paint_ms', 4.0)
    if ema_ms > 12.0 and state['active_budget'] > SNOW_MIN_PARTICLE_COUNT:
        state['active_budget'] -= 1
    elif ema_ms < 7.0 and state['active_budget'] < SNOW_BASE_PARTICLE_COUNT:
        state['active_budget'] += 1

    # Snowflake endpoint gentle posture spring when data changes
    frac = max(0.0, min(1.0, float(target_frac or 0.0)))
    state['active_frac'] = max(0.0, min(1.0, float(frac if shown_frac is None else shown_frac)))
    prev_frac = state['last_frac']
    if prev_frac is not None:
        df = frac - prev_frac
        if abs(df) > 1e-4:
            sign = 1.0 if mode == 'dial' else 0.85
            state['endpoint_tilt_vel'] += max(-90.0, min(90.0, -df * 140.0 * sign))
    state['last_frac'] = frac

    if dt > 0.0:
        rem = dt
        while rem > 1e-5:
            sub = min(SNOW_SUBSTEP_DT, rem)
            _advance_physics_substep(state, sub)
            # Critically damped spring back toward 0-deg upright posture for snowflake tip
            k_spr = 28.0
            damp = 2.0 * sqrt(k_spr)
            acc_t = -k_spr * state['endpoint_tilt'] - damp * state['endpoint_tilt_vel']
            state['endpoint_tilt_vel'] += acc_t * sub
            state['endpoint_tilt'] = max(-14.0, min(14.0, state['endpoint_tilt'] + state['endpoint_tilt_vel'] * sub))
            rem -= sub
        return True, True

    return False, True


# ---------------------------------------------------------------- Layer Renderers (L1..L8)
def _draw_arc_mask(size_px, cx, cy, outer_r, stroke_px, start, end,
                   *, cap_start=True, cap_end=True):
    mask = Image.new('L', (size_px, size_px), 0)
    if abs(end - start) < 1e-4 or stroke_px <= 0.5:
        return mask
    draw = ImageDraw.Draw(mask)
    box = (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r)
    draw.arc(box, start=-start, end=-end, fill=255, width=max(1, int(round(stroke_px))))
    cap_r = stroke_px / 2.0
    mid_r = outer_r - cap_r
    for angle, enabled in ((start, cap_start), (end, cap_end)):
        if not enabled:
            continue
        px, py = polar(cx, cy, mid_r, angle)
        draw.ellipse((px - cap_r, py - cap_r, px + cap_r, py + cap_r), fill=255)
    return mask


def paint_snow_track_frost(image, center, track_r, stroke, start, sweep, track_color,
                           rim_color, ss, ds):
    """L2: Add subtle frost shading + ultra-thin frost-white outer rim to the base track (static, cached in _base)."""
    cx, cy = (coord * ss for coord in center)
    outer_r = track_r * ss
    stroke_px = stroke * ss
    size_px = image.width

    track_mask = _draw_arc_mask(size_px, cx, cy, outer_r, stroke_px,
                                start, start + sweep, cap_start=True, cap_end=True)
    bbox = track_mask.getbbox()
    if bbox:
        bx0, by0, bx1, by1 = bbox
        bh = max(1, by1 - by0)
        bw = max(1, bx1 - bx0)
        # Subtle vertical frost variation (upper skyward half slightly cooler frost-lit, lower subtly shadowed)
        top_tint = ImageColor.getrgb(blend(track_color, SNOW_WHITE, 0.22))
        bot_tint = ImageColor.getrgb(blend(track_color, SNOW_SHADOW, 0.14))
        strip = bytearray()
        for row in range(bh):
            t = row / float(max(1, bh - 1))
            # Mild smooth S-curve from cool frosty top to soft muted bottom
            e = t * t * (3.0 - 2.0 * t)
            strip.extend(round(a + (b - a) * e) for a, b in zip(top_tint, bot_tint))
        frost_rgb = Image.frombytes('RGB', (1, bh), bytes(strip)).resize(
            (bw, bh), Image.Resampling.NEAREST)
        image.paste(frost_rgb, (bx0, by0), track_mask.crop(bbox))

    # Ultra-thin frost-white outer rim sitting flush along outer edge of track_r
    draw = ImageDraw.Draw(image, 'RGBA')
    outer_rim_col = ImageColor.getrgb(blend(SNOW_WHITE, SNOW_ICE_LIGHT, 0.24)) + (232,)
    rim_w = max(1, int(round(1.1 * ds * ss)))
    r_out_edge = outer_r + rim_w * 0.72
    box_out = (cx - r_out_edge, cy - r_out_edge, cx + r_out_edge, cy + r_out_edge)
    draw.arc(box_out, start=-start, end=-(start + sweep), fill=outer_rim_col, width=rim_w)

    # Subtle frosty inner rim preserving neutral geometry
    inner_rim_col = ImageColor.getrgb(blend(rim_color, SNOW_ICE_LIGHT, 0.26)) + (235,)
    r_in_edge = outer_r - stroke_px - 1.1 * ds * ss
    in_w = max(1, int(round(1.0 * ds * ss)))
    box_in = (cx - r_in_edge, cy - r_in_edge, cx + r_in_edge, cy + r_in_edge)
    draw.arc(box_in, start=-start, end=-(start + sweep), fill=inner_rim_col, width=in_w)
    r_cap = in_w / 2.0
    mid_in = r_in_edge - in_w / 2.0
    for ang in (start, start + sweep):
        px, py = polar(cx, cy, mid_in, ang)
        draw.ellipse((px - r_cap, py - r_cap, px + r_cap, py + r_cap), fill=inner_rim_col)


@lru_cache(maxsize=24)
def _cached_snow_progress_patch(size_px, cx_q, cy_q, outer_r_q, stroke_q,
                                start_q, sweep_q, frac_q, color, warning, ds_q, ss):
    """Cache L3+L4 progress arc patch (season hue + ice-blue blend + frost flecks)."""
    cx = cx_q / 4.0
    cy = cy_q / 4.0
    outer_r = outer_r_q / 4.0
    stroke_px = stroke_q / 4.0
    start = start_q / 100.0
    sweep = sweep_q / 100.0
    frac = frac_q / 10000.0
    ds = ds_q / 100.0
    end = start + sweep * frac
    mid_r = outer_r - stroke_px / 2.0

    mask = _draw_arc_mask(size_px, cx, cy, outer_r, stroke_px, start, end,
                          cap_start=True, cap_end=True)
    bbox = mask.getbbox()
    if not bbox:
        return None
    pad = max(2, round(2 * ds * ss))
    bx0 = max(0, bbox[0] - pad)
    by0 = max(0, bbox[1] - pad)
    bx1 = min(size_px, bbox[2] + pad)
    by1 = min(size_px, bbox[3] + pad)
    bw, bh = bx1 - bx0, by1 - by0
    mask_crop = mask.crop((bx0, by0, bx1, by1))

    if warning:
        start_ink = color
        tip_ink = blend(color, SNOW_FROST_BLUE, 0.14)
    else:
        start_ink = blend(color, SNOW_FROST_BLUE, 0.18)
        tip_ink = blend(color, SNOW_FROST_BLUE, 0.44)

    # Chord-aligned gentle seasonal-to-frost-blue blend along active progress arc
    p0 = polar(cx - bx0, cy - by0, mid_r, start)
    p1 = polar(cx - bx0, cy - by0, mid_r, end)
    c0 = ImageColor.getrgb(start_ink)
    c1 = ImageColor.getrgb(tip_ink)
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    len2 = dx * dx + dy * dy

    arc_rgba = Image.new('RGBA', (bw, bh), c0 + (0,))
    if len2 > 1.0:
        ax, ay = 255.0 * dx / len2, 255.0 * dy / len2
        offset = ax * (-p0[0]) + ay * (-p0[1])
        projs = [offset + ax * x + ay * y for x in (0, bw) for y in (0, bh)]
        pre = max(1, ceil(-min(projs)) + 1)
        post = max(1, ceil(max(projs) - 255.0) + 1)
        ramp = bytes(round(a + (b - a) * i / 255.0) for i in range(256) for a, b in zip(c0, c1))
        strip = Image.frombytes('RGB', (pre + 256 + post, 1),
                                ramp[:3] * pre + ramp + ramp[-3:] * post)
        grad_rgb = strip.transform((bw, bh), Image.Transform.AFFINE,
                                   (ax, ay, pre + 0.5 + offset, 0, 0, 0.5),
                                   Image.Resampling.BILINEAR)
        arc_rgba = grad_rgb.convert('RGBA')
    else:
        arc_rgba = Image.new('RGBA', (bw, bh), c0 + (255,))
    arc_rgba.putalpha(mask_crop)

    # L4: Delicate frost inner sheen & tiny local snow specks attached along active arc
    ov = Image.new('RGBA', (bw, bh), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov, 'RGBA')
    sheen_col = ImageColor.getrgb(SNOW_ICE_LIGHT if not warning else '#F8DFC9') + (115 if not warning else 72,)
    sheen_r = outer_r - stroke_px * 0.24
    sheen_w = max(1, int(round(1.15 * ds * ss)))
    sheen_box = (cx - bx0 - sheen_r, cy - by0 - sheen_r,
                 cx - bx0 + sheen_r, cy - by0 + sheen_r)
    if abs(end - start) > 2.0:
        od.arc(sheen_box, start=-start, end=-end, fill=sheen_col, width=sheen_w)

    # Tiny adhering snow/frost specks on active arc (strictly subtle 2D anime detail)
    speck_col = ImageColor.getrgb(SNOW_WHITE) + (185 if not warning else 120,)
    ice_col = ImageColor.getrgb(SNOW_ICE_LIGHT) + (165 if not warning else 95,)
    for idx, f_pos in enumerate(_FROST_SPECK_FRACS):
        if f_pos > frac - 0.03:
            break
        ang = start + sweep * f_pos
        r_off = (-0.22 if idx % 2 == 0 else 0.18) * stroke_px
        sx, sy = polar(cx - bx0, cy - by0, mid_r + r_off, ang)
        sr = (0.75 + 0.25 * (idx % 2)) * ds * ss
        od.ellipse((sx - sr, sy - sr, sx + sr, sy + sr),
                   fill=speck_col if idx % 2 == 0 else ice_col)

    ov.putalpha(ImageChops.darker(ov.getchannel('A'), mask_crop))
    arc_rgba.alpha_composite(ov)
    return bx0, by0, arc_rgba


def paint_snow_progress(image, center, track_r, stroke, start, sweep, fraction,
                        color, warning, ss, ds):
    """L3 + L4: Paint rounded ice-blue blended progress arc with frost sheen and specks."""
    frac = max(0.0, min(1.0, float(fraction or 0.0)))
    if frac <= 0.001:
        return
    cached = _cached_snow_progress_patch(
        image.width,
        round(center[0] * ss * 4),
        round(center[1] * ss * 4),
        round(track_r * ss * 4),
        round(stroke * ss * 4),
        round(start * 100),
        round(sweep * 100),
        round(frac * 10000),
        color,
        bool(warning),
        round(ds * 100),
        ss,
    )
    if cached is None:
        return
    bx0, by0, patch_rgba = cached
    image.paste(patch_rgba, (bx0, by0), patch_rgba)


def _catmull_rom_chain(pts, steps_per_seg=3):
    """Smooth Catmull-Rom spline evaluation across 2D ridge points."""
    n = len(pts)
    if n < 3:
        return list(pts)
    out = []
    for i in range(n - 1):
        p0 = pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[min(n - 1, i + 2)]
        for k in range(steps_per_seg):
            t = k / float(steps_per_seg)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            out.append((x, y))
    out.append(pts[-1])
    return out


def _progress_snow_envelope(u, max_u):
    """Smooth [0..1] envelope covering active progress bar from start cap (u=0) up to max_u."""
    if max_u <= 0.035 or u < 0.0 or u > max_u:
        return 0.0
    # Slight smooth ramp at the very start cap (0) and tip end (max_u) while staying full across bar
    lead_in = min(0.032, max_u * 0.16)
    tail_pad = min(0.036, max_u * 0.20)
    if u < lead_in:
        t = u / max(1e-4, lead_in)
        return 0.65 + 0.35 * (t * t * (3.0 - 2.0 * t))
    if u > max_u - tail_pad:
        t = max(0.0, (max_u - u) / max(1e-4, tail_pad))
        return 0.55 + 0.45 * (t * t * (3.0 - 2.0 * t))
    return 1.0


def _pill_endcap(cx, cy, r_in, r_out, ang, tangent_sign, *, from_outer=True, steps=6, tan_scale=1.02):
    """Return rounded semicircular endcap vertices along outward unit tangent_sign."""
    rad = radians(ang)
    nx, ny = cos(rad), -sin(rad)
    tx, ty = -tangent_sign * sin(rad), -tangent_sign * cos(rad)
    r_mid = 0.5 * (r_in + r_out)
    hw = max(1.0, 0.5 * (r_out - r_in))
    mx, my = cx + r_mid * nx, cy + r_mid * ny
    pts = []
    for k in range(1, steps):
        u = k / float(steps)
        phi = (pi * 0.5 - pi * u) if from_outer else (-pi * 0.5 + pi * u)
        rad_k = hw * sin(phi)
        tip_k = hw * tan_scale * cos(phi)
        pts.append((mx + rad_k * nx + tip_k * tx, my + rad_k * ny + tip_k * ty))
    return pts


def snow_contour_spans(state, center, track_r, stroke, fraction=1.0, ss=1):
    """Build smooth pillow-ended snow blanket covering active bar from start to tip clearance."""
    frac = max(0.0, min(1.0, float(fraction or 0.0)))
    start = state['start']
    sweep = state['sweep']
    arc_deg = abs(sweep) * frac
    if arc_deg < 10.0:
        return []
    cx, cy = (coord * ss for coord in center)
    outer_r = track_r * ss
    stroke_px = stroke * ss
    inner_r = outer_r - stroke_px
    scale_r = outer_r / SNOW_REF_RADIUS
    fwd_sign = 1.0 if sweep >= 0.0 else -1.0

    # Expose a clean ~11.5 deg rounded tip cap under the snowflake; hug outer rim from start to max_u
    tip_deg = min(11.5, arc_deg * 0.28) if arc_deg >= 15.0 else arc_deg * 0.26
    min_u = min(0.015, frac * 0.08)
    max_u = max(min_u + 0.02, frac * (1.0 - tip_deg / max(1e-4, arc_deg)))

    sample_count = max(18, min(SNOW_NODE_COUNT, round(SNOW_NODE_COUNT * (max_u - min_u)) + 8))
    span = []
    for i in range(sample_count):
        t_i = i / float(sample_count - 1)
        u = min_u + (max_u - min_u) * t_i
        ang = start + sweep * u
        _, h_loc, _ = _node_at_angle(state, ang)
        env = _progress_snow_envelope(u, max_u)
        # Keep ~78% of progress bar body untouched; snow sits strictly along outer rim (+ slight lip overlap)
        base_cov = 0.78 + 0.22 * min(1.0, h_loc / 0.85)
        out_ext = (SNOW_OUTER_OVERHANG * base_cov * env + h_loc * 0.68 * env) * scale_r
        in_overlap = stroke_px * (0.18 + 0.04 * min(1.0, h_loc / 0.85)) * env
        span.append((ang, out_ext, in_overlap))

    spans = [span]

    rendered_spans = []
    for span in spans:
        # Smooth organic snow layer hugging only outer rim of the progress bar
        s_len = len(span)
        adj = []
        for idx, (ang, oe, in_ov) in enumerate(span):
            t_edge = min(1.0, idx / 2.2, (s_len - 1 - idx) / 2.2)
            soft = 0.84 + 0.16 * (t_edge * t_edge * (3.0 - 2.0 * t_edge))
            r_o = outer_r + oe * soft
            r_i = outer_r - in_ov * soft
            if idx == 0 or idx == s_len - 1:
                inset = max(0.35 * scale_r, (r_o - r_i) * 0.08)
                r_o -= inset
                r_i += inset
            adj.append((ang, r_o, r_i))

        ridge_raw = [polar(cx, cy, r_o, ang) for ang, r_o, _r_i in adj]
        base_raw = [polar(cx, cy, r_i, ang) for ang, _r_o, r_i in adj]
        mid_raw = [polar(cx, cy, r_i + 0.34 * (r_o - r_i), ang) for ang, r_o, r_i in adj]
        # Contact shadow hugs right onto the exposed progress bar surface beneath inner snow rim
        shadow_raw = [
            (sx, sy + 0.55 * scale_r)
            for sx, sy in (polar(cx, cy, max(inner_r + 0.8 * scale_r, r_i - 1.05 * scale_r), ang)
                           for ang, _r_o, r_i in adj)
        ]

        ridge = _catmull_rom_chain(ridge_raw, steps_per_seg=3)
        base = _catmull_rom_chain(base_raw, steps_per_seg=3)
        belly = _catmull_rom_chain(mid_raw, steps_per_seg=3)
        shadow_bot = _catmull_rom_chain(shadow_raw, steps_per_seg=3)

        a_start, ro_s, ri_s = adj[0]
        a_end, ro_e, ri_e = adj[-1]
        cap_fwd = _pill_endcap(cx, cy, ri_e, ro_e, a_end, fwd_sign, from_outer=True, steps=6, tan_scale=0.92)
        cap_back = _pill_endcap(cx, cy, ri_s, ro_s, a_start, -fwd_sign, from_outer=False, steps=6, tan_scale=0.92)

        full_loop = ridge + cap_fwd + list(reversed(base)) + cap_back
        rendered_spans.append({
            'ridge': ridge,
            'base': base,
            'belly': belly,
            'shadow_bot': shadow_bot,
            'outline_loop': full_loop + [full_loop[0]],
            'body_poly': full_loop,
            'belly_poly': belly + list(reversed(base)),
            'shadow_poly': belly + list(reversed(shadow_bot)),
        })
    return rendered_spans


def _build_snow_accumulation_patch(state, center, track_r, stroke, fraction, ss, ds):
    """Build cropped RGBA patch for L5 4-layer snow blanket covering the active progress bar."""
    spans = snow_contour_spans(state, center, track_r, stroke, fraction=fraction, ss=ss)
    if not spans:
        return None
    all_pts = [pt for sp in spans for pt in sp['body_poly'] + sp['shadow_bot']]
    pad = max(4, round(6 * ds * ss))
    bx0 = max(0, round(min(p[0] for p in all_pts)) - pad)
    by0 = max(0, round(min(p[1] for p in all_pts)) - pad)
    bx1 = round(max(p[0] for p in all_pts)) + pad
    by1 = round(max(p[1] for p in all_pts)) + pad
    bw, bh = bx1 - bx0, by1 - by0
    if bw <= 2 or bh <= 2:
        return None

    def shift(pts):
        return [(x - bx0, y - by0) for x, y in pts]

    ov = Image.new('RGBA', (bw, bh), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov, 'RGBA')

    shadow_rgb = ImageColor.getrgb(blend(SNOW_SHADOW, SNOW_FROST_BLUE, 0.44))
    body_rgb = ImageColor.getrgb(SNOW_WHITE)
    belly_rgb = ImageColor.getrgb(blend(SNOW_WHITE, SNOW_SHADOW, 0.85))
    rim_rgb = ImageColor.getrgb(blend(SNOW_ICE_LIGHT, SNOW_FROST_BLUE, 0.68))
    hi_rgb = ImageColor.getrgb('#FFFFFF')

    for sp in spans:
        # 1. Contact shadow layer beneath snow blanket onto progress bar
        od.polygon(shift(sp['shadow_poly']), fill=shadow_rgb + (210,))
        # 2. Main rounded snow blanket covering progress bar + slight overhang beyond stroke width
        od.polygon(shift(sp['body_poly']), fill=body_rgb + (250,))
        od.polygon(shift(sp['belly_poly']), fill=belly_rgb + (200,))
        # 3. Continuous 2D anime outer + inner + rounded endcap contour & soft top highlight
        od.line(shift(sp['outline_loop']), fill=rim_rgb + (205,),
                width=max(1, round(1.0 * ds * ss)), joint='curve')
        ridge_l = shift(sp['ridge'])
        if len(ridge_l) > 4:
            hi_pts = [(x, y + 0.85 * ds * ss) for x, y in ridge_l[1:-1]]
            od.line(hi_pts, fill=hi_rgb + (200,), width=max(1, round(0.75 * ds * ss)), joint='curve')

    return bx0, by0, ov


def paint_snow_accumulation(image, state, center, track_r, stroke, fraction, ss, ds):
    """L5: Paint 4-layer 2D anime snow blanket covering the active progress bar."""
    frac = max(0.0, min(1.0, float(fraction or 0.0)))
    if frac <= 0.035:
        return
    geom_key = (image.width, round(center[0], 2), round(center[1], 2),
                round(track_r, 2), round(stroke, 2), round(frac, 4), ss, round(ds, 2))
    cached = state.get('_accum_cache')
    need_rebuild = cached is None or cached[0] != geom_key
    if not need_rebuild:
        h_cached = cached[1]
        h_now = state['h']
        if max(abs(a - b) for a, b in zip(h_now, h_cached)) >= 0.035:
            need_rebuild = True
    if need_rebuild:
        patch = _build_snow_accumulation_patch(state, center, track_r, stroke, frac, ss, ds)
        cached = (geom_key, list(state['h']), patch)
        state['_accum_cache'] = cached
        state['height_dirty'] = False
    patch = cached[2]
    if patch is None:
        return
    bx0, by0, ov = patch
    image.paste(ov, (bx0, by0), ov)


def _readout_clear_factor(px, py, readout_box, scale_r):
    """Attenuate falling flakes cleanly over central text readout to keep L10 razor-sharp."""
    if not readout_box:
        return 1.0
    rx0, ry0, rx1, ry1 = readout_box
    pad = 8.0 * scale_r
    if px < rx0 - pad or px > rx1 + pad or py < ry0 - pad or py > ry1 + pad:
        return 1.0
    dx = max(0.0, rx0 - px, px - rx1)
    dy = max(0.0, ry0 - py, py - ry1)
    d = hypot(dx, dy)
    if d <= 0.0:
        return 0.14
    u = min(1.0, d / pad)
    return 0.14 + 0.86 * (u * u * (3.0 - 2.0 * u))


@lru_cache(maxsize=384)
def _falling_crystal_tile(diam_px, rot_bin, alpha_q, is_far):
    """Pre-rendered supersampled 6-arm snow crystal tile (60-deg rotational symmetry)."""
    side = max(8, int(diam_px))
    ov = 3
    s_ov = side * ov
    img = Image.new('RGBA', (s_ov, s_ov), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, 'RGBA')
    cx = cy = s_ov / 2.0
    r_arm = s_ov * 0.42
    rot_base = rot_bin * 3.0
    alpha = round(255 * (alpha_q / 100.0))

    if is_far:
        core_rgb = ImageColor.getrgb(blend(SNOW_ICE_LIGHT, SNOW_FROST_BLUE, 0.30))
        rim_rgb = ImageColor.getrgb(SNOW_FROST_BLUE)
        w_rim = max(2, int(round(s_ov * 0.14)))
        w_core = max(1, int(round(s_ov * 0.08)))
        for k in range(3):
            a = radians(rot_base + k * 60.0)
            dx, dy = cos(a) * r_arm, sin(a) * r_arm
            draw.line((cx - dx, cy - dy, cx + dx, cy + dy),
                      fill=rim_rgb + (min(210, round(alpha * 0.85)),), width=w_rim)
            draw.line((cx - dx, cy - dy, cx + dx, cy + dy),
                      fill=core_rgb + (alpha,), width=w_core)
        hr = max(1.5, s_ov * 0.09)
        draw.ellipse((cx - hr, cy - hr, cx + hr, cy + hr), fill=core_rgb + (alpha,))
    else:
        rim_rgb = ImageColor.getrgb(blend(SNOW_FROST_BLUE, '#4D738A', 0.42))
        core_rgb = ImageColor.getrgb(SNOW_WHITE)
        w_rim = max(2, int(round(s_ov * 0.145)))
        w_core = max(1, int(round(s_ov * 0.075)))
        w_br_rim = max(2, int(round(s_ov * 0.115)))
        w_br_core = max(1, int(round(s_ov * 0.058)))
        rim_rgba = rim_rgb + (min(235, round(alpha * 0.90)),)
        core_rgba = core_rgb + (alpha,)

        # Backing rim pass first, then crisp snow-white crystal arms & V-chevrons
        for is_core_pass, w_main, w_br, col in (
            (False, w_rim, w_br_rim, rim_rgba),
            (True, w_core, w_br_core, core_rgba),
        ):
            r_cap = w_main / 2.0
            for k in range(6):
                a = radians(rot_base + k * 60.0)
                ux, uy = cos(a), sin(a)
                x1, y1 = cx + r_arm * ux, cy + r_arm * uy
                draw.line((cx, cy, x1, y1), fill=col, width=w_main)
                draw.ellipse((x1 - r_cap, y1 - r_cap, x1 + r_cap, y1 + r_cap), fill=col)
                jx, jy = cx + r_arm * 0.58 * ux, cy + r_arm * 0.58 * uy
                br_len = r_arm * 0.30
                br_cap = w_br / 2.0
                for sgn in (-1.0, 1.0):
                    ba = a + sgn * radians(50.0)
                    bx, by = jx + br_len * cos(ba), jy + br_len * sin(ba)
                    draw.line((jx, jy, bx, by), fill=col, width=w_br)
                    draw.ellipse((bx - br_cap, by - br_cap, bx + br_cap, by + br_cap), fill=col)
        hr = max(1.8, s_ov * 0.10)
        draw.ellipse((cx - hr, cy - hr, cx + hr, cy + hr), fill=core_rgba)

    return img.resize((side, side), Image.Resampling.LANCZOS)


def paint_snow_particles(image, state, center, track_r, ss, ds, *,
                         layers=('near',), readout_box=None):
    """Render L1 (far snow crystals), L6 (crust sliding grains/crystals), and L7 (near snow crystals)."""
    del ds
    cx, cy = (coord * ss for coord in center)
    outer_r = track_r * ss
    scale_r = outer_r / SNOW_REF_RADIUS

    od = None
    white_rgb = ImageColor.getrgb(SNOW_WHITE)
    rim_rgb = ImageColor.getrgb(blend(SNOW_FROST_BLUE, SNOW_CEL_OUTLINE, 0.45))

    for slot in state['pool']:
        st = slot['state']
        if st == STATE_RECYCLE:
            continue
        is_surface_grain = st in (STATE_SETTLING, STATE_ACCUMULATED, STATE_SLIDING, STATE_DETACHED)
        if 'surface' in layers and is_surface_grain:
            pass
        elif slot['layer'] in layers and not is_surface_grain:
            pass
        else:
            continue

        px = cx + slot['x'] * scale_r
        py = cy + slot['y'] * scale_r
        atten = 1.0 if is_surface_grain else _readout_clear_factor(px, py, readout_box, scale_r)
        alpha_f = max(0.0, min(1.0, slot['alpha'] * atten))
        if alpha_f <= 0.04:
            continue

        if is_surface_grain and st != STATE_DETACHED:
            # Tiny adhering / sliding snow crumbs along the snow blanket
            r_px = max(0.75 * ss, 0.34 * slot['size'] * scale_r)
            if px + r_px < 0 or px - r_px >= image.width or py + r_px < 0 or py - r_px >= image.height:
                continue
            if od is None:
                od = ImageDraw.Draw(image, 'RGBA')
            a = round(255 * alpha_f)
            r_rim = r_px + 0.35 * ss
            od.ellipse((px - r_rim, py - r_rim, px + r_rim, py + r_rim),
                       fill=rim_rgb + (min(195, round(a * 0.78)),))
            od.ellipse((px - r_px, py - r_px, px + r_px, py + r_px),
                       fill=white_rgb + (min(252, a),))
            continue

        diam_px = max(6, round(slot['size'] * scale_r))
        if px + diam_px < 0 or px - diam_px >= image.width or py + diam_px < 0 or py - diam_px >= image.height:
            continue
        # Quantize diam, rotation (60-deg symmetry -> 20 bins), and alpha (4 levels) for instant cache hit
        diam_q = max(6, round(diam_px / 2.0) * 2)
        rot_bin = int(round((slot['rot'] % 60.0) / 3.0)) % 20
        alpha_q = min((20, 48, 76, 94), key=lambda q: abs(q - alpha_f * 100.0))
        tile = _falling_crystal_tile(diam_q, rot_bin, alpha_q, slot['layer'] == 'far')
        image.paste(tile, (round(px - diam_q / 2.0), round(py - diam_q / 2.0)), tile)


def paint_snowflake_endpoint(image, state, center, track_r, stroke, start, sweep,
                             fraction, ss, ds, logical_size):
    """L8: Paint hexagonal SVG snowflake at progress tip with subtle float + calm sway."""
    cx, cy = (coord * ss for coord in center)
    frac = max(0.0, min(1.0, float(fraction or 0.0)))
    end_ang = start + sweep * frac
    end_pt = polar(cx, cy, (track_r - stroke / 2.0) * ss, end_ang)

    t = float(state.get('elapsed', 0.0)) if state else 0.0
    ph = float(state.get('endpoint_phase', 0.0)) if state else 0.0
    tilt = float(state.get('endpoint_tilt', 0.0)) if state else 0.0

    # Gentle float (±1.1px) + subtle slow sway (±6.5 deg) + natural damped posture recovery
    float_dy = sin(t * (2.0 * pi / 4.2) + ph) * 1.1 * ds * ss
    sway_deg = sin(t * (2.0 * pi / 5.4) + ph * 1.7) * 6.5 + tilt

    ox, oy = snow_endpoint_position((cx, cy), end_pt, stroke * ss, ds * ss, float_dy=float_dy)
    scale_k = ds * min(1.0, (logical_size or (image.width / (ds * ss))) / 272.0)
    diam = max(8, round(SNOW_ENDPOINT_DIAMETER * scale_k * ss))
    tile = snowflake_tile(diam, sway_deg)
    image.paste(tile, (ceil(ox - diam / 2.0 - 0.5), ceil(oy - diam / 2.0 - 0.5)), tile)
