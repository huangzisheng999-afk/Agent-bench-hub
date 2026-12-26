"""Weather-aware composited startup animation for Agent Runtime Monitor.

Follows the Moss & Stone soft-organic-precision visual language and Qoder's
``cubic-bezier(0.2, 0.8, 0.2, 1)`` motion curve:

1. Beat 1 (``STARTUP_INTRO_MS``): window fades in cleanly while a centered
   4x-supersampled 260-degree precision gauge arc sweeps clockwise around the
   ``RM`` monogram badge with a weather-matched orbiting indicator, paired with
   upward-drifting typography and a hairline progress capsule.
2. Beat 2 (``STARTUP_EXIT_MS``): the settled splash frame cross-dissolves via
   ``Image.blend`` directly into the pre-captured live dashboard, eliminating
   any intermediate layout pop or flash.

Respects ``system_reduced_motion()``, ``smoke``, and headless capture flags.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import sys
import time
import tkinter as tk

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except Exception:  # pragma: no cover
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageTk = None

import ui_theme as T
from ui_bars import system_reduced_motion
from ui_gauge_weather import CLEAR_DAY, SUN_ACCENT
from ui_cloudy import CLOUDY
from ui_rainy import RAINY
from ui_snowy import SNOWY
from ui_transition import PageRevealController, _capture_hwnd_rgb, qoder_reveal_ease
from ui_vector import blend, polar
from ui_weather_palette import SEASON_META, normalize_season

STARTUP_ALPHA_MS = 130
STARTUP_INTRO_MS = 540
STARTUP_EXIT_MS = 260
STARTUP_TOTAL_MS = STARTUP_INTRO_MS + STARTUP_EXIT_MS
STARTUP_FRAME_MS = 16
STARTUP_EASE = (0.2, 0.8, 0.2, 1.0)
STARTUP_GEO_MAX_WAIT_MS = 2800
STARTUP_READY_SETTLE_MS = 220

STAGE_LOGICAL_W = 380
STAGE_LOGICAL_H = 310

WEATHER_ACCENTS = {
    CLEAR_DAY: ('晴天', SUN_ACCENT),
    CLOUDY: ('多云', '#5E8570'),
    RAINY: ('雨天', '#3B82F6'),
    SNOWY: ('瑞雪', '#7DD3FC'),
}


def _rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    text = str(color or '#000000').lstrip('#')
    if len(text) != 6:
        return (0, 0, 0, alpha)
    return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), max(0, min(255, int(alpha))))


def _load_font(size_px: int, *, bold: bool = False):
    if ImageFont is None:
        return None
    font_dir = Path(os.environ['WINDIR'], 'Fonts')
    noto_vf = font_dir / 'NotoSansSC-VF.ttf'
    px = max(10, int(round(size_px)))
    if noto_vf.is_file():
        try:
            f = ImageFont.truetype(str(noto_vf), px)
            try:
                f.set_variation_by_name('Bold' if bold else 'Medium')
            except Exception:
                pass
            return f
        except Exception:
            pass
    fallback = font_dir / ('msyhbd.ttc' if bold else 'msyh.ttc')
    if fallback.is_file():
        try:
            return ImageFont.truetype(str(fallback), px)
        except Exception:
            pass
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def startup_palette(season: str | None = None, weather: str | None = None) -> dict[str, str]:
    """Resolve current theme tokens and weather accent for the startup veil."""
    season_key = normalize_season(season or getattr(T, 'ACTIVE_SEASON', 'spring'))
    weather_key = weather or getattr(T, 'ACTIVE_WEATHER', CLEAR_DAY)
    if weather_key not in WEATHER_ACCENTS:
        weather_key = CLEAR_DAY
    w_label, w_accent = WEATHER_ACCENTS[weather_key]
    s_short = SEASON_META.get(season_key, SEASON_META['spring'])['short']
    return {
        'bg': T.BG,
        'surface': T.SURFACE,
        'border': T.BORDER,
        'ink': T.INK,
        'muted': T.MUTED,
        'faint': T.FAINT,
        'accent': T.APP_ACCENT,
        'gauge': T.MONITOR['gauge_primary'],
        'track': T.MONITOR['track'],
        'track_rim': T.GAUGE['track_rim'],
        'wash': T.MONITOR['accent_wash'],
        'badge_fill': T.SOURCE_CHIP_SELECTED,
        'badge_border': T.SOURCE_SELECTION_BORDER,
        'badge_ink': T.SOURCE_SELECTION_INK,
        'weather_key': weather_key,
        'weather_label': w_label,
        'weather_accent': w_accent,
        'season_label': f'{s_short}季',
    }


def render_splash_stage(stage_w: int, stage_h: int, progress: float, *,
                        scale: float = 1.0,
                        season: str | None = None,
                        weather: str | None = None,
                        palette: dict[str, str] | None = None,
                        status_text: str | None = None):
    """Render the centered startup stage bitmap at ``progress`` in ``[0, 1]``."""
    if Image is None or ImageDraw is None:
        return None
    pal = palette or startup_palette(season, weather)
    w = max(80, int(round(stage_w)))
    h = max(80, int(round(stage_h)))
    s = max(1.0, float(scale))
    p = max(0.0, min(1.0, float(progress)))
    eased = qoder_reveal_ease(p)
    badge_t = min(1.0, p / 0.55) if p > 0 else 0.0
    badge_ease = qoder_reveal_ease(badge_t)
    text_t = max(0.0, min(1.0, (p - 0.10) / 0.72))
    text_ease = qoder_reveal_ease(text_t)

    img = Image.new('RGB', (w, h), pal['bg'])

    # Supersample the central radial halo + 260-deg precision ring + RM emblem at 3x
    ss = 3
    emblem_box = max(90, int(round(136 * s)))
    emblem = Image.new('RGBA', (emblem_box * ss, emblem_box * ss), (0, 0, 0, 0))
    ed = ImageDraw.Draw(emblem)
    cx = cy = (emblem_box * ss) / 2.0

    # Soft radial ambient glow matching accent_wash
    halo_r = 62.0 * s * ss * (0.86 + 0.14 * eased)
    for ring_idx, alpha_frac in ((0, 0.36), (1, 0.65), (2, 1.0)):
        rr = halo_r * (1.0 - ring_idx * 0.22)
        wash_col = blend(pal['bg'], pal['wash'], 0.65 * alpha_frac * (0.4 + 0.6 * eased))
        ed.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=_rgba(wash_col, 255))

    # 260-degree precision track + inner hairline rim (matching Context Ring)
    ring_r = 49.0 * s * ss
    stroke_w = max(3, int(round(7.5 * s * ss)))
    start_deg = float(T.GAUGE_RING_START)
    sweep_deg = float(T.GAUGE_RING_SWEEP)
    steps = 56
    track_pts = [polar(cx, cy, ring_r, start_deg + sweep_deg * (i / steps)) for i in range(steps + 1)]
    ed.line(track_pts, fill=_rgba(pal['track'], 255), width=stroke_w, joint='curve')
    cap_r = stroke_w / 2.0
    for px, py in (track_pts[0], track_pts[-1]):
        ed.ellipse((px - cap_r, py - cap_r, px + cap_r, py + cap_r), fill=_rgba(pal['track'], 255))

    rim_r = ring_r - stroke_w * 0.62
    rim_pts = [polar(cx, cy, rim_r, start_deg + sweep_deg * (i / steps)) for i in range(steps + 1)]
    ed.line(rim_pts, fill=_rgba(pal['track_rim'], 220), width=max(1, round(1.3 * s * ss)), joint='curve')

    # Active progress sweep
    active_frac = max(0.02, eased)
    active_steps = max(2, int(round(steps * active_frac)))
    active_pts = [
        polar(cx, cy, ring_r, start_deg + sweep_deg * active_frac * (i / active_steps))
        for i in range(active_steps + 1)
    ]
    arc_color = blend(pal['gauge'], pal['weather_accent'], 0.28 * eased)
    ed.line(active_pts, fill=_rgba(arc_color, 255), width=stroke_w, joint='curve')
    for px, py in (active_pts[0], active_pts[-1]):
        ed.ellipse((px - cap_r, py - cap_r, px + cap_r, py + cap_r), fill=_rgba(arc_color, 255))

    # Orbiting weather indicator dot at the sweeping arc tip
    tip_x, tip_y = active_pts[-1]
    orb_halo = 7.8 * s * ss
    orb_core = 4.2 * s * ss
    halo_col = blend(pal['bg'], pal['weather_accent'], 0.38)
    ed.ellipse((tip_x - orb_halo, tip_y - orb_halo, tip_x + orb_halo, tip_y + orb_halo),
               fill=_rgba(halo_col, 210))
    ed.ellipse((tip_x - orb_core, tip_y - orb_core, tip_x + orb_core, tip_y + orb_core),
               fill=_rgba(pal['weather_accent'], 255))

    # Center RM monogram badge (gently scales 0.88 -> 1.00)
    badge_scale = 0.88 + 0.12 * badge_ease
    half_box = 26.0 * s * ss * badge_scale
    rad = 12.0 * s * ss * badge_scale
    bx0, by0, bx1, by1 = cx - half_box, cy - half_box, cx + half_box, cy + half_box
    badge_fill = blend(pal['bg'], pal['badge_fill'], 0.35 + 0.65 * badge_ease)
    badge_edge = blend(pal['bg'], pal['badge_border'], 0.35 + 0.65 * badge_ease)
    ed.rounded_rectangle(
        (bx0, by0, bx1, by1),
        radius=rad,
        fill=_rgba(badge_fill, 255),
        outline=_rgba(badge_edge, 255),
        width=max(1, int(round(1.5 * s * ss))),
    )
    rm_font = _load_font(round(20 * s * ss * badge_scale), bold=True)
    if rm_font is not None:
        rm_color = blend(pal['bg'], pal['badge_ink'], 0.30 + 0.70 * badge_ease)
        ed.text((cx, cy - 1.0 * s * ss), 'RM', font=rm_font,
                fill=_rgba(rm_color, 255), anchor='mm')

    emblem_small = emblem.resize((emblem_box, emblem_box), Image.Resampling.LANCZOS)
    ex = (w - emblem_box) // 2
    ey = max(8, int(round(16 * s)))
    img.paste(emblem_small, (ex, ey), emblem_small)

    # Typography + theme capsule + progress hairline below emblem
    draw = ImageDraw.Draw(img)
    dy_text = round(10.0 * s * (1.0 - text_ease))
    title_col = blend(pal['bg'], pal['ink'], text_ease)
    sub_col = blend(pal['bg'], pal['muted'], text_ease)

    title_font = _load_font(round(19 * s), bold=True)
    sub_font = _load_font(round(12 * s), bold=False)
    center_x = w / 2.0
    title_y = ey + emblem_box + round(14 * s) + dy_text
    if title_font is not None:
        draw.text((center_x, title_y), 'Agent Runtime Monitor', font=title_font,
                  fill=_rgba(title_col, 255)[:3], anchor='mt')

    pill_text = (status_text.strip() if isinstance(status_text, str) and status_text.strip()
                 else f"运行监控 · {pal['season_label']} · {pal['weather_label']}")
    pill_y = title_y + round(32 * s)
    if sub_font is not None:
        bbox = draw.textbbox((0, 0), pill_text, font=sub_font)
        tw = bbox[2] - bbox[0]
        pw = tw + round(28 * s)
        ph = round(24 * s)
        px0 = round(center_x - pw / 2.0)
        py0 = round(pill_y)
        pill_fill = blend(pal['bg'], pal['surface'], 0.88 * text_ease)
        pill_edge = blend(pal['bg'], pal['border'], text_ease)
        draw.rounded_rectangle(
            (px0, py0, px0 + pw, py0 + ph),
            radius=ph / 2.0,
            fill=_rgba(pill_fill, 255)[:3],
            outline=_rgba(pill_edge, 255)[:3],
            width=max(1, round(1.0 * s)),
        )
        dot_r = round(3.2 * s)
        dot_cx = px0 + round(12 * s)
        dot_cy = py0 + ph / 2.0
        dot_col = blend(pal['bg'], pal['weather_accent'], text_ease)
        draw.ellipse((dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r),
                     fill=_rgba(dot_col, 255)[:3])
        draw.text((px0 + round(20 * s), dot_cy - 1), pill_text, font=sub_font,
                  fill=_rgba(sub_col, 255)[:3], anchor='lm')

    # Hairline progress capsule
    bar_w = round(168 * s)
    bar_h = max(4, round(4 * s))
    bx = round(center_x - bar_w / 2.0)
    by = pill_y + round(38 * s)
    track_col = blend(pal['bg'], pal['track'], 0.55 + 0.45 * text_ease)
    draw.rounded_rectangle((bx, by, bx + bar_w, by + bar_h), radius=bar_h / 2.0,
                           fill=_rgba(track_col, 255)[:3])
    fill_w = max(bar_h, round(bar_w * max(0.08, eased)))
    fill_col = blend(pal['gauge'], pal['accent'], eased)
    draw.rounded_rectangle((bx, by, min(bx + bar_w, bx + fill_w), by + bar_h),
                           radius=bar_h / 2.0, fill=_rgba(fill_col, 255)[:3])

    return img


def render_splash_full(width: int, height: int, progress: float, *,
                       scale: float = 1.0,
                       season: str | None = None,
                       weather: str | None = None,
                       palette: dict[str, str] | None = None,
                       status_text: str | None = None):
    """Compose a full-window ``(width, height)`` RGB frame for Beat 2 cross-fade."""
    if Image is None:
        return None
    pal = palette or startup_palette(season, weather)
    pw = max(64, int(round(width)))
    ph = max(64, int(round(height)))
    full = Image.new('RGB', (pw, ph), pal['bg'])
    sw = min(pw, max(120, round(STAGE_LOGICAL_W * scale)))
    sh = min(ph, max(120, round(STAGE_LOGICAL_H * scale)))
    stage = render_splash_stage(sw, sh, progress, scale=scale, palette=pal,
                                status_text=status_text)
    if stage is not None:
        full.paste(stage, ((pw - sw) // 2, max(0, (ph - sh) // 2 - round(12 * scale))))
    return full


class StartupRevealOverlay:
    """In-window composited startup sequence for BenchApp."""

    def __init__(self, root: tk.Misc, *,
                 intro_ms: int = STARTUP_INTRO_MS,
                 exit_ms: int = STARTUP_EXIT_MS,
                 alpha_ms: int = STARTUP_ALPHA_MS,
                 max_wait_ms: int = STARTUP_GEO_MAX_WAIT_MS,
                 ready_settle_ms: int = STARTUP_READY_SETTLE_MS,
                 reduced_motion_fn=system_reduced_motion):
        self._root = root
        self._intro_s = max(0.08, float(intro_ms) / 1000.0)
        self._exit_s = max(0.06, float(exit_ms) / 1000.0)
        self._alpha_s = max(0.04, float(alpha_ms) / 1000.0)
        self._max_wait_s = max(self._intro_s, float(max_wait_ms) / 1000.0)
        self._ready_settle_s = max(0.05, float(ready_settle_ms) / 1000.0)
        self._reduced_motion = reduced_motion_fn
        self._shield_helper = PageRevealController(root, reduced_motion_fn=reduced_motion_fn)
        self._canvas = None
        self._stage_photo = None
        self._stage_item = None
        self._blend_photo = None
        self._blend_item = None
        self._after_id = None
        self._gen = 0
        self._phase = 'idle'
        self._start_ts = 0.0
        self._exit_ts = 0.0
        self._ready = True
        self._ready_ts = 0.0
        self._ready_from_progress = 0.0
        self._last_progress = 0.0
        self._status_text = None
        self._live_img = None
        self._splash_end_img = None
        self._expected_size = (0, 0)
        self._scale = 1.0
        self._season = None
        self._weather = None
        self._on_done = None

    @property
    def active(self) -> bool:
        return self._phase != 'idle'

    @property
    def phase(self) -> str:
        return self._phase

    @property
    def waiting_for_ready(self) -> bool:
        return self.active and not self._ready

    @staticmethod
    def _set_root_alpha(root: tk.Misc, alpha: float):
        try:
            root.attributes('-alpha', max(0.0, min(1.0, float(alpha))))
        except tk.TclError:
            pass

    def hold_shield(self):
        """Freeze the current splash frame in a Win32 shield during silent theme remount."""
        if not self.active or sys.platform != 'win32' or Image is None:
            return
        try:
            if not self._root.winfo_exists() or not self._root.winfo_viewable():
                return
            w = max(2, int(self._root.winfo_width()))
            h = max(2, int(self._root.winfo_height()))
            rx = int(self._root.winfo_rootx())
            ry = int(self._root.winfo_rooty())
            pal = startup_palette(self._season, self._weather)
            snap = render_splash_full(
                w, h, max(0.04, self._last_progress), scale=self._scale,
                palette=pal, status_text=self._status_text,
            )
            self._shield_helper._show_shield(pal['bg'], rx, ry, w, h, snap)
        except Exception:
            pass

    def release_shield(self):
        self._shield_helper._hide_shield()

    def sync_after_remount(self, *, season: str | None = None, weather: str | None = None):
        """Re-lift splash canvas above newly remounted theme widgets and invalidate stale live capture."""
        if season is not None:
            self._season = season
        if weather is not None:
            self._weather = weather
        self._live_img = None
        if self._canvas is not None:
            try:
                if self._canvas.winfo_exists():
                    pal = startup_palette(self._season, self._weather)
                    self._canvas.configure(bg=pal['bg'])
                    self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
                    tk.Misc.lift(self._canvas)
                    self._canvas.update_idletasks()
            except tk.TclError:
                pass
        self.release_shield()

    def notify_ready(self, *, season: str | None = None, weather: str | None = None,
                     status_text: str | None = None):
        """Signal that startup geolocation & theme dress-up finished loading."""
        if season is not None:
            self._season = season
        if weather is not None:
            self._weather = weather
        if status_text is not None:
            self._status_text = status_text
        if not self.active:
            return
        if self._canvas is not None:
            try:
                if self._canvas.winfo_exists():
                    pal = startup_palette(self._season, self._weather)
                    self._canvas.configure(bg=pal['bg'])
            except tk.TclError:
                pass
        if not self._ready:
            self._ready = True
            self._ready_ts = time.monotonic()
            self._ready_from_progress = self._last_progress
        if self._after_id is None and self._canvas is not None:
            gen = self._gen
            try:
                if self._root.winfo_exists():
                    self._after_id = self._root.after(STARTUP_FRAME_MS, lambda g=gen: self._tick(g))
            except tk.TclError:
                pass

    def start(self, *, scale: float = 1.0, season: str | None = None,
              weather: str | None = None, live_img=None, on_done=None,
              wait_for_ready: bool = False, status_text: str | None = None,
              max_wait_ms: int | None = None) -> bool:
        """Mount the startup veil and begin the two-beat animation."""
        self.cancel()
        if (Image is None or ImageTk is None or self._reduced_motion()
                or not self._root.winfo_exists()):
            self._set_root_alpha(self._root, 1.0)
            if callable(on_done):
                on_done()
            return False

        self._scale = max(1.0, float(scale or 1.0))
        self._season = season or getattr(self._root, '_theme_season', None)
        self._weather = weather or getattr(self._root, '_weather_mode', None)
        self._on_done = on_done
        self._ready = not bool(wait_for_ready)
        self._ready_ts = 0.0
        self._ready_from_progress = 0.0
        self._last_progress = 0.04
        self._status_text = status_text
        if max_wait_ms is not None:
            self._max_wait_s = max(self._intro_s, float(max_wait_ms) / 1000.0)

        pal = startup_palette(self._season, self._weather)
        w = max(2, int(self._root.winfo_width()))
        h = max(2, int(self._root.winfo_height()))
        # Only pre-capture live_img immediately when not waiting for startup geo-weather theme sync.
        if not wait_for_ready and live_img is None and sys.platform == 'win32':
            live_img = _capture_hwnd_rgb(int(self._root.winfo_id()), w, h)
        self._live_img = live_img
        self._expected_size = (w, h)

        canvas = tk.Canvas(self._root, bg=pal['bg'], highlightthickness=0,
                           borderwidth=0, takefocus=0)
        self._canvas = canvas
        sw = min(w, max(120, round(STAGE_LOGICAL_W * self._scale)))
        sh = min(h, max(120, round(STAGE_LOGICAL_H * self._scale)))
        stage0 = render_splash_stage(
            sw, sh, 0.04, scale=self._scale, palette=pal, status_text=self._status_text,
        )
        self._stage_photo = ImageTk.PhotoImage(stage0, master=canvas)
        self._stage_item = canvas.create_image(
            w // 2, max(sh // 2, h // 2 - round(12 * self._scale)),
            image=self._stage_photo, anchor='center',
        )
        canvas.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Misc.lift(canvas)
        canvas.update_idletasks()
        if sys.platform == 'win32':
            try:
                import ctypes
                ctypes.windll.user32.UpdateWindow(int(canvas.winfo_id()))
            except Exception:
                pass

        self._gen += 1
        gen = self._gen
        self._phase = 'intro'
        self._start_ts = time.monotonic()
        self._set_root_alpha(self._root, 0.15)
        self._after_id = self._root.after(STARTUP_FRAME_MS, lambda g=gen: self._tick(g))
        return True

    def _capture_live_under_shield(self, w: int, h: int, splash_end_img, bg_hex: str):
        """Capture the themed live dashboard underneath without flashing."""
        if sys.platform != 'win32' or self._canvas is None:
            return None
        try:
            rx = int(self._root.winfo_rootx())
            ry = int(self._root.winfo_rooty())
            self._shield_helper._show_shield(bg_hex, rx, ry, w, h, splash_end_img)
            self._canvas.place_forget()
            # Use update_idletasks() rather than re-entering full update() inside an after tick,
            # preventing re-entrant callbacks and destroyed-widget TclErrors during startup reveal.
            self._root.update_idletasks()
            if not self._root.winfo_exists() or self._canvas is None or not self._canvas.winfo_exists():
                return None
            live = _capture_hwnd_rgb(int(self._root.winfo_id()), w, h)
            return live
        except Exception:
            return None

    def _tick(self, gen: int):
        self._after_id = None
        if gen != self._gen or self._canvas is None:
            return
        try:
            if not self._root.winfo_exists() or not self._canvas.winfo_exists():
                self.cancel()
                return
        except tk.TclError:
            self.cancel()
            return

        now = time.monotonic()
        elapsed = max(0.0, now - self._start_ts)
        if elapsed < self._alpha_s:
            self._set_root_alpha(self._root, 0.15 + 0.85 * qoder_reveal_ease(elapsed / self._alpha_s))
        else:
            self._set_root_alpha(self._root, 1.0)

        w = max(2, int(self._root.winfo_width()))
        h = max(2, int(self._root.winfo_height()))

        if self._phase == 'intro':
            if not self._ready and elapsed >= self._max_wait_s:
                self._ready = True
                self._ready_ts = now
                self._ready_from_progress = self._last_progress
                if self._status_text and '定位' in self._status_text:
                    self._status_text = None

            if not self._ready:
                # Smoothly sweep up to 0.82 while waiting for geolocation + weather sync
                wait_p = min(0.82, 0.82 * qoder_reveal_ease(min(1.0, elapsed / (self._intro_s * 1.45))))
                if elapsed > self._intro_s * 1.45:
                    # Gentle breathing oscillation between 0.78 and 0.86 while still waiting
                    wave = math.sin((elapsed - self._intro_s * 1.45) * 3.2)
                    wait_p = 0.82 + 0.04 * wave
                progress = wait_p
                ready_done = False
            elif self._ready_ts > 0.0:
                settle_p = min(1.0, max(0.0, now - self._ready_ts) / self._ready_settle_s)
                ramp = self._ready_from_progress + (1.0 - self._ready_from_progress) * qoder_reveal_ease(settle_p)
                base_p = min(1.0, elapsed / self._intro_s)
                progress = min(1.0, max(ramp, base_p)) if settle_p >= 1.0 else min(0.99, ramp)
                ready_done = (settle_p >= 1.0 and elapsed >= self._intro_s)
            else:
                progress = min(1.0, elapsed / self._intro_s)
                ready_done = (progress >= 1.0)

            self._last_progress = progress
            pal = startup_palette(self._season, self._weather)
            sw = min(w, max(120, round(STAGE_LOGICAL_W * self._scale)))
            sh = min(h, max(120, round(STAGE_LOGICAL_H * self._scale)))
            frame = render_splash_stage(
                sw, sh, progress, scale=self._scale, palette=pal,
                status_text=self._status_text,
            )
            if frame is not None and self._stage_photo is not None:
                if (self._stage_photo.width(), self._stage_photo.height()) == (sw, sh):
                    self._stage_photo.paste(frame)
                else:
                    self._stage_photo = ImageTk.PhotoImage(frame, master=self._canvas)
                    self._canvas.itemconfigure(self._stage_item, image=self._stage_photo)
                self._canvas.coords(
                    self._stage_item, w // 2, max(sh // 2, h // 2 - round(12 * self._scale)))
            if not ready_done:
                self._after_id = self._root.after(STARTUP_FRAME_MS, lambda g=gen: self._tick(g))
                return

            splash_end = render_splash_full(
                w, h, 1.0, scale=self._scale, palette=pal, status_text=self._status_text,
            )
            used_shield = False
            if self._live_img is None or self._live_img.size != (w, h):
                self._live_img = self._capture_live_under_shield(w, h, splash_end, pal['bg'])
                used_shield = True
                if gen != self._gen or self._canvas is None:
                    self.release_shield()
                    return

            # Transition to Beat 2 cross-dissolve if live snapshot matches current window size
            if (self._live_img is not None
                    and self._live_img.size == (w, h)
                    and splash_end is not None
                    and Image is not None):
                self._phase = 'exit'
                self._exit_ts = time.monotonic()
                self._splash_end_img = splash_end
                self._expected_size = (w, h)
                self._blend_photo = ImageTk.PhotoImage(self._splash_end_img, master=self._canvas)
                self._canvas.delete('all')
                self._stage_item = None
                self._stage_photo = None
                self._blend_item = self._canvas.create_image(
                    0, 0, image=self._blend_photo, anchor='nw')
                if used_shield:
                    self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
                    tk.Misc.lift(self._canvas)
                    self._canvas.update_idletasks()
                    if sys.platform == 'win32':
                        try:
                            import ctypes
                            ctypes.windll.user32.UpdateWindow(int(self._canvas.winfo_id()))
                        except Exception:
                            pass
                    self.release_shield()
                self._after_id = self._root.after(STARTUP_FRAME_MS, lambda g=gen: self._tick(g))
                return
            if used_shield:
                self.release_shield()
            self._finish()
            return

        if self._phase == 'exit':
            if (w, h) != self._expected_size or self._live_img is None or self._splash_end_img is None:
                self._finish()
                return
            exit_p = min(1.0, max(0.0, now - self._exit_ts) / self._exit_s)
            if exit_p >= 1.0:
                self._finish()
                return
            alpha = qoder_reveal_ease(exit_p)
            blended = Image.blend(self._splash_end_img, self._live_img, alpha)
            self._blend_photo.paste(blended)
            self._after_id = self._root.after(STARTUP_FRAME_MS, lambda g=gen: self._tick(g))

    def _finish(self):
        cb = self._on_done
        self.cancel()
        if callable(cb):
            cb()

    def cancel(self):
        self._gen += 1
        self._phase = 'idle'
        self._ready = True
        if self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._canvas is not None:
            try:
                if self._canvas.winfo_exists():
                    self._canvas.destroy()
            except tk.TclError:
                pass
            self._canvas = None
        self.release_shield()
        self._stage_photo = None
        self._stage_item = None
        self._blend_photo = None
        self._blend_item = None
        self._live_img = None
        self._splash_end_img = None
        self._on_done = None
        try:
            if self._root.winfo_exists():
                self._set_root_alpha(self._root, 1.0)
        except tk.TclError:
            pass

    def destroy(self):
        self.cancel()
        self._shield_helper.destroy()
