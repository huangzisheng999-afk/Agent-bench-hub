"""Moss & Stone design tokens — soft organic precision.

Season controls the shared surfaces, with a separate sunny warm treatment.
Colour is used to mark meaning (success / warning / error / series identity),
never as decoration.  Every surface, text tone, gauge ring and chart series is
a token so contrast and hierarchy can be validated in one place.

Body, secondary and helper ink clear WCAG AA on the light monitor surfaces.
"""
import os
from pathlib import Path as _Path
import ui_demo_style as _design
from ui_demo_style import STYLE, theme_values
from ui_weather_palette import (
    DYNAMIC, EXTRAS, MONITOR_ROLES, SEASON_META, WEATHER_ORDER, normalize_season, weather_colors,
)

_HAS_NOTO = _Path(os.environ['WINDIR'], 'Fonts', 'NotoSansSC-VF.ttf').is_file()

# Read the editable global palette once, before Tk and its cached resources mount.
ACTIVE_THEME = theme_values(STYLE)

# ---------------------------------------------------------------- core surfaces
# One token sheet for every surface.  Components must reference these names,
# never a literal green: the two gauge cards, the source chips, the shell and
# the legacy pages all read the same values, so a single adjustment keeps the
# entire console coherent.
BG = ACTIVE_THEME['canvas']
SURFACE = ACTIVE_THEME['surface']
SURFACE_ALT = ACTIVE_THEME['sidebar']
INK = '#242119'
MUTED = '#463F33'
FAINT = '#595042'
PRIMARY = '#B7CDBB'            # moss fill for primary actions
PRIMARY_STRONG = '#3A6348'     # deep moss text / indicator
PRIMARY_HOVER = '#A9C0AE'
PRIMARY_ACTIVE = '#779B83'     # main green, used for real progress
PRIMARY_SOFT = '#EBE8D7'
PRIMARY_SUBTLE = '#F4F0E3'
ON_ACCENT = '#22352B'          # label on a moss fill
ACCENT_HOVER = PRIMARY_HOVER
SELECTED_TEXT = INK
HOVER = '#F1EADC'
TINT = PRIMARY_SUBTLE
BORDER = ACTIVE_THEME['border']
DIVIDER = '#EBE2D4'
CARD_BORDER = BORDER
BORDER_STRONG = '#D4C9B3'
SUCCESS = '#3B6648'
ERROR = '#9F5C55'
WARNING = '#B45309'
CYAN = '#4A6B64'               # info / live indicator (muted sage-teal)
INFO = '#5C7B70'
FONT = 'Noto Sans SC Medium' if _HAS_NOTO else 'Microsoft YaHei UI'
FONT_MEDIUM = FONT
FONT_BOLD = 'Noto Sans SC' if _HAS_NOTO else 'Microsoft YaHei UI'

# Named shell tokens (sidebar, top bar, cards).
APP_BG = BG
APP_SURFACE = SURFACE
APP_SURFACE_ALT = SURFACE_ALT         # sidebar
APP_SURFACE_RAISED = '#EEE7D8'
SIDEBAR_BG = APP_SURFACE_ALT
NAV_ACTIVE = PRIMARY_SOFT            # selected nav pill
NAV_ACTIVE_BORDER = '#E4DDC8'
NAV_HOVER = HOVER
APP_BORDER = BORDER
APP_TEXT = INK
APP_MUTED = MUTED
APP_ACCENT = PRIMARY_STRONG
APP_CYAN = CYAN
APP_SUCCESS = '#4F7458'
APP_WARNING = '#A44708'
APP_ERROR = '#9E5A55'

# Derived surfaces and state colors.  Keep every literal colour here so the
# application has a single source of truth when the palette changes.
SELECTED = '#E6E7D3'
LABEL_BORDER = BORDER
TABLE_HEAD = '#F6F0E5'
BUTTON_BG = '#EEE7D8'
BUTTON_HOVER = '#E9DFCD'
DISABLED_TEXT = '#8B978F'
DISABLED_BG = '#EBE3D4'
SUCCESS_TEXT = '#4F7458'
WARNING_TEXT = APP_WARNING
ERROR_TEXT = '#9E5A55'
CANVAS = BG
CHART_TRACK = ACTIVE_THEME['track']
# Capsule scrollbar: a 14px gutter that is always reserved (the Tk equivalent of
# scrollbar-gutter: stable), a 10px resting thumb that grows to 12px on
# hover/drag so the pill is genuinely grabbable, on a warm neutral track.  Colour
# and width cross-fade over 180ms; the thumb is held briefly across content
# rebuilds so a telemetry refresh can never make it blink out.
SCROLL_WIDTH = 14
SCROLL_THUMB_WIDTH = 10
SCROLL_THUMB_HOVER_WIDTH = 12
SCROLL_MIN_THUMB = 32
SCROLL_TRACK = '#F7F1E6'
SCROLL_THUMB = '#C5B89D'
SCROLL_THUMB_HOVER = '#B6A686'
SCROLL_THUMB_ACTIVE = '#A59575'
SCROLL_TRANSITION_MS = 140
LOG_BG = '#F7F6F1'
LOG_FG = '#3C4233'
SUBTLE_BG = '#F7F6F1'
CHIP_SUCCESS_BG = '#E7EEDD'
CHIP_WARNING_BG = '#FBECE2'
CHIP_ERROR_BG = '#F6E6E3'
CHIP_INFO_BG = '#E9EEE7'
CARD_SHADOW = '#EFE5D5'
CARD_SHADOW_DY = 2

# Chart and outcome tokens.  Fills are paired with distinct stipple patterns in
# the Tk widgets (and SVG hatches in the HTML report) so meaning never relies
# on colour alone.  The four series stay distinguishable without saturation.
CHART_PASS = '#7C8A61'
CHART_SCORING = '#C2A26C'
CHART_UNSCORED = '#A7AB9B'
CHART_SYSTEM = '#B87872'
CHART_PENDING = '#D8D6C8'
CHART_TEXT = INK
CHART_GRID = '#E7E5D9'
STATUS_READY = SUCCESS
STATUS_WARN = WARNING_TEXT
HEADER_BG = '#F5EEE0'

# Runtime Monitor palette: ivory surfaces, cream canvas and one
# low-saturation moss accent.  Shared by the monitor page, summary page and
# the instrument cluster so no widget invents its own green.
#
# Two accent roles, deliberately: ``accent`` is the drawing colour for arcs,
# ticks and indicators (needs contrast against the track, not against text),
# ``accent_text`` is the darker ink for small labels and chip captions so
# 8-9pt text still clears 4.5:1 on white and on accent_wash.
# Runtime Monitor palette.  Values are aliases of the core tokens so the
# monitor, shell, summary and instruments cannot drift apart.
MONITOR = {
    'bg': BG, 'panel': SURFACE, 'panel_alt': '#FBF7EE',
    'raised': APP_SURFACE_RAISED, 'border': BORDER,
    'text': INK, 'muted': MUTED, 'faint': FAINT,
    'accent': '#578266', 'accent_text': '#355E43',
    'accent_soft': '#A9C0AE', 'accent_wash': PRIMARY_SUBTLE,
    'secondary': CYAN, 'violet': CYAN, 'violet_soft': '#A9B8AF',
    'violet_wash': '#EDF3F0',
    'success': '#3B6648', 'success_wash': '#EDF4EA',
    'warning': WARNING_TEXT, 'warning_wash': '#FBECE2',
    'error': ERROR_TEXT, 'error_wash': '#F8EDEA',
    'track': CHART_TRACK, 'grid': DIVIDER, 'grid_strong': BORDER_STRONG,
    'chip': '#F6EFE3', 'tooltip': SURFACE, 'log_bg': '#FBF7EE',
    'shadow': CARD_SHADOW,
    'gauge_primary': '#6F9279', 'gauge_secondary': '#8FAE96',
    'gauge_cost': '#A98F63',
    'gauge_track': CHART_TRACK, 'gauge_needle': '#3F5F4B',
    'gauge_label': '#3C4E42', 'gauge_surface': SURFACE,
    'gauge_peak': '#B08F5C',
    'scroll_thumb': SCROLL_THUMB, 'scroll_hover': SCROLL_THUMB_HOVER,
    'scroll_active': SCROLL_THUMB_ACTIVE,
}

# Instrument grammar.  Both the speed dial and the context ring read these
# values; geometry may differ (a needle dial vs a ring) but stroke weight,
# tick style, cap shape and readout hierarchy stay identical.
GAUGE = {
    'track': CHART_TRACK,
    'track_rim': '#F3F7F1',       # restore the pre-gold, neutral inner hairline
    'tick_major': '#9AA788',
    'tick_minor': '#D1D5BF',
    'needle': '#3F5F4B',
    'hub': '#527B60',
    'hub_core': '#FBF6E8',
    'peak': '#B08F5C',
    'value': INK,
    'unit': MUTED,
    'status': FAINT,
    'label': MUTED,
    'value_empty': FAINT,
}
GAUGE_STROKE_RATIO = 14.0 / 272.0  # Tier C wide stroke (14.0 px at 272 px dial)
GAUGE_SWEEP = 220.0              # speed dial: semicircular sweep
GAUGE_START = 200.0              # lower-left, clockwise
GAUGE_RING_SWEEP = 260.0         # context ring: more closed, still same caps
GAUGE_RING_START = 220.0
GAUGE_MINOR_STEPS = 44           # 5 major ticks, 40 minor ticks
GAUGE_FRAME_MS = 33
GAUGE_SPRING = 150.0             # critically damped, settles in ~0.35 s

# Display scaling is quantised to the values Windows actually offers.  Tk's
# ``tk scaling`` reports 1.33399 at nominally 100 %, which would otherwise be
# read as 100.05 % and shift every logical coordinate by a fraction of a pixel.
DPI_SCALES = (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0)


def snap_scale(value):
    """Clamp a measured DPI ratio to the nearest real Windows scale step."""
    value = max(1.0, float(value or 1.0))
    for step in DPI_SCALES:
        if abs(value - step) <= 0.03:
            return step
    return round(value, 2)

# Spacing, radius and typography tokens.  Every spacing value is a multiple
# of 4 (2 is reserved for optical nudges inside a control).
SPACE_XXS = 2
SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 12
SPACE_LG = 16
SPACE_XL = 24
SPACE_XXL = 32
RADIUS_XS = 6
RADIUS_SM = 9
RADIUS_CONTROL = 9
RADIUS_CARD = 14
RADIUS_BUTTON = 10
RADIUS_LG = 17
RADIUS_XL = 21
RADIUS_PANEL = 24

# One control grammar: primary actions 36px, compact pills 30px, hairline 1.2px
# borders and a 1.5px focus stroke everywhere.
BUTTON_HEIGHT = 36
CONTROL_HEIGHT = 30
CONTROL_STROKE = 1.2
FOCUS_STROKE = 1.5
CHART_STROKE = 1.8

# Single canonical typography scale (native Tk points; ~96 dpi logical px in comments).
TYPE_BADGE = 9             # 12 px: badges, micro captions, range annotations
TYPE_AUX = 10              # 13 px: supporting text, tick labels
TYPE_CONTROL = 10          # 13 px: filters, navigation, time stamp
TYPE_BODY = 10             # 13 px: body and metadata values
TYPE_CARD = 11             # 15 px: card title, session/task
TYPE_SECTION = 13          # 17 px: section title / Agent identity
TYPE_PAGE = 16             # 21 px: page title across all 5 views
TYPE_METRIC_SMALL = 15     # 20 px: instrument footer or compact metric
TYPE_METRIC = 24           # 32 px: key readouts
TYPE_METRIC_EMPTY = 15
SECTION_HEADER_HEIGHT = 36
CARD_VALUE_TOP = 37
CARD_NOTE_INSET = 28

WHITE = '#FFFFFF'
AGENT_FALLBACK = '#7D8B60'
AGENT_MONOGRAM_DARK = '#2F3428'

SOURCE_BAR_HEIGHT = 54
SOURCE_CHIP_HEIGHT = 34
SOURCE_BAR_RADIUS = 16
SOURCE_CHIP_RADIUS = 11
SOURCE_COUNT_DIGITS = 2
SOURCE_SURFACE = ACTIVE_THEME['source']
SOURCE_CHIP = SURFACE
SOURCE_CHIP_HOVER = '#F3EFE4'
SOURCE_CHIP_SELECTED = '#E6ECE0'
SOURCE_CHIP_SELECTED_HOVER = '#DDE5D4'
SOURCE_CHIP_PRESSED = '#D4DEC8'
SOURCE_CHIP_BORDER = '#D7CBB6'
SOURCE_SELECTION_BORDER = '#9DB394'
SOURCE_FOCUS = '#456D52'
SOURCE_SELECTION_INK = '#1B3626'
SOURCE_COUNT_SURFACE = '#EFE8D8'
SOURCE_COUNT_SELECTED = '#D2DFC6'
SOURCE_STATUS_SURFACE = '#FBF8F1'
SOURCE_STATUS_BORDER = '#D9CEB9'
SOURCE_STATUS_INK = '#3A3429'
SOURCE_INACTIVE_DOT = '#7C7263'
SOURCE_FRAME_MS = 16

AGENT_COLORS = {
    'codex': '#4B6B7C',
    'claude': '#B0876C',
    'antigravity': '#5473A6',
    'qoder': '#6C8378',
    'codebuddy': '#7D8B60',
    'workbuddy': '#6A8B70',
    'workbuddy-ai': '#547D82',
    'pi': '#A08A5E',
    'opencode': '#7A6F8C',
    'dsh': '#4D738A',
    'zcode': '#8E735B',
    'trae-cn': '#5F7F6D',
    'ollama': '#6B747B',
}
AGENT_COLOR_NAMES = {
    'codex': 'Slate', 'claude': 'Clay', 'antigravity': 'Cobalt',
    'qoder': 'Sage', 'codebuddy': 'Moss', 'workbuddy': 'Fern',
    'workbuddy-ai': 'Teal', 'pi': 'Ochre', 'opencode': 'Plum',
    'dsh': 'Harbor', 'zcode': 'Umber', 'trae-cn': 'Pine', 'ollama': 'Ash',
}

# Value numerals must never reflow a card when a digit changes.  Noto Sans SC
# carries tabular figures across Regular, Medium (500) and Bold (700) plus full
# 2D symmetric ClearType smoothing (gasp=10) at every UI size, matching CJK
# and Latin metrics on one shared baseline.
FONT_NUM = 'Noto Sans SC' if _HAS_NOTO else 'Segoe UI'
FONT_TIMER = FONT_NUM
FONT_MONO = 'Cascadia Mono'

_HARMONIZED_FAMILIES = {
    FONT, FONT_MEDIUM, FONT_BOLD, FONT_NUM, FONT_TIMER,
    'Noto Sans SC', 'Noto Sans SC Medium', 'Microsoft YaHei UI',
    '微软雅黑', 'Segoe UI', 'Cascadia Mono',
}


def has_cjk(text=''):
    """Return True when ``text`` contains CJK ideographs or fullwidth glyphs."""
    text = '' if text is None else str(text)
    return any(
        '\u2e80' <= ch <= '\u9fff'
        or '\uf900' <= ch <= '\ufaff'
        or '\uff00' <= ch <= '\uffef'
        for ch in text
    )


def text_font_family(text=''):
    """Select FONT_NUM for Latin/numeric strings and FONT when CJK is present."""
    text = '' if text is None else str(text)
    return FONT_NUM if text and not has_cjk(text) else FONT


def resolve_font_family(family=None, weight='normal'):
    """Use Medium (500) for regular UI copy and Bold (700) for bold hierarchy."""
    fam = family or FONT
    if fam in _HARMONIZED_FAMILIES:
        return FONT_BOLD if weight == 'bold' else FONT_MEDIUM
    return fam


def ui_font(size=TYPE_BODY, weight='normal', family=None):
    """Tuple font descriptor using Medium (500) for normal and Bold (700) for bold."""
    resolved = resolve_font_family(family, weight)
    return (resolved, size, 'bold') if weight == 'bold' else (resolved, size)


def make_font(root=None, *, family=None, size=TYPE_BODY, weight='normal'):
    """Create a tkfont.Font with harmonized Medium (500) / Bold (700) family."""
    import tkinter.font as tkfont
    resolved = resolve_font_family(family, weight)
    kwargs = {'family': resolved, 'size': size, 'weight': weight}
    if root is not None:
        kwargs['root'] = root
    return tkfont.Font(**kwargs)

def fit_text(font, text, width, suffix='…', scale=1.0):
    """Canonical binary-search ellipsis truncation in logical layout units."""
    text = '' if text is None else str(text)
    if width <= 0:
        return ''
    limit = width * max(1.0, float(scale))
    if font.measure(text) <= limit:
        return text
    if font.measure(suffix) > limit:
        return ''
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid] + suffix) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo] + suffix) if lo else suffix


# Motion tokens (milliseconds).  Gauges use their own critically-damped
# spring (30 fps) and never delay the numeric readout.
MOTION_HOVER = 150
MOTION_FAST = 150
MOTION_CONTROL = 200
MOTION_PANEL = 260
MOTION_DRAWER = 260
MOTION_EASE = 'ease-out'

# ---------------------------------------------------------------- capsule bars
# One capsule grammar for every progress bar (Agent comparison rows, Benchmark
# outcome composition, run progress, budget meters): full-radius tracks, soft
# material depth, and Astra-style motion.  Heights are logical px at 96 dpi and
# scale with the display; radii are always height / 2 (computed in ui_bars).
BAR_HEIGHT_AGENT = 15        # Agent status / comparison rows
BAR_HEIGHT_BENCH = 22        # Benchmark segmented composition bar
BAR_HEIGHT_ROW = 15          # per-outcome rows in the result chart
BAR_HEIGHT_COMPACT = 9       # run progress / budget meters

# Track material: warm sand with a whisper of inset depth.
BAR_TRACK = CHART_TRACK
BAR_TRACK_INSET = '#E2D9C6'
BAR_TRACK_RIM = '#FBF7EB'
BAR_TRACK_HOVER = '#E7DECB'
BAR_NODATA = '#E0DACE'

# Fill material: same-hue top light for each status colour is derived in
# ui_bars with blend(); the base colours stay the chart outcome tokens.
BAR_SHEEN = '#F9F4E8'
BAR_PULSE = '#FFFDF8'

# Motion: sub-300ms UI budgets and Qoder-aligned custom cubic-bezier curves.
BAR_ENTRANCE_MS = 260
BAR_UPDATE_MS = 200
BAR_PULSE_MS = 240
BAR_SHEEN_PERIOD_MS = 2600
BAR_FRAME_MS = 33             # ~30 fps, same budget as the gauge loop
# Strong ease-out (0.23, 1, 0.32, 1) for bars; Qoder curves for tabs, drawer & theme.
BAR_EASE = (0.23, 1.0, 0.32, 1.0)
DRAWER_EASE = (0.2, 0.8, 0.2, 1.0)
DRAWER_OPEN_MS = 240
DRAWER_CLOSE_MS = 200
TABS_SLIDE_MS = 250
TABS_SLIDE_EASE = (0.22, 1.0, 0.36, 1.0)
THEME_FADE_MS = 160
THEME_FADE_EASE = (0.0, 0.0, 0.58, 1.0)
PAGE_REVEAL_MS = 180
PAGE_REVEAL_EASE = (0.2, 0.8, 0.2, 1.0)


ACTIVE_SEASON = 'spring'
ACTIVE_WEATHER = 'clear-day'

_SEASON_TOKEN_KEYS = frozenset(SEASON_META['spring']['tokens'])
_WARM = {name: globals()[name] for name in (DYNAMIC | _SEASON_TOKEN_KEYS)}
_WARM_EXTRAS = {key: MONITOR[key] for key in EXTRAS}
_WARM_MONITOR = {key: MONITOR[key] for key in SEASON_META['spring']['monitor']}
_WARM_GAUGE = {key: GAUGE[key] for key in SEASON_META['spring']['gauge']}


def apply_weather_palette(weather, style=None, season='spring'):
    """Select the palette before mounting the native view, not at logo paint."""
    global ACTIVE_SEASON, ACTIVE_WEATHER
    season_key = normalize_season(season)
    ACTIVE_SEASON = season_key
    ACTIVE_WEATHER = weather = weather if weather in WEATHER_ORDER else 'clear-day'
    base, tokens = weather_colors(
        weather, _design.STYLE if style is None else style, _WARM, season=season_key)
    ACTIVE_THEME.update(base)
    globals().update(tokens)
    MONITOR.update({role: tokens[token] for role, token in MONITOR_ROLES.items()})
    MONITOR.update(_WARM_MONITOR if season_key == 'spring'
                   else SEASON_META[season_key]['monitor'])
    if ACTIVE_WEATHER == 'rainy':
        MONITOR.update(SEASON_META[season_key].get('rainy_monitor', {}))
    elif ACTIVE_WEATHER == 'snowy':
        MONITOR.update(SEASON_META[season_key].get('snowy_monitor', {}))
    MONITOR.update(_WARM_EXTRAS if (season_key == 'spring' and weather == 'clear-day') else
                   dict(panel_alt=base['canvas'], chip=base['source'], log_bg=base['canvas']))
    GAUGE.update(_WARM_GAUGE if season_key == 'spring'
                 else SEASON_META[season_key]['gauge'])
    GAUGE['track'] = base['track']
    # Keep primary button & active accent tokens synchronized with weather overrides.
    if ACTIVE_WEATHER in ('rainy', 'snowy'):
        globals()['PRIMARY'] = globals()['SOURCE_CHIP_SELECTED']
        globals()['PRIMARY_HOVER'] = globals()['SOURCE_CHIP_SELECTED_HOVER']
        globals()['ACCENT_HOVER'] = globals()['SOURCE_CHIP_SELECTED_HOVER']
        globals()['PRIMARY_ACTIVE'] = MONITOR['accent']
        globals()['ON_ACCENT'] = globals()['SOURCE_SELECTION_INK']
        if ACTIVE_WEATHER == 'snowy':
            GAUGE['needle'] = MONITOR['accent_text']
            GAUGE['hub'] = MONITOR['accent']
    else:
        globals()['ACCENT_HOVER'] = globals()['PRIMARY_HOVER']
    return base


def export_design_tokens():
    """Return a structured three-layer (primitive -> semantic -> component) token catalog."""
    return {
        'schema': 'agent-bench/design-tokens/v1',
        'active': {
            'season': ACTIVE_SEASON,
            'weather': ACTIVE_WEATHER,
        },
        'primitive': {
            'surface': dict(ACTIVE_THEME),
            'spacing': {
                'xxs': SPACE_XXS, 'xs': SPACE_XS, 'sm': SPACE_SM,
                'md': SPACE_MD, 'lg': SPACE_LG, 'xl': SPACE_XL, 'xxl': SPACE_XXL,
            },
            'radius': {
                'xs': RADIUS_XS, 'sm': RADIUS_SM, 'control': RADIUS_CONTROL,
                'button': RADIUS_BUTTON, 'card': RADIUS_CARD,
                'lg': RADIUS_LG, 'xl': RADIUS_XL, 'panel': RADIUS_PANEL,
            },
            'typography': {
                'family': {'ui': FONT, 'bold': FONT_BOLD, 'numeric': FONT_NUM, 'mono': FONT_MONO},
                'scale_pt': {
                    'badge': TYPE_BADGE, 'aux': TYPE_AUX, 'control': TYPE_CONTROL,
                    'body': TYPE_BODY, 'card': TYPE_CARD, 'section': TYPE_SECTION,
                    'page': TYPE_PAGE, 'metric_small': TYPE_METRIC_SMALL,
                    'metric': TYPE_METRIC, 'metric_empty': TYPE_METRIC_EMPTY,
                },
            },
            'motion_ms': {
                'hover': MOTION_HOVER, 'fast': MOTION_FAST, 'control': MOTION_CONTROL,
                'panel': MOTION_PANEL, 'drawer': MOTION_DRAWER,
                'drawer_open': DRAWER_OPEN_MS, 'drawer_close': DRAWER_CLOSE_MS,
                'tabs_slide': TABS_SLIDE_MS, 'theme_fade': THEME_FADE_MS,
                'page_reveal': PAGE_REVEAL_MS,
                'scroll': SCROLL_TRANSITION_MS, 'gauge_frame': GAUGE_FRAME_MS,
            },
            'seasons': {
                key: {
                    'name': meta['name'],
                    'swatches': list(meta['swatches']),
                    'base': dict(meta['base']),
                }
                for key, meta in SEASON_META.items()
            },
        },
        'semantic': {
            'text': {'primary': INK, 'muted': MUTED, 'faint': FAINT, 'on_accent': ON_ACCENT},
            'status': {
                'success': SUCCESS, 'warning': WARNING, 'error': ERROR, 'info': INFO,
                'success_wash': MONITOR['success_wash'], 'warning_wash': MONITOR['warning_wash'],
                'error_wash': MONITOR['error_wash'],
            },
            'accent': {
                'primary': PRIMARY, 'primary_hover': PRIMARY_HOVER,
                'primary_active': PRIMARY_ACTIVE, 'primary_strong': PRIMARY_STRONG,
                'monitor_accent': MONITOR['accent'], 'monitor_accent_text': MONITOR['accent_text'],
            },
            'border': {'default': BORDER, 'strong': BORDER_STRONG, 'divider': DIVIDER, 'focus': SOURCE_FOCUS},
        },
        'component': {
            'button': {
                'height': BUTTON_HEIGHT, 'radius': RADIUS_BUTTON, 'stroke': CONTROL_STROKE,
                'focus_stroke': FOCUS_STROKE,
                'states': {
                    'default': {'bg': BUTTON_BG, 'border': BORDER_STRONG, 'text': INK},
                    'hover': {'bg': BUTTON_HOVER, 'border': BORDER_STRONG, 'text': INK},
                    'pressed': {'bg': SOURCE_CHIP_PRESSED, 'border': SOURCE_SELECTION_BORDER, 'text': SOURCE_SELECTION_INK},
                    'focus': {'bg': BUTTON_BG, 'border': SOURCE_FOCUS, 'text': INK},
                    'disabled': {'bg': APP_SURFACE_ALT, 'border': None, 'text': DISABLED_TEXT},
                },
            },
            'source_bar': {
                'height': SOURCE_BAR_HEIGHT, 'chip_height': SOURCE_CHIP_HEIGHT,
                'radius': SOURCE_BAR_RADIUS, 'chip_radius': SOURCE_CHIP_RADIUS,
                'surface': SOURCE_SURFACE, 'selected_bg': SOURCE_CHIP_SELECTED,
                'selected_border': SOURCE_SELECTION_BORDER, 'selected_text': SOURCE_SELECTION_INK,
                'inactive_dot': SOURCE_INACTIVE_DOT,
            },
            'gauge': dict(GAUGE),
            'scrollbar': {
                'width': SCROLL_WIDTH, 'thumb_width': SCROLL_THUMB_WIDTH,
                'thumb_hover_width': SCROLL_THUMB_HOVER_WIDTH,
                'thumb': SCROLL_THUMB, 'thumb_hover': SCROLL_THUMB_HOVER,
                'thumb_active': SCROLL_THUMB_ACTIVE,
            },
        },
    }
