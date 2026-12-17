"""Apply the Demo-only native palette across 4 seasons and weather dress-ups."""
from ui_demo_style import CLOUDY_COOL_DEFAULTS, SEASON_BASE_SPRING, THEME_DEFAULTS

# Only the six righthand design roles are independent values. The remaining
# chrome colors are aliases of the selected material, not a tint on logos,
# measured progress, text contrast, or semantic status indicators.
CORE = {
    'canvas': ('BG', 'APP_BG', 'CANVAS'),
    'surface': ('SURFACE', 'APP_SURFACE', 'SOURCE_CHIP'),
    'sidebar': ('SURFACE_ALT', 'APP_SURFACE_ALT', 'SIDEBAR_BG'),
    'border': ('BORDER', 'CARD_BORDER', 'APP_BORDER', 'LABEL_BORDER'),
    'source': ('SOURCE_SURFACE',),
    'track': ('CHART_TRACK', 'BAR_TRACK'),
}
SPRING = {
    'PRIMARY_SOFT': 'track', 'PRIMARY_SUBTLE': 'sidebar', 'HOVER': 'sidebar',
    'TINT': 'sidebar', 'DIVIDER': 'track', 'BORDER_STRONG': 'border',
    'APP_SURFACE_RAISED': 'sidebar', 'NAV_ACTIVE': 'track',
    'NAV_ACTIVE_BORDER': 'border', 'NAV_HOVER': 'sidebar', 'SELECTED': 'track',
    'TABLE_HEAD': 'sidebar', 'BUTTON_BG': 'sidebar', 'BUTTON_HOVER': 'track',
    'DISABLED_BG': 'track', 'SCROLL_TRACK': 'sidebar',
    'SCROLL_THUMB': '#a8b99e', 'SCROLL_THUMB_HOVER': '#94aa8b',
    'SCROLL_THUMB_ACTIVE': '#819877', 'LOG_BG': 'canvas', 'SUBTLE_BG': 'canvas',
    'CARD_SHADOW': 'track', 'CHART_GRID': 'track', 'HEADER_BG': 'sidebar',
    'SOURCE_CHIP_HOVER': 'sidebar', 'SOURCE_CHIP_BORDER': 'border',
    'SOURCE_COUNT_SURFACE': 'sidebar', 'SOURCE_STATUS_SURFACE': 'canvas',
    'SOURCE_STATUS_BORDER': 'border', 'BAR_TRACK_INSET': 'border',
    'BAR_TRACK_RIM': 'canvas', 'BAR_TRACK_HOVER': 'sidebar', 'BAR_NODATA': 'track',
    'BAR_SHEEN': 'canvas', 'BAR_PULSE': 'surface',
}
DYNAMIC = frozenset(SPRING) | frozenset(t for names in CORE.values() for t in names)
# Keep semantic accents and the cloudy asset's original light-blue gradient
# independent of the global palette.
MONITOR_ROLES = {
    'bg': 'BG', 'panel': 'SURFACE', 'raised': 'APP_SURFACE_RAISED',
    'border': 'BORDER', 'accent_wash': 'PRIMARY_SUBTLE', 'track': 'CHART_TRACK',
    'grid': 'DIVIDER', 'grid_strong': 'BORDER_STRONG', 'tooltip': 'SURFACE',
    'shadow': 'CARD_SHADOW', 'gauge_track': 'CHART_TRACK', 'gauge_surface': 'SURFACE',
    'scroll_thumb': 'SCROLL_THUMB', 'scroll_hover': 'SCROLL_THUMB_HOVER',
    'scroll_active': 'SCROLL_THUMB_ACTIVE',
}
EXTRAS = ('panel_alt', 'chip', 'log_bg')

SEASON_ORDER = ('spring', 'summer', 'autumn', 'winter')

SEASON_META = {
    'spring': {
        'key': 'spring',
        'name': '春 · 苔石新绿',
        'short': '春',
        'en': 'Spring · Moss & Stone',
        'tag': '默认主题',
        'hue': '136° OKLCH',
        'desc': '新苔与暖石 · 低饱和自然绿调',
        'swatches': ('#F8FBF5', '#EDF2E6', '#DEE7D3', '#6F9279', '#355E43'),
        'base': dict(SEASON_BASE_SPRING),
        'cloudy': dict(CLOUDY_COOL_DEFAULTS),
        'rainy': {
            'canvas': '#e4eae6',
            'surface': '#f1f5f2',
            'sidebar': '#d7e0da',
            'border': '#b4c2b9',
            'source': '#d7e0da',
            'track': '#c8d4cc',
        },
        'rainy_monitor': {
            'accent': '#466654',
            'accent_text': '#2e4d3b',
            'gauge_primary': '#587866',
        },
        'rainy_tokens': {
            'APP_ACCENT': '#2e4d3b',
            'PRIMARY_STRONG': '#2e4d3b',
            'SOURCE_CHIP_SELECTED': '#d3ddd6',
            'SOURCE_CHIP_SELECTED_HOVER': '#c9d5cd',
            'SOURCE_CHIP_PRESSED': '#bfcdc4',
            'SOURCE_COUNT_SELECTED': '#c4d2c8',
        },
        'foggy': {
            'canvas': '#eceee8',
            'surface': '#f7f8f3',
            'sidebar': '#e0e4dc',
            'border': '#c3c9bc',
            'source': '#e0e4dc',
            'track': '#d4dad0',
        },
        'foggy_monitor': {
            'accent': '#586e58',
            'accent_text': '#384c38',
            'gauge_primary': '#6a8269',
        },
        'foggy_tokens': {
            'APP_ACCENT': '#384c38',
            'PRIMARY_STRONG': '#384c38',
            'SOURCE_CHIP_SELECTED': '#d9dfd4',
            'SOURCE_CHIP_SELECTED_HOVER': '#cfd6c9',
            'SOURCE_CHIP_PRESSED': '#c5cdbe',
            'SOURCE_COUNT_SELECTED': '#cbd3c4',
        },
        'thunderstorm': {
            'canvas': '#dfe6e2',
            'surface': '#edf2ee',
            'sidebar': '#d1ddd6',
            'border': '#acbeb3',
            'source': '#d1ddd6',
            'track': '#c4d1c9',
        },
        'thunderstorm_monitor': {
            'accent': '#3a604b',
            'accent_text': '#234232',
            'gauge_primary': '#486e58',
        },
        'thunderstorm_tokens': {
            'APP_ACCENT': '#234232',
            'PRIMARY_STRONG': '#234232',
            'SOURCE_CHIP_SELECTED': '#c8d6ce',
            'SOURCE_CHIP_SELECTED_HOVER': '#bed0c5',
            'SOURCE_CHIP_PRESSED': '#b4c9bd',
            'SOURCE_SELECTION_INK': '#162b20',
            'SOURCE_COUNT_SELECTED': '#bccdc3',
        },
        'snowy': {
            'canvas': '#e6eff6',
            'surface': '#f6fafd',
            'sidebar': '#d8e6f1',
            'border': '#b3c7d8',
            'source': '#d8e6f1',
            'track': '#c7d8e6',
        },
        'snowy_monitor': {
            'accent': '#456e84',
            'accent_text': '#23475c',
            'gauge_primary': '#456e84',
        },
        'snowy_tokens': {
            'APP_ACCENT': '#23475c',
            'PRIMARY_STRONG': '#23475c',
            'SOURCE_CHIP_SELECTED': '#ccdde9',
            'SOURCE_CHIP_SELECTED_HOVER': '#c0d4e3',
            'SOURCE_CHIP_PRESSED': '#b4cadc',
            'SOURCE_SELECTION_BORDER': '#8fb0c6',
            'SOURCE_FOCUS': '#23475c',
            'SOURCE_SELECTION_INK': '#152d3c',
            'SOURCE_COUNT_SELECTED': '#bcd0e0',
            'SCROLL_THUMB': '#94b2c7',
            'SCROLL_THUMB_HOVER': '#7ea0b8',
            'SCROLL_THUMB_ACTIVE': '#688ca6',
        },
        'clear-day': dict(THEME_DEFAULTS),
        'scroll': ('#a8b99e', '#94aa8b', '#819877'),
        'tokens': {
            'PRIMARY': '#B7CDBB',
            'PRIMARY_STRONG': '#3A6348',
            'PRIMARY_HOVER': '#A9C0AE',
            'PRIMARY_ACTIVE': '#779B83',
            'ON_ACCENT': '#22352B',
            'APP_ACCENT': '#3A6348',
            'SOURCE_CHIP_SELECTED': '#E6ECE0',
            'SOURCE_CHIP_SELECTED_HOVER': '#DDE5D4',
            'SOURCE_CHIP_PRESSED': '#D4DEC8',
            'SOURCE_SELECTION_BORDER': '#9DB394',
            'SOURCE_FOCUS': '#456D52',
            'SOURCE_SELECTION_INK': '#1B3626',
            'SOURCE_COUNT_SELECTED': '#D2DFC6',
        },
        'monitor': {
            'accent': '#578266',
            'accent_text': '#355E43',
            'accent_soft': '#A9C0AE',
            'gauge_primary': '#6F9279',
            'gauge_secondary': '#8FAE96',
            'gauge_needle': '#3F5F4B',
            'gauge_label': '#3C4E42',
        },
        'gauge': {
            'tick_major': '#9AA788',
            'tick_minor': '#D1D5BF',
            'needle': '#3F5F4B',
            'hub': '#527B60',
        },
    },
    'summer': {
        'key': 'summer',
        'name': '夏 · 碧水松青',
        'short': '夏',
        'en': 'Summer · Pine & Stream',
        'tag': '清透冷调',
        'hue': '194° OKLCH',
        'desc': '松影与清溪 · 清透青绿冷调',
        'swatches': ('#F5FBFA', '#E6F3F1', '#D3E8E6', '#4E898B', '#2A4548'),
        'base': {
            'canvas': '#f5fbfa',
            'surface': '#ffffff',
            'sidebar': '#e6f3f1',
            'border': '#bfdbd8',
            'source': '#e6f3f1',
            'track': '#d3e8e6',
        },
        'cloudy': {
            'canvas': '#f2f9f9',
            'surface': '#fcfefe',
            'sidebar': '#e3f0ef',
            'border': '#bccfd0',
            'source': '#e3f0ef',
            'track': '#cfe3e3',
        },
        'rainy': {
            'canvas': '#e0e9ea',
            'surface': '#eef4f5',
            'sidebar': '#d1dfe1',
            'border': '#aabec2',
            'source': '#d1dfe1',
            'track': '#c0d2d5',
        },
        'rainy_monitor': {
            'accent': '#385f66',
            'accent_text': '#24474e',
            'gauge_primary': '#43737a',
        },
        'rainy_tokens': {
            'APP_ACCENT': '#24474e',
            'PRIMARY_STRONG': '#24474e',
            'SOURCE_CHIP_SELECTED': '#cad9dc',
            'SOURCE_CHIP_SELECTED_HOVER': '#bfd0d3',
            'SOURCE_CHIP_PRESSED': '#b4c7cb',
            'SOURCE_COUNT_SELECTED': '#b9cdd1',
        },
        'foggy': {
            'canvas': '#e8efef',
            'surface': '#f4f8f7',
            'sidebar': '#dae5e4',
            'border': '#bac9c7',
            'source': '#dae5e4',
            'track': '#ccd9d7',
        },
        'foggy_monitor': {
            'accent': '#476c6e',
            'accent_text': '#2a4b4d',
            'gauge_primary': '#577e80',
        },
        'foggy_tokens': {
            'APP_ACCENT': '#2a4b4d',
            'PRIMARY_STRONG': '#2a4b4d',
            'SOURCE_CHIP_SELECTED': '#d1dedc',
            'SOURCE_CHIP_SELECTED_HOVER': '#c6d5d3',
            'SOURCE_CHIP_PRESSED': '#bbccca',
            'SOURCE_COUNT_SELECTED': '#c2d2d0',
        },
        'thunderstorm': {
            'canvas': '#dae5e8',
            'surface': '#e9f1f3',
            'sidebar': '#cadbe0',
            'border': '#a3bac1',
            'source': '#cadbe0',
            'track': '#bccdd2',
        },
        'thunderstorm_monitor': {
            'accent': '#2a5c63',
            'accent_text': '#194349',
            'gauge_primary': '#356f75',
        },
        'thunderstorm_tokens': {
            'APP_ACCENT': '#194349',
            'PRIMARY_STRONG': '#194349',
            'SOURCE_CHIP_SELECTED': '#c2d4d9',
            'SOURCE_CHIP_SELECTED_HOVER': '#b7ccd2',
            'SOURCE_CHIP_PRESSED': '#acc4cb',
            'SOURCE_SELECTION_INK': '#132c30',
            'SOURCE_COUNT_SELECTED': '#b5cad0',
        },
        'snowy': {
            'canvas': '#e3f0f4',
            'surface': '#f5fafc',
            'sidebar': '#d5e7ee',
            'border': '#aec8d4',
            'source': '#d5e7ee',
            'track': '#c2dae3',
        },
        'snowy_monitor': {
            'accent': '#336b7e',
            'accent_text': '#1c4a59',
            'gauge_primary': '#336b7e',
        },
        'snowy_tokens': {
            'APP_ACCENT': '#1c4a59',
            'PRIMARY_STRONG': '#1c4a59',
            'SOURCE_CHIP_SELECTED': '#c8dfe8',
            'SOURCE_CHIP_SELECTED_HOVER': '#bdd6e1',
            'SOURCE_CHIP_PRESSED': '#b1cdd9',
            'SOURCE_SELECTION_BORDER': '#84afc0',
            'SOURCE_FOCUS': '#1c4a59',
            'SOURCE_SELECTION_INK': '#112f3a',
            'SOURCE_COUNT_SELECTED': '#b9d4df',
            'SCROLL_THUMB': '#8ab0bf',
            'SCROLL_THUMB_HOVER': '#749eae',
            'SCROLL_THUMB_ACTIVE': '#5f8b9c',
        },
        'clear-day': {
            'canvas': '#f6faf7',
            'surface': '#fdfefb',
            'sidebar': '#e8f2ee',
            'border': '#c5d8d2',
            'source': '#ebf4f0',
            'track': '#d7e6e1',
        },
        'scroll': ('#98c0be', '#82aeac', '#6c9b99'),
        'tokens': {
            'PRIMARY': '#A8CECC',
            'PRIMARY_STRONG': '#2F5C5F',
            'PRIMARY_HOVER': '#96C0BE',
            'PRIMARY_ACTIVE': '#4E898B',
            'ON_ACCENT': '#182D30',
            'APP_ACCENT': '#2F5C5F',
            'SOURCE_CHIP_SELECTED': '#DDF0EE',
            'SOURCE_CHIP_SELECTED_HOVER': '#D1E8E6',
            'SOURCE_CHIP_PRESSED': '#C4DFDD',
            'SOURCE_SELECTION_BORDER': '#86B5B3',
            'SOURCE_FOCUS': '#2F5C5F',
            'SOURCE_SELECTION_INK': '#163235',
            'SOURCE_COUNT_SELECTED': '#C5E3E0',
        },
        'monitor': {
            'accent': '#417376',
            'accent_text': '#264B4E',
            'accent_soft': '#98C0BE',
            'gauge_primary': '#4E898B',
            'gauge_secondary': '#75A8AA',
            'gauge_needle': '#2A4548',
            'gauge_label': '#2A4548',
        },
        'gauge': {
            'tick_major': '#7CA3A4',
            'tick_minor': '#C1D6D5',
            'needle': '#2A4548',
            'hub': '#417376',
        },
    },
    'autumn': {
        'key': 'autumn',
        'name': '秋 · 琥珀赭石',
        'short': '秋',
        'en': 'Autumn · Amber & Ochre',
        'tag': '温润暖调',
        'hue': '60° OKLCH',
        'desc': '秋叶与陶土 · 温润琥珀纸感',
        'swatches': ('#FDF9F3', '#F8EEE2', '#F1E1CC', '#A37044', '#543828'),
        'base': {
            'canvas': '#fdf9f3',
            'surface': '#ffffff',
            'sidebar': '#f8eee2',
            'border': '#e6d0b6',
            'source': '#f8eee2',
            'track': '#f1e1cc',
        },
        'cloudy': {
            'canvas': '#f8f5f0',
            'surface': '#fdfcfb',
            'sidebar': '#f1eae1',
            'border': '#dccab6',
            'source': '#f1eae1',
            'track': '#e8ddd0',
        },
        'rainy': {
            'canvas': '#eae5df',
            'surface': '#f5f2ee',
            'sidebar': '#ded7ce',
            'border': '#c2b7aa',
            'source': '#ded7ce',
            'track': '#d2c9be',
        },
        'rainy_monitor': {
            'accent': '#6e523d',
            'accent_text': '#4f3726',
            'gauge_primary': '#856248',
        },
        'rainy_tokens': {
            'APP_ACCENT': '#4f3726',
            'PRIMARY_STRONG': '#4f3726',
            'SOURCE_CHIP_SELECTED': '#dad1c7',
            'SOURCE_CHIP_SELECTED_HOVER': '#d1c7bb',
            'SOURCE_CHIP_PRESSED': '#c8bcb0',
            'SOURCE_COUNT_SELECTED': '#cec3b7',
        },
        'foggy': {
            'canvas': '#f1ece4',
            'surface': '#faf6f0',
            'sidebar': '#e6dfd4',
            'border': '#ccc0b0',
            'source': '#e6dfd4',
            'track': '#ddd4c7',
        },
        'foggy_monitor': {
            'accent': '#7e5f43',
            'accent_text': '#573e27',
            'gauge_primary': '#926f4f',
        },
        'foggy_tokens': {
            'APP_ACCENT': '#573e27',
            'PRIMARY_STRONG': '#573e27',
            'SOURCE_CHIP_SELECTED': '#e1d8cb',
            'SOURCE_CHIP_SELECTED_HOVER': '#d8cebf',
            'SOURCE_CHIP_PRESSED': '#cfc4b3',
            'SOURCE_COUNT_SELECTED': '#d4cab9',
        },
        'thunderstorm': {
            'canvas': '#e6e1dc',
            'surface': '#f3efea',
            'sidebar': '#d8d1c9',
            'border': '#b9aea3',
            'source': '#d8d1c9',
            'track': '#cbc2b8',
        },
        'thunderstorm_monitor': {
            'accent': '#634935',
            'accent_text': '#473222',
            'gauge_primary': '#7c5d46',
        },
        'thunderstorm_tokens': {
            'APP_ACCENT': '#473222',
            'PRIMARY_STRONG': '#473222',
            'SOURCE_CHIP_SELECTED': '#d4cbc2',
            'SOURCE_CHIP_SELECTED_HOVER': '#cbc1b7',
            'SOURCE_CHIP_PRESSED': '#c2b7ac',
            'SOURCE_SELECTION_INK': '#2e1f14',
            'SOURCE_COUNT_SELECTED': '#c8beb4',
        },
        'snowy': {
            'canvas': '#eceaf0',
            'surface': '#f8f7fa',
            'sidebar': '#e0dde7',
            'border': '#c2becd',
            'source': '#e0dde7',
            'track': '#d1cedc',
        },
        'snowy_monitor': {
            'accent': '#6a5b58',
            'accent_text': '#4a3d3b',
            'gauge_primary': '#6a5b58',
        },
        'snowy_tokens': {
            'APP_ACCENT': '#4a3d3b',
            'PRIMARY_STRONG': '#4a3d3b',
            'SOURCE_CHIP_SELECTED': '#d6d2de',
            'SOURCE_CHIP_SELECTED_HOVER': '#ccc8d5',
            'SOURCE_CHIP_PRESSED': '#c2bdcc',
            'SOURCE_SELECTION_BORDER': '#a19ab0',
            'SOURCE_FOCUS': '#4a3d3b',
            'SOURCE_SELECTION_INK': '#2d2422',
            'SOURCE_COUNT_SELECTED': '#cbc6d4',
            'SCROLL_THUMB': '#aba5b3',
            'SCROLL_THUMB_HOVER': '#9891a1',
            'SCROLL_THUMB_ACTIVE': '#847d8e',
        },
        'clear-day': {
            'canvas': '#fef8ef',
            'surface': '#fffdf9',
            'sidebar': '#f9ecdc',
            'border': '#e8cfa9',
            'source': '#faefe1',
            'track': '#f2dfc5',
        },
        'scroll': ('#cca987', '#bc9672', '#a9835e'),
        'tokens': {
            'PRIMARY': '#DEC0A1',
            'PRIMARY_STRONG': '#704A30',
            'PRIMARY_HOVER': '#D2B08D',
            'PRIMARY_ACTIVE': '#A37044',
            'ON_ACCENT': '#332016',
            'APP_ACCENT': '#704A30',
            'SOURCE_CHIP_SELECTED': '#F3E3D0',
            'SOURCE_CHIP_SELECTED_HOVER': '#ECD8C0',
            'SOURCE_CHIP_PRESSED': '#E3CCB0',
            'SOURCE_SELECTION_BORDER': '#C69F79',
            'SOURCE_FOCUS': '#704A30',
            'SOURCE_SELECTION_INK': '#3A2416',
            'SOURCE_COUNT_SELECTED': '#E8D0B5',
        },
        'monitor': {
            'accent': '#8B5D3A',
            'accent_text': '#5C3A21',
            'accent_soft': '#D2B08D',
            'gauge_primary': '#A37044',
            'gauge_secondary': '#BE926B',
            'gauge_needle': '#543828',
            'gauge_label': '#543828',
        },
        'gauge': {
            'tick_major': '#B39173',
            'tick_minor': '#DFCBB7',
            'needle': '#543828',
            'hub': '#704A30',
        },
    },
    'winter': {
        'key': 'winter',
        'name': '冬 · 寒雾岩蓝',
        'short': '冬',
        'en': 'Winter · Mist & Slate',
        'tag': '静谧岩蓝',
        'hue': '248° OKLCH',
        'desc': '寒雾与远山 · 极简静谧岩蓝',
        'swatches': ('#F7FAFD', '#EAF1F7', '#DAE5EF', '#688099', '#36414D'),
        'base': {
            'canvas': '#f7fafd',
            'surface': '#ffffff',
            'sidebar': '#eaf1f7',
            'border': '#c8d6e3',
            'source': '#eaf1f7',
            'track': '#dae5ef',
        },
        'cloudy': {
            'canvas': '#f3f7fb',
            'surface': '#fcfdfe',
            'sidebar': '#e5eef6',
            'border': '#c2d1df',
            'source': '#e5eef6',
            'track': '#d4e1ed',
        },
        'rainy': {
            'canvas': '#e2e7ee',
            'surface': '#eff3f7',
            'sidebar': '#d4dce6',
            'border': '#b1beca',
            'source': '#d4dce6',
            'track': '#c5d0dc',
        },
        'rainy_monitor': {
            'accent': '#475a70',
            'accent_text': '#2f4054',
            'gauge_primary': '#576d85',
        },
        'rainy_tokens': {
            'APP_ACCENT': '#2f4054',
            'PRIMARY_STRONG': '#2f4054',
            'SOURCE_CHIP_SELECTED': '#ced7e2',
            'SOURCE_CHIP_SELECTED_HOVER': '#c3cedb',
            'SOURCE_CHIP_PRESSED': '#b8c5d4',
            'SOURCE_COUNT_SELECTED': '#c0ccd9',
        },
        'foggy': {
            'canvas': '#eaecef',
            'surface': '#f4f6f9',
            'sidebar': '#dde1e8',
            'border': '#bfc6d2',
            'source': '#dde1e8',
            'track': '#cfd5e0',
        },
        'foggy_monitor': {
            'accent': '#55657a',
            'accent_text': '#354356',
            'gauge_primary': '#677990',
        },
        'foggy_tokens': {
            'APP_ACCENT': '#354356',
            'PRIMARY_STRONG': '#354356',
            'SOURCE_CHIP_SELECTED': '#d5dbe5',
            'SOURCE_CHIP_SELECTED_HOVER': '#cad1dd',
            'SOURCE_CHIP_PRESSED': '#bfc7d5',
            'SOURCE_COUNT_SELECTED': '#c7cedb',
        },
        'thunderstorm': {
            'canvas': '#dce2eb',
            'surface': '#ebf0f7',
            'sidebar': '#cdd6e3',
            'border': '#a7b4c7',
            'source': '#cdd6e3',
            'track': '#bfc9d8',
        },
        'thunderstorm_monitor': {
            'accent': '#3b5274',
            'accent_text': '#253854',
            'gauge_primary': '#4e678c',
        },
        'thunderstorm_tokens': {
            'APP_ACCENT': '#253854',
            'PRIMARY_STRONG': '#253854',
            'SOURCE_CHIP_SELECTED': '#c9d3e2',
            'SOURCE_CHIP_SELECTED_HOVER': '#bfcadb',
            'SOURCE_CHIP_PRESSED': '#b5c1d4',
            'SOURCE_SELECTION_INK': '#182538',
            'SOURCE_COUNT_SELECTED': '#bcc7d8',
        },
        'snowy': {
            'canvas': '#e2ebf4',
            'surface': '#f4f8fd',
            'sidebar': '#d3e1ef',
            'border': '#aec1d6',
            'source': '#d3e1ef',
            'track': '#c1d2e4',
        },
        'snowy_monitor': {
            'accent': '#416388',
            'accent_text': '#264261',
            'gauge_primary': '#416388',
        },
        'snowy_tokens': {
            'APP_ACCENT': '#264261',
            'PRIMARY_STRONG': '#264261',
            'SOURCE_CHIP_SELECTED': '#c8d7e8',
            'SOURCE_CHIP_SELECTED_HOVER': '#bccde1',
            'SOURCE_CHIP_PRESSED': '#b0c3d9',
            'SOURCE_SELECTION_BORDER': '#8ba6c4',
            'SOURCE_FOCUS': '#264261',
            'SOURCE_SELECTION_INK': '#15273d',
            'SOURCE_COUNT_SELECTED': '#b9cae0',
            'SCROLL_THUMB': '#93a9c4',
            'SCROLL_THUMB_HOVER': '#7d96b5',
            'SCROLL_THUMB_ACTIVE': '#6882a3',
        },
        'clear-day': {
            'canvas': '#f8f9fc',
            'surface': '#fefefd',
            'sidebar': '#ecf0f6',
            'border': '#cdd6e2',
            'source': '#eef2f7',
            'track': '#dde4ee',
        },
        'scroll': ('#a7b9cc', '#93a8be', '#7f96ae'),
        'tokens': {
            'PRIMARY': '#B6C7D8',
            'PRIMARY_STRONG': '#425366',
            'PRIMARY_HOVER': '#A5B9CD',
            'PRIMARY_ACTIVE': '#688099',
            'ON_ACCENT': '#1F2730',
            'APP_ACCENT': '#425366',
            'SOURCE_CHIP_SELECTED': '#E1EAF3',
            'SOURCE_CHIP_SELECTED_HOVER': '#D5E1EE',
            'SOURCE_CHIP_PRESSED': '#C9D8E7',
            'SOURCE_SELECTION_BORDER': '#94ABC2',
            'SOURCE_FOCUS': '#425366',
            'SOURCE_SELECTION_INK': '#1D2833',
            'SOURCE_COUNT_SELECTED': '#CEDCEB',
        },
        'monitor': {
            'accent': '#576B81',
            'accent_text': '#344252',
            'accent_soft': '#A7B9CC',
            'gauge_primary': '#688099',
            'gauge_secondary': '#899EB4',
            'gauge_needle': '#36414D',
            'gauge_label': '#36414D',
        },
        'gauge': {
            'tick_major': '#8B9CAF',
            'tick_minor': '#C6D2DF',
            'needle': '#36414D',
            'hub': '#576B81',
        },
    },
}

WEATHER_ORDER = ('clear-day', 'cloudy', 'rainy', 'foggy', 'thunderstorm', 'snowy')

WEATHER_META = {
    'clear-day': {
        'key': 'clear-day',
        'code': 'sunny',
        'name': '晴天',
        'title': '晴天 · 伴飞暖阳',
        'icon': 'sun',
        'implemented': True,
        'status': '可用',
        'badge': '晴朗暖光',
        'summary': '伴飞旋转暖阳与柔光进度弧尾',
        'detail': '明朗通透的日间氛围，伴随轻柔暖金光束',
        'accent': '#C87A19',
        'wash': '#FBF0D9',
    },
    'cloudy': {
        'key': 'cloudy',
        'code': 'cloudy',
        'name': '多云',
        'title': '多云 · 叠云轻浮',
        'icon': 'cloud',
        'implemented': True,
        'status': '可用',
        'badge': '轻云缓动',
        'summary': '双层云朵随进度错相轻浮',
        'detail': '柔和冷静的天光质感，动效轻缓克制',
        'accent': '#4B779E',
        'wash': '#E7F0F8',
    },
    'rainy': {
        'key': 'rainy',
        'code': 'rainy',
        'name': '雨天',
        'title': '雨天 · 水瓶落雨',
        'icon': 'rain',
        'implemented': True,
        'status': '可用',
        'badge': '细雨微湿',
        'summary': '雨滴落入弧面成流并蓄积浅水',
        'detail': '微湿清润的阴雨色调，水流沿轨缓落',
        'accent': '#0A5AD4',
        'wash': '#E8F1FD',
    },
    'foggy': {
        'key': 'foggy',
        'code': 'foggy',
        'name': '薄雾',
        'title': '薄雾 · 云雾黄灯',
        'icon': 'fog',
        'implemented': True,
        'status': '可用',
        'badge': '浮雾柔光',
        'summary': '轻柔云雾缭绕表盘与暖黄示灯',
        'detail': '核心读数清晰穿透浮雾，安静沉稳',
        'accent': '#B45309',
        'wash': '#FEF3C7',
    },
    'snowy': {
        'key': 'snowy',
        'code': 'snowy',
        'name': '瑞雪',
        'title': '瑞雪 · 霜蓝冬霁',
        'icon': 'snow',
        'implemented': True,
        'status': '可用',
        'badge': '薄雪轻落',
        'summary': '进度外缘轻覆薄雪与六角雪晶飘落',
        'detail': '清透霜蓝底色，积雪随重力自然凝结与滑落',
        'accent': '#456E84',
        'wash': '#E6EFF6',
    },
    'thunderstorm': {
        'key': 'thunderstorm',
        'code': 'thunderstorm',
        'name': '雷阵',
        'title': '雷阵 · 闪电充能',
        'icon': 'bolt',
        'implemented': True,
        'status': '可用',
        'badge': '云影电弧',
        'summary': '乌云漂浮与手绘电弧随输出闪动',
        'detail': '雨前沉静色调，高负载时电弧随之呼应',
        'accent': '#C69738',
        'wash': '#F5EFE0',
    },
}


def normalize_season(season=None):
    key = str(season or 'spring').strip().lower()
    return key if key in SEASON_META else 'spring'


def core_colors(weather, style, season='spring'):
    season_key = normalize_season(season)
    meta = SEASON_META[season_key]
    if season_key == 'spring':
        if weather == 'clear-day':
            defaults, section = THEME_DEFAULTS, style.get('theme', {})
        elif weather == 'cloudy':
            defaults, section = CLOUDY_COOL_DEFAULTS, style.get('season', {})
        elif weather == 'rainy':
            defaults, section = meta['rainy'], {}
        elif weather == 'foggy':
            defaults, section = meta['foggy'], {}
        elif weather == 'thunderstorm':
            defaults, section = meta['thunderstorm'], {}
        elif weather == 'snowy':
            defaults, section = meta['snowy'], {}
        else:
            defaults, section = SEASON_BASE_SPRING, {}
        return {role: section.get(role, {}).get('color', default)
                for role, default in defaults.items()}
    if weather == 'clear-day':
        defaults = meta['clear-day']
    elif weather == 'cloudy':
        defaults = meta['cloudy']
    elif weather == 'rainy':
        defaults = meta['rainy']
    elif weather == 'foggy':
        defaults = meta['foggy']
    elif weather == 'thunderstorm':
        defaults = meta['thunderstorm']
    elif weather == 'snowy':
        defaults = meta['snowy']
    else:
        defaults = meta['base']
    return dict(defaults)


def weather_colors(weather, style, warm, season='spring'):
    season_key = normalize_season(season)
    base = core_colors(weather, style, season=season_key)
    colors = dict(warm)
    if season_key != 'spring' or weather != 'clear-day':
        colors.update({key: base.get(source, source) for key, source in SPRING.items()})
    if season_key != 'spring':
        meta = SEASON_META[season_key]
        thumb, hover, active = meta['scroll']
        colors['SCROLL_THUMB'] = thumb
        colors['SCROLL_THUMB_HOVER'] = hover
        colors['SCROLL_THUMB_ACTIVE'] = active
        colors.update(meta['tokens'])
    if weather == 'rainy':
        colors.update(SEASON_META[season_key].get('rainy_tokens', {}))
    elif weather == 'foggy':
        colors.update(SEASON_META[season_key].get('foggy_tokens', {}))
    elif weather == 'thunderstorm':
        colors.update(SEASON_META[season_key].get('thunderstorm_tokens', {}))
    elif weather == 'snowy':
        colors.update(SEASON_META[season_key].get('snowy_tokens', {}))
    for role, names in CORE.items():
        colors.update(dict.fromkeys(names, base[role]))
    return base, colors
