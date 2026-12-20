"""Rainy weather dial rendering: colored water-bottle progress, dynamic sine-wave water level, and continuous meandering trickle."""
from __future__ import annotations

from functools import lru_cache
from math import cos, pi, radians, sin, sqrt
from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw

from ui_vector import blend, polar

RAINY = 'rainy'
RAIN_FPS = 60
RAIN_PERIOD = 3.0
RAIN_STEPS = round(RAIN_FPS * RAIN_PERIOD)
RAIN_WATER_SHARE = 1.0 / 8.0   # 1/8 of current progress bar length
RAIN_WATER_MIN = 1.0 / 20.0    # Floor: minimum water level = 1/20 (5%) of maximum scale
RAIN_CLOUD_MAX_FRACTION = 21.0 / 44.0  # Upper limit for cloud travel: 1 minor tick left of 90-deg apex
RAIN_LOGO_TILE = 44.0          # Logical SVG viewBox size (px) at 272px dial
RAIN_LOGO_ANCHOR = (64.0, 114.0)  # Elevated anchor so cloud sits above cap and SVG drops enter bottle
RAIN_SVG_DROPS = ((52.0, 0.0), (64.0, 0.4), (76.0, 0.8))  # (svg_x, begin_s) in extreme-drizzle.svg
RAIN_SVG_DROP_SPAN = 20.0        # translate(0, 20) in extreme-drizzle.svg over 1.0s
RAIN_SVG_DROP_DUR = 1.0          # 1.0s loop matching SVG dur="1s"
RAIN_SVG_DROP_SPEED = RAIN_SVG_DROP_SPAN * (RAIN_LOGO_TILE / 128.0) / RAIN_SVG_DROP_DUR  # 6.875 px/s
RAIN_EXTEND_DROP_STEP = RAIN_SVG_DROP_SPEED * 1.45  # ~9.97 px per 1.0s cadence (matches SVG exit speed)
RAIN_EXTEND_DROP_W = 1.22        # Sleek elongated drizzle dash width (logical px, #0A5AD4)
RAIN_TRICKLE_MIN_R = 0.62        # Wall stream half-width after 1st raindrop lane hits wall
RAIN_TRICKLE_TOP_R = 0.84        # Reference slender wall stream half-width (logical px)
RAIN_TRICKLE_BOT_R = 1.46        # Full wall stream half-width after all 3 lanes join
RAIN_TRICKLE_FLOW_ALPHA = 116    # Luminous gliding water-sheen alpha along the wall stream
RAIN_DROP_COLOR = '#0A5AD4'      # Exact precipitation stroke color from extreme-drizzle.svg
RAIN_WATER_TINT = '#1E6FD9'      # Clear rainwater azure inside the colored glass bottle
SUBPIXEL_STEPS = 8

# Gently rising micro-bubbles inside the water pool (radial_offset_lpx, phase_offset)
_POOL_BUBBLE_SPECS = (
    (-2.2, 0.00),
    (1.8, 0.33),
    (-0.4, 0.67),
)

ASSETS = Path(__file__).with_name('assets') / 'weather'


def _cubic_bezier_y(u, x1, y1, x2, y2):
    """Evaluate cubic-bezier(x1, y1, x2, y2) output for normalized time u in [0, 1]."""
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    s = u
    for _ in range(14):
        inv = 1.0 - s
        bx = 3.0 * inv * inv * s * x1 + 3.0 * inv * s * s * x2 + s * s * s
        if bx < u:
            lo = s
        else:
            hi = s
        s = 0.5 * (lo + hi)
    inv = 1.0 - s
    return 3.0 * inv * inv * s * y1 + 3.0 * inv * s * s * y2 + s * s * s


def rainy_water_fraction(fraction):
    """Return the normalized water level inside the progress bottle on the full gauge scale.

    Both context-usage and token-speed dials fill to 1/8 of the current progress bar,
    with a floor of 1/20 (5%) of the maximum scale (clamped to current progress if < 1/20,
    and 0 when progress is empty).
    """
    frac = max(0.0, min(1.0, float(fraction or 0.0)))
    if frac <= 0.001:
        return 0.0
    return min(frac, max(frac * RAIN_WATER_SHARE, RAIN_WATER_MIN))


def cloud_lifts(phase, ring=False):
    """Return (secondary_dy, main_dy) in SVG units matching extreme-drizzle.svg 3s spline motion."""
    u = (phase / float(RAIN_STEPS) + (0.18 if ring else 0.0)) % 1.0
    if u < 0.5:
        e = _cubic_bezier_y(u * 2.0, 0.42, 0.0, 0.58, 1.0)
        secondary = -3.0 * (1.0 - e)
        main = -3.0 * e
    else:
        e = _cubic_bezier_y((u - 0.5) * 2.0, 0.42, 0.0, 0.58, 1.0)
        secondary = -3.0 * e
        main = -3.0 * (1.0 - e)
    return secondary, main


def svg_drop_samples(phase, ring=False):
    """Yield (svg_x, svg_y0, svg_y1, alpha) for extreme-drizzle.svg Raindrop 1/2/3."""
    offset_s = 0.18 * RAIN_PERIOD if ring else 0.0
    cycle_s = (phase / float(RAIN_STEPS)) * RAIN_PERIOD + offset_s
    for svg_x, begin_s in RAIN_SVG_DROPS:
        t = ((cycle_s - begin_s) / RAIN_SVG_DROP_DUR) % 1.0
        if t < 0.15:
            alpha = t / 0.15
        elif t > 0.85:
            alpha = max(0.0, (1.0 - t) / 0.15)
        else:
            alpha = 1.0
        if alpha <= 0.01:
            continue
        dy = RAIN_SVG_DROP_SPAN * _cubic_bezier_y(t, 0.42, 0.0, 1.0, 1.0)
        yield svg_x, 87.0 + dy, 90.0 + dy, alpha


def _draw_arc_mask(size_px, cx, cy, outer_r, stroke_px, start, end,
                   *, cap_start=True, cap_end=True):
    mask = Image.new('L', (size_px, size_px), 0)
    if abs(end - start) < 1e-4 or stroke_px <= 0.5:
        return mask
    draw = ImageDraw.Draw(mask)
    box = (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r)
    draw.arc(box, start=-start, end=-end, fill=255,
             width=max(1, int(round(stroke_px))))
    cap_r = stroke_px / 2.0
    mid_r = outer_r - cap_r
    for angle, enabled in ((start, cap_start), (end, cap_end)):
        if not enabled:
            continue
        px, py = polar(cx, cy, mid_r, angle)
        draw.ellipse((px - cap_r, py - cap_r, px + cap_r, py + cap_r), fill=255)
    return mask


@lru_cache(maxsize=24)
def _static_bottle_plate(size_px, cx_q, cy_q, outer_r_q, stroke_q, rim_q,
                         start_q, sweep_q, frac_q, water_q, ink, card_bg):
    """Cache static glass bottle fill, sheen, lower horizontal water pool base, and wall rim."""
    cx = cx_q / 4.0
    cy = cy_q / 4.0
    outer_r = outer_r_q / 4.0
    stroke_px = stroke_q / 4.0
    rim_px = rim_q / 4.0
    start = start_q / 100.0
    sweep = sweep_q / 100.0
    fraction = frac_q / 10000.0
    water_frac = water_q / 10000.0
    end_angle = start + sweep * fraction
    unit = rim_px / 1.45

    outer_mask = _draw_arc_mask(size_px, cx, cy, outer_r, stroke_px,
                                start, end_angle, cap_start=True, cap_end=True)
    bbox = outer_mask.getbbox()
    if not bbox:
        return None
    bx0, by0, bx1, by1 = bbox
    bw, bh = bx1 - bx0, by1 - by0
    inner_stroke = max(2.0, stroke_px - 2.0 * rim_px)
    inner_outer_r = outer_r - rim_px
    inner_mask = _draw_arc_mask(size_px, cx, cy, inner_outer_r, inner_stroke,
                                start, end_angle, cap_start=True, cap_end=True)
    wall_mask = ImageChops.subtract(outer_mask, inner_mask)

    glass_color = blend(card_bg, ink, 0.46)
    plate = Image.new('RGB', (size_px, size_px), card_bg)
    plate.paste(glass_color, (0, 0), inner_mask)

    sheen_r = inner_outer_r - 1.1 * unit
    sheen_w = max(1.0, 1.3 * unit)
    sheen_mask = _draw_arc_mask(size_px, cx, cy, sheen_r, sheen_w,
                                start, end_angle, cap_start=False, cap_end=False)
    sheen_mask = ImageChops.darker(sheen_mask, inner_mask)
    plate.paste(blend(glass_color, '#FFFFFF', 0.58), (0, 0), sheen_mask)

    water_color = blend(RAIN_WATER_TINT, ink, 0.28)
    if water_frac > 0.0:
        # Stop static fill slightly beneath water_end so dynamic counter-phase sine waves crest cleanly
        trim = min(water_frac * 0.35, 0.012)
        water_static_end = start + sweep * max(0.0, water_frac - trim)
        water_raw = _draw_arc_mask(
            size_px, cx, cy, inner_outer_r, inner_stroke,
            start, water_static_end, cap_start=True, cap_end=False)
        water_mask = ImageChops.darker(water_raw, inner_mask)
        plate.paste(water_color, (0, 0), water_mask)

    rim_color = blend(ink, '#1E293B', 0.18)
    inner_crop = inner_mask.crop(bbox)
    wall_crop = wall_mask.crop(bbox)
    interior_rgba = plate.crop(bbox).convert('RGBA')
    interior_rgba.putalpha(inner_crop)

    wr, wg, wb = ImageColor.getrgb(rim_color)
    wall_rgba = Image.new('RGBA', (bw, bh), (wr, wg, wb, 255))
    wall_rgba.putalpha(wall_crop)

    return (
        bx0, by0,
        interior_rgba,
        inner_crop,
        wall_rgba,
        outer_mask.crop(bbox),
        inner_outer_r,
        inner_stroke,
        water_color,
    )


def _gravity_branches(start, sweep, fraction, target_frac):
    """Split [target_frac, fraction] at the 90-degree apex into strictly downward (+Y) branches."""
    a_base = start + sweep * target_frac
    a_tip = start + sweep * fraction
    lo_a, hi_a = min(a_base, a_tip), max(a_base, a_tip)
    branches = []
    if hi_a > 90.0:
        b_top = max(90.0, lo_a)
        b_bot = min(270.0, hi_a)
        if b_bot - b_top > 0.5:
            branches.append((b_top, b_bot, True, target_frac > 0.0))
    if lo_a < 90.0:
        b_top = min(90.0, hi_a)
        b_bot = lo_a
        if b_top - b_bot > 0.5:
            branches.append((b_top, b_bot, False, False))
    return branches


def _drop_stadium(cx, cy, tx, ty, half_len, r):
    """Build a 14-point rotated rounded capsule matching extreme-drizzle.svg Raindrops (7:4)."""
    nx, ny = -ty, tx
    pts = []
    fx, fy = cx + tx * half_len, cy + ty * half_len
    for k in range(7):
        ang = -0.5 * pi + k * (pi / 6.0)
        ca, sa = cos(ang), sin(ang)
        pts.append((fx + (ca * tx + sa * nx) * r, fy + (ca * ty + sa * ny) * r))
    bx, by = cx - tx * half_len, cy - ty * half_len
    for k in range(7):
        ang = 0.5 * pi + k * (pi / 6.0)
        ca, sa = cos(ang), sin(ang)
        pts.append((bx + (ca * tx + sa * nx) * r, by + (ca * ty + sa * ny) * r))
    return pts


def _wall_contact_radii(mid_r, inner_stroke):
    """Return exact interior glass wall boundaries (r_in_wall, r_out_wall)."""
    half_cav = max(2.0, inner_stroke / 2.0)
    return mid_r - half_cav, mid_r + half_cav


def _trace_cloud_lane_hits(cx, cy, mid_r, inner_stroke, start, sweep, fraction, water_frac, ds, ss):
    """Extend the 3 cloud SVG drop lanes vertically downward (0, +1) until each hits a bottle wall.

    Returns dict with:
      'lanes': list of (lane_idx, begin_s, x_lane, y_start, y_hit, wall_side)
      'wall_side': primary contacted wall ('in' or 'out') for the generated continuous stream
      'y_stream_start': earliest wall-hit y where the stream begins
      'y_stream_end': lower termination y at the water pool or cap bottom
      'hits_water': True if stream empties into the water pool
      'ex', 'ey': bottle progress-tip center
    """
    if fraction <= 0.005:
        return None
    r_in_wall, r_out_wall = _wall_contact_radii(mid_r, inner_stroke)
    half_cav = max(2.0, inner_stroke / 2.0)
    cloud_frac = min(fraction, RAIN_CLOUD_MAX_FRACTION)
    top_ang = start + sweep * cloud_frac
    water_ang = start + sweep * water_frac
    bot_ang = water_ang if water_frac > 0.0 else start
    ex, ey = polar(cx, cy, mid_r, top_ang)
    y_bot = cy - mid_r * sin(radians(bot_ang))
    hits_water = water_frac > 0.0
    at_bottle_tip = fraction <= RAIN_CLOUD_MAX_FRACTION + 1e-4
    descends_below_cap = (top_ang >= 90.0) and (y_bot > ey + 0.5 * ds * ss)
    y_limit = (y_bot + 1.5 * ds * ss) if hits_water else y_bot
    scale_k = (RAIN_LOGO_TILE * ds * ss) / 128.0
    y_entry = ey - 1.9 * ds * ss

    lanes = []
    wall_hits = []
    for lane_idx, (svg_x, begin_s) in enumerate(RAIN_SVG_DROPS):
        x_lane = ex + (svg_x - 64.0) * scale_k
        dx = abs(x_lane - cx)
        if at_bottle_tip:
            dx_cap = abs(x_lane - ex)
            y_cap_dy = sqrt(max(0.0, half_cav * half_cav - dx_cap * dx_cap))
            y_start = max(y_entry, ey - y_cap_dy + 0.2 * ds * ss)
            y_cap_bot = ey + y_cap_dy
        else:
            # Bottle continues past the parked cloud: upper boundary is the outer wall
            y_top_glass = cy - sqrt(max(0.0, r_out_wall * r_out_wall - dx * dx))
            y_start = max(y_entry, y_top_glass + 0.2 * ds * ss)
            y_cap_bot = ey + half_cav

        y_hit = None
        w_side = None
        if descends_below_cap:
            # Check inner wall intersection in the upper quadrant (only if x_lane is inward of r_in_wall)
            if dx < r_in_wall and ey <= cy + 0.15 * r_in_wall:
                y_in_cand = cy - sqrt(r_in_wall * r_in_wall - dx * dx)
                if y_in_cand >= y_start - 0.5 * ds * ss and y_in_cand <= y_limit:
                    y_hit = max(y_start + 0.5 * ds * ss, y_in_cand)
                    w_side = 'in'
            # Otherwise check outer wall intersection below ey
            if y_hit is None and dx < r_out_wall:
                y_out_cand = cy + sqrt(r_out_wall * r_out_wall - dx * dx)
                if y_out_cand >= y_start - 0.5 * ds * ss and y_out_cand <= y_limit:
                    y_hit = max(y_start + 0.5 * ds * ss, y_out_cand)
                    w_side = 'out'
            if y_hit is None:
                y_hit = y_limit
                w_side = 'out' if dx >= r_in_wall else 'in'
        else:
            # Tip sits in upper-right / lower-right where bottle bends upward: drops hit the cap rim
            y_hit = max(y_start + 0.5 * ds * ss, y_cap_bot - 0.2 * ds * ss)
            w_side = 'out'

        lanes.append((lane_idx, begin_s, x_lane, y_start, y_hit, w_side))
        wall_hits.append((y_hit, w_side))

    if not wall_hits:
        return None
    primary_wall = 'in' if sum(1 for _, w in wall_hits if w == 'in') >= 2 else 'out'
    y_first_hit = min(yh for yh, _ in wall_hits)
    y_end = y_limit if descends_below_cap else max(yh for yh, _ in wall_hits)
    return {
        'lanes': lanes,
        'wall_side': primary_wall,
        'y_hits': sorted(yh for yh, _ in wall_hits),
        'y_stream_start': y_first_hit,
        'y_stream_end': y_end,
        'hits_water': hits_water and descends_below_cap,
        'descends': descends_below_cap,
        'ex': ex,
        'ey': ey,
        'is_left': True if descends_below_cap else (ex < cx),
    }


def _extend_drop_samples(trace, cy, phase, ds, ss, *, ring=False):
    """Yield (x, y, alpha, hit_pulse) for falling raindrops along all 3 cloud SVG drop lanes."""
    if not trace:
        return
    offset_s = 0.18 * RAIN_PERIOD if ring else 0.0
    cycle_s = (phase / float(RAIN_STEPS)) * RAIN_PERIOD + offset_s
    step_y = RAIN_EXTEND_DROP_STEP * ds * ss
    fade_top = 2.6 * ds * ss
    fade_bot = 2.4 * ds * ss

    for _idx, begin_s, x_lane, y_start, y_hit, _w_side in trace['lanes']:
        span = y_hit - y_start
        if span <= 1.0 * ds * ss:
            continue
        u = ((cycle_s - begin_s) / RAIN_SVG_DROP_DUR) % 1.0
        n_segs = max(1, int(span // step_y) + 2)
        for seg in range(n_segs):
            y_cur = y_start + (seg + u) * step_y
            if y_cur < y_start - 0.5 * ds * ss or y_cur > y_hit + 0.6 * ds * ss:
                continue
            a_top = min(1.0, (y_cur - y_start + 0.6 * ds * ss) / fade_top)
            a_bot = min(1.0, (y_hit + 0.6 * ds * ss - y_cur) / fade_bot)
            alpha = max(0.0, min(1.0, min(a_top, a_bot)))
            if alpha <= 0.02:
                continue
            yield x_lane, y_cur, alpha


def _wall_point_at_y(cx, cy, y, wall_side, r_in_wall, r_out_wall, is_left):
    """Return wall-contact position (px, py) at height y hugging either inner or outer wall."""
    dy = y - cy
    if wall_side == 'in':
        # Above 9/3 o'clock hugs r_in_wall; minor Coandă overhang below 9/3 curves smoothly into pool
        dy_eff = dy if dy <= 0.0 else dy * 0.72
        dx = sqrt(max(0.0, r_in_wall * r_in_wall - dy_eff * dy_eff))
    else:
        dx = sqrt(max(0.0, r_out_wall * r_out_wall - dy * dy))
    px = (cx - dx) if is_left else (cx + dx)
    return px, y


def _trickle_ribbon_poly(pts, rads):
    """Build a single closed rounded-cap ribbon polygon along pts with per-point half-widths rads."""
    n = len(pts)
    if n < 2:
        return []
    left_edge = []
    right_edge = []
    tangents = []
    for i in range(n):
        x0, y0 = pts[max(0, i - 1)]
        x1, y1 = pts[min(n - 1, i + 1)]
        dx, dy = x1 - x0, y1 - y0
        mag = max(1e-6, sqrt(dx * dx + dy * dy))
        tx, ty = dx / mag, dy / mag
        tangents.append((tx, ty))
        nx, ny = -ty, tx
        r = rads[i]
        left_edge.append((pts[i][0] + nx * r, pts[i][1] + ny * r))
        right_edge.append((pts[i][0] - nx * r, pts[i][1] - ny * r))

    tx0, ty0 = tangents[0]
    nx0, ny0 = -ty0, tx0
    r0 = rads[0]
    head_cap = []
    for k in range(1, 6):
        ang = -0.5 * pi - k * (pi / 6.0)
        ca, sa = cos(ang), sin(ang)
        head_cap.append((pts[0][0] + (ca * tx0 + sa * nx0) * r0,
                         pts[0][1] + (ca * ty0 + sa * ny0) * r0))
    tx1, ty1 = tangents[-1]
    nx1, ny1 = -ty1, tx1
    r1 = rads[-1]
    tail_cap = []
    for k in range(1, 6):
        ang = 0.5 * pi - k * (pi / 6.0)
        ca, sa = cos(ang), sin(ang)
        tail_cap.append((pts[-1][0] + (ca * tx1 + sa * nx1) * r1,
                         pts[-1][1] + (ca * ty1 + sa * ny1) * r1))
    return left_edge + tail_cap + list(reversed(right_edge)) + head_cap


def _resample_subpath(pts, rads, u0, u1, steps=10):
    """Continuously interpolate sub-segment [u0, u1] along pts/rads for stutter-free 60 FPS flow."""
    n = len(pts)
    if n < 2 or u1 <= u0:
        return [], []
    out_pts = []
    out_rads = []
    max_i = n - 1
    for k in range(steps):
        u = u0 + (u1 - u0) * (k / float(steps - 1))
        f = max(0.0, min(float(max_i), u * max_i))
        i = min(max_i - 1, int(f))
        t = f - i
        x = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t
        y = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t
        r = rads[i] + (rads[i + 1] - rads[i]) * t
        out_pts.append((x, y))
        out_rads.append(r * (0.30 + 0.26 * sin(pi * k / float(steps - 1))))
    return out_pts, out_rads


def _wall_stream_geometry(cx, cy, mid_r, inner_stroke, trace, cycle_u, ds, ss, *, samples=32):
    """Build the continuous wall-hugging water stream generated where the 3 drop lanes hit the bottle wall."""
    if not trace or not trace['descends']:
        return None
    y0 = trace['y_stream_start']
    y1 = trace['y_stream_end']
    if y1 - y0 < 3.0 * ds * ss:
        return None

    r_in_wall, r_out_wall = _wall_contact_radii(mid_r, inner_stroke)
    wall_side = trace['wall_side']
    w_sign = -1.0 if wall_side == 'in' else 1.0
    is_left = trace['is_left']
    y_hits = trace['y_hits']
    hits_water = trace['hits_water']

    pts = []
    rads = []
    for idx in range(samples):
        fl = idx / float(samples - 1)
        y_cur = y0 + (y1 - y0) * fl
        px, py = _wall_point_at_y(cx, cy, y_cur, wall_side, r_in_wall, r_out_wall, is_left)
        rx_c, ry_c = px - cx, py - cy
        r_mag = max(1e-6, sqrt(rx_c * rx_c + ry_c * ry_c))
        rx_u, ry_u = rx_c / r_mag, ry_c / r_mag

        # Count how many of the 3 raindrop lanes have joined the stream at height y_cur (1 -> 2 -> 3)
        joined = 0.0
        for yh in y_hits:
            t_j = max(0.0, min(1.0, (y_cur - yh + 2.0 * ds * ss) / (4.5 * ds * ss)))
            joined += t_j * t_j * (3.0 - 2.0 * t_j)
        flow_share = max(0.28, min(1.0, joined / 3.0))

        # Subtle traveling Kapitza water ripples moving downward along the wall stream
        swell_1 = sin(2.0 * pi * (2.4 * fl - 2.0 * cycle_u))
        swell_2 = sin(2.0 * pi * (3.8 * fl - 3.0 * cycle_u + 0.35))
        swell = 0.19 * swell_1 + 0.07 * swell_2

        r_base = (RAIN_TRICKLE_MIN_R + (RAIN_TRICKLE_BOT_R - RAIN_TRICKLE_MIN_R) * (flow_share ** 0.72)) * ds * ss
        head_taper = min(1.0, (y_cur - y0 + 0.6 * ds * ss) / (2.5 * ds * ss))
        exit_flare = (0.44 * ds * ss * max(0.0, (fl - 0.85) / 0.15) ** 2) if hits_water else 0.0
        r_cur = max(0.45 * ds * ss, r_base * (0.72 + 0.28 * head_taper) * (1.0 + swell) + exit_flare)

        # Pin outer glass-contacting edge flush onto the contacted bottle wall
        wall_pin = max(0.15 * ds * ss, r_cur - 0.16 * ds * ss)
        wall_shift = -w_sign * wall_pin
        wall_ripple = -w_sign * (0.09 * swell_1 * ds * ss)
        pts.append((px + rx_u * (wall_shift + wall_ripple),
                    py + ry_u * (wall_shift + wall_ripple)))
        rads.append(r_cur)
    return pts, rads


def _paint_cloud_rain_and_wall_stream(fd, cx, cy, bx0, by0, mid_r, inner_stroke,
                                      start, sweep, fraction, water_frac, water_color,
                                      phase, cycle_u, ds, ss, *, ring=False):
    """Paint the 3 extending cloud raindrop columns and the contacted wall-hugging water stream."""
    trace = _trace_cloud_lane_hits(
        cx, cy, mid_r, inner_stroke, start, sweep, fraction, water_frac, ds, ss)
    if trace is None:
        return

    # 1. Wall-hugging continuous water stream triggered where the 3 drop columns contact the bottle wall
    stream_geom = _wall_stream_geometry(
        cx, cy, mid_r, inner_stroke, trace, cycle_u, ds, ss, samples=32)
    if stream_geom is not None:
        pts_world, rads = stream_geom
        pts = [(px - bx0, py - by0) for px, py in pts_world]
        trickle_hex = blend(RAIN_DROP_COLOR, water_color, 0.28)
        tr, tg, tb = ImageColor.getrgb(trickle_hex)
        core_hex = blend(trickle_hex, '#7DD3FC', 0.36)
        cr, cg, cb = ImageColor.getrgb(core_hex)
        hi_hex = blend(trickle_hex, '#FFFFFF', 0.62)
        hr, hg, hb = ImageColor.getrgb(hi_hex)

        fd.polygon(_trickle_ribbon_poly(pts, rads), fill=(tr, tg, tb, 218))
        fd.polygon(_trickle_ribbon_poly(pts, [r * 0.48 for r in rads]), fill=(cr, cg, cb, 96))
        band_span = 0.26
        for phase_off in (0.0, 0.333, 0.667):
            flow_u = (2.0 * cycle_u + phase_off) % 1.0
            u0 = flow_u * (1.0 - band_span)
            u1 = u0 + band_span
            a_flow = round(RAIN_TRICKLE_FLOW_ALPHA * sin(pi * flow_u))
            if a_flow >= 6:
                seg_pts, seg_rads = _resample_subpath(pts, rads, u0, u1, steps=10)
                if len(seg_pts) >= 3:
                    fd.polygon(_trickle_ribbon_poly(seg_pts, seg_rads), fill=(hr, hg, hb, a_flow))

    # 2. Extending 3 raindrop columns falling vertically from the rain cloud down to their wall contact points
    dr, dg, db = ImageColor.getrgb(RAIN_DROP_COLOR)
    drop_w = RAIN_EXTEND_DROP_W * ds * ss
    r_cap = drop_w / 2.0
    half_len = 0.72 * drop_w
    for dx, dy, alpha in _extend_drop_samples(trace, cy, phase, ds, ss, ring=ring):
        a = max(0, min(255, round(242 * alpha)))
        if a <= 3:
            continue
        fd.polygon(
            _drop_stadium(dx - bx0, dy - by0, 0.0, 1.0, half_len, r_cap),
            fill=(dr, dg, db, a),
        )


def _sine_wave_points(cx_l, cy_l, r_in, r_out, water_end, sweep, cycle_u, ds, ss, *, samples=15):
    """Build original dual-layer counter-phase sine wave polylines across water_end (no splash)."""
    amp = 1.55 * ds * ss
    rad_e = radians(water_end)
    sign_up = 1.0 if sweep < 0 else -1.0
    ux, uy = -sign_up * sin(rad_e), -sign_up * cos(rad_e)
    wave_pts_back = []
    wave_pts_front = []
    denom = float(max(1, samples - 1))
    for k in range(samples):
        t = k / denom
        rk = r_in + (r_out - r_in) * t
        bx, by = polar(cx_l, cy_l, rk, water_end)
        h_back = sin(2.0 * pi * (t * 1.2 - 2.0 * cycle_u + 0.35)) * amp * 0.75
        h_front = (sin(2.0 * pi * (t * 1.0 + 3.0 * cycle_u)) * 0.65
                   + sin(2.0 * pi * (t * 2.0 - 2.0 * cycle_u)) * 0.35) * amp
        wave_pts_back.append((bx + ux * h_back, by + uy * h_back))
        wave_pts_front.append((bx + ux * h_front, by + uy * h_front))
    return wave_pts_back, wave_pts_front


def _paint_water_pool_flow(fd, cx, cy, bx0, by0, inner_outer_r, inner_stroke, mid_r,
                           start, sweep, water_frac, water_color, cycle_u, ds, ss):
    """Paint original dual-layer counter-phase sine waves + rising pool micro-bubbles (no entry splash)."""
    water_end = start + sweep * water_frac
    cx_l, cy_l = cx - bx0, cy - by0
    r_in = inner_outer_r - inner_stroke
    r_out = inner_outer_r

    # 1. Gently rising micro-bubbles inside the water pool
    shimmer_rgb = ImageColor.getrgb(blend(water_color, '#7DD3FC', 0.65))
    for idx, (r_off, ph_off) in enumerate(_POOL_BUBBLE_SPECS):
        u_b = (cycle_u + ph_off) % 1.0
        f_b = water_frac * (0.14 + 0.72 * u_b)
        ang_b = start + sweep * f_b
        wob = sin(2.0 * pi * (u_b * 2.0 + idx * 0.3)) * 0.75 * ds * ss
        px, py = polar(cx_l, cy_l, mid_r + r_off * ds * ss + wob, ang_b)
        br = (0.75 + 0.35 * sin(pi * u_b)) * ds * ss
        ba = round(140 * sin(pi * u_b))
        if ba > 8:
            fd.ellipse((px - br, py - br, px + br, py + br),
                       fill=(shimmer_rgb[0], shimmer_rgb[1], shimmer_rgb[2], ba))

    # 2. Original dual-layer counter-phase sinusoidal wave meniscus (no water-entry impact animation)
    wave_pts_back, wave_pts_front = _sine_wave_points(
        cx_l, cy_l, r_in, r_out, water_end, sweep, cycle_u, ds, ss, samples=15)
    base_trim = min(water_frac * 0.55, 0.022)
    p_base_out = polar(cx_l, cy_l, r_out, water_end - sweep * base_trim)
    p_base_in = polar(cx_l, cy_l, r_in, water_end - sweep * base_trim)
    back_rgb = ImageColor.getrgb(blend(water_color, '#7DD3FC', 0.45))
    front_rgb = ImageColor.getrgb(water_color)
    fd.polygon(wave_pts_back + [p_base_out, p_base_in],
               fill=(back_rgb[0], back_rgb[1], back_rgb[2], 150))
    fd.polygon(wave_pts_front + [p_base_out, p_base_in],
               fill=(front_rgb[0], front_rgb[1], front_rgb[2], 245))

    # Crisp white wave crest highlight along the front sine meniscus
    men_color = blend(water_color, '#FFFFFF', 0.62)
    mr, mg, mb = ImageColor.getrgb(men_color)
    fd.line(wave_pts_front, fill=(mr, mg, mb, 240), width=max(1, int(round(1.65 * ds * ss))))


def _paint_bottle_interior(image, cx, cy, track_r, stroke, start, sweep,
                           fraction, water_frac, ink, card_bg, phase, ss, ds, *, ring=False):
    size_px = image.width
    rim_px = 1.45 * ds * ss
    outer_r = track_r * ss
    stroke_px = stroke * ss

    cached = _static_bottle_plate(
        size_px,
        round(cx * 4), round(cy * 4), round(outer_r * 4), round(stroke_px * 4),
        round(rim_px * 4), round(start * 100), round(sweep * 100),
        round(fraction * 10000), round(water_frac * 10000), ink, card_bg,
    )
    if cached is None:
        return
    (bx0, by0, interior_rgba, inner_crop, wall_rgba, outer_crop,
     inner_outer_r, inner_stroke, water_color) = cached

    mid_r = outer_r - stroke_px / 2.0
    cycle_u = (phase / float(RAIN_STEPS)) % 1.0

    comp_rgb = interior_rgba.convert('RGB')
    fd = ImageDraw.Draw(comp_rgb, 'RGBA')
    _paint_cloud_rain_and_wall_stream(
        fd, cx, cy, bx0, by0, mid_r, inner_stroke,
        start, sweep, fraction, water_frac, water_color,
        phase, cycle_u, ds, ss, ring=ring)
    if water_frac > 0.0:
        _paint_water_pool_flow(
            fd, cx, cy, bx0, by0, inner_outer_r, inner_stroke, mid_r,
            start, sweep, water_frac, water_color, cycle_u, ds, ss)

    comp = comp_rgb.convert('RGBA')
    comp.putalpha(inner_crop)
    comp = Image.alpha_composite(comp, wall_rgba)
    image.paste(comp, (bx0, by0), outer_crop)


@lru_cache(maxsize=4)
def _cloud_sprite(name):
    with Image.open(ASSETS / f'rainy-{name}.png') as img:
        return img.convert('RGBA')


@lru_cache(maxsize=16)
def _resized_cloud_sprite(name, tile_px):
    return _cloud_sprite(name).resize((tile_px, tile_px), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def _rain_cloud_layer(name, tile_px, frac_sub):
    """Return tightly-cropped RGBA layer (x0, y0, img) for fractional subpixel shift [0..SUBPIXEL_STEPS)."""
    layer = _resized_cloud_sprite(name, tile_px)
    if frac_sub:
        layer = layer.transform(
            layer.size, Image.Transform.AFFINE,
            (1, 0, 0, 0, 1, -frac_sub / SUBPIXEL_STEPS),
            Image.Resampling.BILINEAR)
    bbox = layer.getbbox()
    if not bbox:
        return 0, 0, layer
    return bbox[0], bbox[1], layer.crop(bbox)


def paint_rainy_bottle(image, center, track_r, stroke, start, sweep, fraction,
                       ink, card_bg, phase, ss, ds, *, ring=False):
    """Render the colored water bottle (capped with cloud), 1/8 water pool, and raindrop wall stream."""
    if fraction <= 0.001:
        return
    cx, cy = (coord * ss for coord in center)
    water_frac = rainy_water_fraction(fraction)
    bottle_frac = min(fraction, RAIN_CLOUD_MAX_FRACTION)
    _paint_bottle_interior(image, cx, cy, track_r, stroke, start, sweep,
                           bottle_frac, water_frac, ink, card_bg, phase, ss, ds, ring=ring)


def paint_rainy_logo(image, endpoint, phase, ss, ds, *, ring=False):
    """Place the elevated extreme-drizzle logo above the cap so its SVG raindrops fall into the bottle."""
    ex, ey = (coord * ss for coord in endpoint)
    tile_px = max(8, round(RAIN_LOGO_TILE * ds * ss))
    sec_dy_svg, main_dy_svg = cloud_lifts(phase, ring=ring)
    scale_k = tile_px / 128.0
    sec_sub = round(sec_dy_svg * scale_k * SUBPIXEL_STEPS)
    main_sub = round(main_dy_svg * scale_k * SUBPIXEL_STEPS)
    sec_int, sec_frac = divmod(sec_sub, SUBPIXEL_STEPS)
    main_int, main_frac = divmod(main_sub, SUBPIXEL_STEPS)
    ox = round(ex - RAIN_LOGO_ANCHOR[0] * scale_k)
    oy = round(ey - RAIN_LOGO_ANCHOR[1] * scale_k)

    sx0, sy0, sec_img = _rain_cloud_layer('secondary-cloud', tile_px, sec_frac)
    image.paste(sec_img, (ox + sx0, oy + sy0 + sec_int), sec_img)

    # Render the 3 SVG logo raindrops beneath the main cloud belly entering the bottle neck
    dr, dg, db = ImageColor.getrgb(RAIN_DROP_COLOR)
    r_drop = max(0.8, 2.0 * scale_k)
    overlay = ImageDraw.Draw(image, 'RGBA')
    for svg_x, svg_y0, svg_y1, alpha in svg_drop_samples(phase, ring=ring):
        cx_d = ox + svg_x * scale_k
        y0_d = oy + svg_y0 * scale_k
        y1_d = oy + svg_y1 * scale_k
        a = max(0, min(255, round(255 * alpha)))
        overlay.rounded_rectangle(
            (cx_d - r_drop, y0_d - r_drop, cx_d + r_drop, y1_d + r_drop),
            radius=r_drop, fill=(dr, dg, db, a),
        )

    mx0, my0, main_img = _rain_cloud_layer('main-cloud', tile_px, main_frac)
    image.paste(main_img, (ox + mx0, oy + my0 + main_int), main_img)
