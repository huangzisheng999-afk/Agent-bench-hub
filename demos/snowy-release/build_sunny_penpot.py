"""Export the warm theme and both sunny progress transitions as native shapes."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
win_fonts = Path(os.environ["WINDIR"])/"Fonts"
import sys
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile
import uuid

from fontTools.pens.basePen import BasePen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.svgLib.path import parse_path
from PIL import ImageFont

HERE = Path(__file__).resolve().parent
REF = HERE
sys.path[:0] = [str(HERE/'app'), str(REF)]
import build_penpot as P
from ui_demo_style import (BOARD_NAME, PAGE_NAME, SUNNY_ROLES, THEME_DEFAULTS,
                           read_penpot, theme_values)
from ui_gauge_weather import (CLEAR_DAY, SUN_ACCENT, SUN_BEAM,
                              SUN_ORBIT_DIAMETER, SUN_PERIOD,
                              SUN_PHASE_OFFSET_RING, SUN_STEPS,
                              beam_layers, sun_endpoint, transition_start)
from ui_precision import Dial
import ui_theme as T
from ui_theme import (GAUGE, GAUGE_MINOR_STEPS, MONITOR, SOURCE_CHIP_SELECTED,
                      SOURCE_SELECTION_BORDER, SOURCE_SELECTION_INK, SOURCE_STATUS_INK)
from ui_vector import blend, polar

NAME = 'Agent Bench · 晴天仪表盘（20s 伴飞暖阳 · 圆柱光束 · 字体协调）'
FORMS = HERE / 'app/assets/weather/clear-day.svg'
OUT = HERE / 'bench-ui-clarity.penpot'
TRACK_WIDTH = 272.0
P.NS = uuid.UUID('7e4a9b12-6d3c-4f21-98a4-5c1e8b3d2f04')
_NOTO_TTF = Path(f'{win_fonts}/NotoSansSC-VF.ttf')


def _harmonized_label(self, x, y, content, size=17, color=P.INK, bold=False):
    if _NOTO_TTF.is_file():
        font = ImageFont.truetype(str(_NOTO_TTF), round(size))
        try:
            font.set_variation_by_name('Bold' if bold else 'Medium')
        except Exception:
            pass
    else:
        p = f'{win_fonts}/' + ('msyhbd.ttc' if bold else 'msyh.ttc')
        font = ImageFont.truetype(p, round(size))
    w = font.getlength(content) * 1.15 + 12
    o = self.add(content, 'text', x, y, w, size * 1.3)
    weight = '700' if bold else '500'
    opts = dict(
        lineHeight='1.2', fontStyle='normal', textTransform='none',
        textAlign='left', fontId='gfont-noto-sans-sc', fontSize=str(size),
        fontWeight=weight, fontVariantId=weight, textDecoration='none',
        letterSpacing='0', fills=[P.ink(color)], fontFamily='Noto Sans SC',
    )
    o.update(
        growType='auto-width',
        content=dict(
            type='root', verticalAlign='top',
            children=[dict(type='paragraph-set',
                           children=[dict(opts, type='paragraph',
                                          children=[dict(opts, text=content)])])],
        ),
    )
    return o


P.Art.label = _harmonized_label


class ShapePath(BasePen):
    def __init__(self, move=lambda p: p):
        super().__init__()
        self.geom = BoundsPen(None)
        self.rows = []
        self.transform = move

    def _moveTo(self, point):
        x, y = self.transform(point)
        self.geom.moveTo((x, y))
        self.rows.append(dict(command='move-to', params=dict(x=x, y=y)))

    def _lineTo(self, point):
        x, y = self.transform(point)
        self.geom.lineTo((x, y))
        self.rows.append(dict(command='line-to', params=dict(x=x, y=y)))

    def _curveToOne(self, a, b, c):
        a, b, c = map(self.transform, (a, b, c))
        self.geom.curveTo(a, b, c)
        self.rows.append(dict(command='curve-to', params=dict(
            c1x=a[0], c1y=a[1], c2x=b[0], c2y=b[1], x=c[0], y=c[1])))

    def _closePath(self):
        self.geom.closePath()
        self.rows.append(dict(command='close-path'))

    def _endPath(self):
        self.geom.endPath()


def layer_name(side, role, name):
    roles = THEME_DEFAULTS if side == 'theme' else SUNNY_ROLES[side]
    return f'{name}  [bench.{side}.{role}]' if role in roles else name


def stroke(color, width, round_caps=False, cap_end=None):
    finish = {}
    if round_caps:
        finish['strokeCapStart'] = 'round'
        if cap_end is not False:
            finish['strokeCapEnd'] = 'round'
    return dict(strokeWidth=width, strokeAlignment='center', strokeStyle='solid',
                strokeColor=color, strokeOpacity=1, **finish)


def vector(board, name, path, fill=None, line=None, transform=lambda p: p, alpha=1):
    ox, oy = board.frame['x'], board.frame['y']
    def convert(p):
        x, y = transform(p)
        return x + ox, y + oy
    pen = ShapePath(convert)
    parse_path(path, pen)
    x, y, x1, y1 = pen.geom.bounds
    item = board.add(name, 'path', x-ox, y-oy, max(.01, x1-x), max(.01, y1-y))
    item.update(x=None, y=None, width=None, height=None, content=pen.rows,
                fills=[dict(fillColor=fill, fillOpacity=alpha)] if fill else [],
                strokes=[line] if line else [])
    return item


def circle(board, name, cx, cy, r, fills, strokes=()):
    item = board.add(name, 'circle', cx-r, cy-r, 2*r, 2*r)
    item.update(fills=list(fills), strokes=list(strokes))
    return item


def arc(cx, cy, r, start, end):
    x0, y0 = polar(cx, cy, r, start)
    x1, y1 = polar(cx, cy, r, end)
    return f'M{x0},{y0} A{r},{r} 0 {int(start-end>180)} 1 {x1},{y1}'


def polygon(points, close=True):
    return 'M' + ' L'.join(f'{x},{y}' for x, y in points) + (' Z' if close else '')


def center_text(board, cx, y, label, size, color, bold=False):
    item = board.label(cx, y, label, size, color, bold)
    new_x = item['x'] - item['width']/2
    delta = new_x - item['x']
    item['x'] = new_x
    for key in ('x', 'x1', 'x2'):
        item['selrect'][key] += delta
    for pt in item['points']:
        pt['x'] += delta
    return item


def draw_sun(board, side, sx, sy):
    svg = ET.parse(FORMS).getroot()
    by_id = {el.get('id'): el for el in svg.iter()}
    scale = SUN_ORBIT_DIAMETER / 128
    rays = [el for el in by_id['Rays'] if el.tag.endswith('}path')]
    angle_deg = 360 * SUN_PHASE_OFFSET_RING / SUN_STEPS if side == 'context' else 0.0
    rad = math.radians(angle_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)

    def ray_transform(p):
        dx, dy = p[0] - 64, p[1] - 64
        rx = dx * cos_a - dy * sin_a
        ry = dx * sin_a + dy * cos_a
        return sx + rx * scale, sy + ry * scale

    vector(board, layer_name(side, 'sun-rays', '☀ 光芒组 · 顺时针 · 共用周期'),
           ' '.join(el.get('d') for el in rays), fill=rays[0].get('fill'),
           transform=ray_transform)
    core = by_id['Core']
    ramp = by_id[core.get('fill')[5:-1]]
    stops = [dict(color=el.get('stop-color'), opacity=1,
                  offset=float(el.get('offset', 0))) for el in ramp]
    gradient = dict(type='linear', width=1, startX=.5, startY=0,
                    endX=.5, endY=1, stops=stops)
    core_r = float(core.get('r'))
    core_sw = float(core.get('stroke-width', 1))
    circle(board, layer_name(side, 'sun-core', '☀ 圆芯 · 渐变、描边'),
           sx, sy, core_r * scale, [dict(fillColorGradient=gradient, fillOpacity=1)],
           [stroke(core.get('stroke'), core_sw * scale)])


def draw_progress(board, side, cx, cy, r, start, end, w):
    base = MONITOR['gauge_primary']
    fade = transition_start(start, end)
    # These readouts are the mounted normal fixture (< 90° of visible arc).
    # Penpot clamps before the first gradient stop, so one native path covers
    # both the solid lead-in and its terminal transition.
    item = vector(board, layer_name(side, 'progress', '⟷ 进度弧 · 苔绿到 Logo 金'),
                  arc(cx, cy, r, start, end))
    bounds = item['selrect']
    def local(angle):
        x, y = polar(cx + board.frame['x'], cy + board.frame['y'], r, angle)
        return (x - bounds['x']) / bounds['width'], (y - bounds['y']) / bounds['height']
    ax, ay = local(fade)
    bx, by = local(end)
    gradient = dict(type='linear', width=1, startX=ax, startY=ay, endX=bx, endY=by,
                    stops=[dict(color=c, opacity=1, offset=i)
                           for i, c in enumerate((base, SUN_ACCENT))])
    line = stroke(base, w, round_caps=True)
    del line['strokeColor']
    item['strokes'] = [dict(line, strokeColorGradient=gradient)]


def draw_card(board, side, x0, y0, value, maximum):
    ring = side == 'context'
    card_w, card_h = 558, 374
    item = board.rect(x0, y0, card_w, card_h, MONITOR['panel'], 14, None,
                      '上下文卡片' if ring else
                      layer_name('theme', 'border', '模型输出速度卡片 · 全局边框'))
    item['strokes'] = [dict(stroke(MONITOR['border'], 1), strokeAlignment='inner')]
    board.label(x0+20, y0+13, '上下文占用' if ring else '模型输出速度',
                15, MONITOR['text'], True)
    if ring:
        board.label(x0+20, y0+37, '最近一次输入 / 上下文窗口', 12, MONITOR['faint'])
    board.rect(x0+card_w-74, y0+12, 54, 20, MONITOR['raised'], 8,
               MONITOR['border'], '实测徽标外框')
    center_text(board, x0+card_w-47, y0+13, '实测', 12, MONITOR['muted'], True)

    d = Dial(None, None, weather=CLEAR_DAY)
    d.configure(TRACK_WIDTH, mode='ring' if ring else 'dial', maximum=maximum)
    radius, w = d._geometry(d.size)
    cx, cy = x0+card_w/2, y0+54+d.size/2
    r = radius - w
    start, last = d.start, d.start + d.sweep
    theta = d.start + d.sweep*value/maximum
    track_name = '底轨 · 暖沙色'
    if not ring:
        track_name = layer_name('theme', 'track', '底轨 · 全局轨道描边')
    vector(board, track_name, arc(cx, cy, r, start, last),
           line=stroke(GAUGE['track'], w, round_caps=True))
    rim_outer, rim_width = d._rim_geometry(radius - w/2, w)
    vector(board, layer_name(side, 'rim', '底轨内缘 · 原版中性细描边'),
           arc(cx, cy, rim_outer-rim_width/2, start, last),
           line=stroke(GAUGE['track_rim'], rim_width, round_caps=True))
    for major in (False, True):
        mark = 'major' if major else 'minor'
        tick_r = r - (4.0 if ring else 5.5)
        tick_len = ((5.2 if major else 2.8) if ring else (8.6 if major else 4.0))
        angles = [start+d.sweep*i/GAUGE_MINOR_STEPS for i in range(GAUGE_MINOR_STEPS+1)
                  if (i % (GAUGE_MINOR_STEPS//4) == 0) == major]
        path = ' '.join(polygon([polar(cx, cy, tick_r, a),
                                  polar(cx, cy, tick_r-tick_len, a)], False) for a in angles)
        vector(board, layer_name(side, mark, '主刻度' if major else '次刻度'), path,
               line=stroke(GAUGE['tick_'+mark], 1.35 if major else .85, True))
    draw_progress(board, side, cx, cy, r, start, theta, w)

    sx, sy = polar(cx, cy, r, theta)
    if not ring:
        a = math.radians(theta)
        ux, uy = math.cos(a), -math.sin(a)
        px, py = -uy, ux
        tx, ty = polar(cx, cy, r-9, theta)
        fx, fy = polar(cx, cy, min(9, (r-9)*.085), theta+180)
        vector(board, '指针尾配重 · 读取侧定位',
               polygon([(cx, cy), (fx, fy)], False), line=stroke(GAUGE['needle'], 1.35, True))
        vector(board, layer_name(side, 'needle', '⟷ 指针主体 · 填充'),
               polygon([(tx, ty), (cx+px*1.22, cy+py*1.22),
                         (cx-px*1.22, cy-py*1.22)]), fill=GAUGE['needle'])
        circle(board, layer_name(side, 'hub', '⟷ 转轴 · 填充'), cx, cy, 4.3, [P.ink(GAUGE['hub'])])
        circle(board, '转轴小芯', cx, cy, 1.35, [P.ink(GAUGE['hub_core'])])
        beam_hex = '#%02X%02X%02X' % SUN_BEAM
        ox, oy = board.frame['x'], board.frame['y']
        for role, points, alpha in beam_layers((cx, cy), (sx, sy), w, dense=d.sun_beam_dense):
            label = '柔边' if role == 'beam-outer' else '内束'
            item = vector(board, layer_name(side, role, f'圆柱光束 · {label}'),
                          polygon(points))
            bounds = item['selrect']
            ax = (cx + ox - bounds['x']) / bounds['width']
            ay = (cy + oy - bounds['y']) / bounds['height']
            bx = (sx + ox - bounds['x']) / bounds['width']
            by = (sy + oy - bounds['y']) / bounds['height']
            gradient = dict(
                type='linear', width=1, startX=ax, startY=ay, endX=bx, endY=by,
                stops=[dict(color=beam_hex, opacity=0, offset=0),
                       dict(color=beam_hex, opacity=1, offset=1)])
            item['fills'] = [dict(fillColorGradient=gradient, fillOpacity=alpha / 255)]
        for i in range(5):
            xx, yy = polar(cx, cy, radius-w-25, start+d.sweep*i/4)
            center_text(board, xx, yy-6, str(round(maximum*i/4)), 13, GAUGE['label'], True)
    sun_x, sun_y = sun_endpoint((cx, cy), (sx, sy), w, 1.0)
    draw_sun(board, side, sun_x, sun_y)

    number = f'{value*100:.1f}%' if ring else f'{value:.1f}'
    middle_y = cy + radius*(-.04 if ring else .30)
    center_text(board, cx, middle_y-19, number, 31, GAUGE['value'], True)
    center_text(board, cx, middle_y+24, '上下文占用' if ring else 'token/s', 13, GAUGE['unit'], True)
    center_text(board, cx, middle_y+46, '最近一次请求' if ring else '生成中 8s', 13, GAUGE['status'])
    yy = y0+card_h-57
    vector(board, '统计区分隔线', polygon([(x0+20, yy), (x0+card_w-20, yy)], False),
           line=stroke(MONITOR['grid'], 1))
    stats = (('已用 Token', '184,000'), ('上下文容量', '1,000,000'), ('剩余', '816,000')) if ring else (
        ('输出累计', '154,200'), ('缓存 Token', '2,560,000'))
    for index, (label, shown) in enumerate(stats):
        xx = x0+20+index*(card_w-40)/len(stats)
        board.label(xx, yy+7, label, 13, MONITOR['faint'])
        board.label(xx, yy+26, shown, 20, MONITOR['text'], True)


def draw_shell(board, height=924):
    board.rect(0, 0, 1480, height, MONITOR['bg'],
               name=layer_name('theme', 'canvas', '窗口底色 · 全局画布'))
    board.rect(0, 0, 224, height, T.SIDEBAR_BG,
               name=layer_name('theme', 'sidebar', '侧栏背景 · 全局次级表面'))
    board.rect(16, 19, 38, 38, '#B7CDBB', 9, name='侧栏标记底色')
    board.label(23, 28, 'RM', 14, MONITOR['text'], True)
    board.label(67, 23, 'Agent Runtime', 15, MONITOR['text'], True)
    board.label(67, 46, 'MONITOR', 11, MONITOR['faint'], True)
    for i, title in enumerate(('实时监控', 'Agent 监控', '多 Agent 协作', '模型与 Agent', '个性化')):
        y = 78 + i*42
        if not i:
            board.rect(12, y, 200, 38, T.NAV_ACTIVE, 10, T.NAV_ACTIVE_BORDER, '选中导航背景')
            board.rect(18, y + 9, 3, 20, MONITOR['accent_text'], 1.5, name='选中导航指示条')
        board.label(56, y + 10, title, 13, MONITOR['text'] if not i else MONITOR['muted'], not i)

    board.label(250, 18, '实时监控', 21, MONITOR['text'], True)
    board.label(250, 48, 'Live Monitor · 运行现场与本机 Agent 实时面板', 13, MONITOR['faint'])
    x = 276
    board.rect(x, 96, 1137, 54, T.SOURCE_SURFACE, 16, MONITOR['border'],
               layer_name('theme', 'source', '数据源栏底色'))
    # Layered stack icon (native vector paths)
    ix, iy = x + 20, 115
    vector(board, '数据源图标 · 顶层菱形',
           polygon([(ix + 8, iy + 1.8), (ix + 14.2, iy + 5.0),
                    (ix + 8, iy + 8.2), (ix + 1.8, iy + 5.0)]),
           line=stroke(MONITOR['accent_text'], 1.45, round_caps=True))
    vector(board, '数据源图标 · 中下层线',
           polygon([(ix + 1.8, iy + 8.5), (ix + 8, iy + 11.7), (ix + 14.2, iy + 8.5)], False)
           + ' ' + polygon([(ix + 1.8, iy + 12.0), (ix + 8, iy + 15.2), (ix + 14.2, iy + 12.0)], False),
           line=stroke(MONITOR['accent_text'], 1.45, round_caps=True))
    board.label(x + 42, 114, '数据源', 13, MONITOR['text'], True)
    vector(board, '数据源分隔线', polygon([(x + 95, 111), (x + 95, 135)], False),
           line=stroke(T.BORDER_STRONG, 1))

    # Selected Auto chip
    board.rect(x + 107, 106, 70, 34, SOURCE_CHIP_SELECTED, 11,
               SOURCE_SELECTION_BORDER, '数据源选中芯片 · 自动')
    vector(board, '自动芯片菱形图标',
           polygon([(x + 123, 119), (x + 127, 123), (x + 123, 127), (x + 119, 123)]),
           fill=SOURCE_SELECTION_INK)
    board.label(x + 132, 114, '自动', 13, SOURCE_SELECTION_INK, True)

    chips = (
        (185, 110, 'Qoder', '2', MONITOR['warning']),
        (303, 148, 'WorkBuddy', '1', MONITOR['success']),
        (459, 160, 'WorkBuddy AI', '0', '#7C7263'),
    )
    for offset, width, title, count, dot_color in chips:
        cx0 = x + offset
        board.rect(cx0, 106, width, 34, T.SOURCE_CHIP, 11,
                   T.SOURCE_CHIP_BORDER, f'数据源芯片 · {title}')
        circle(board, f'数据源状态圆点 · {title}', cx0 + 15, 123, 3.75, [P.ink(dot_color)])
        board.label(cx0 + 25, 114, title, 13, MONITOR['text'], True)
        pw = 24
        px0 = cx0 + width - 12 - pw
        board.rect(px0, 113, pw, 20, T.SOURCE_COUNT_SURFACE, 7,
                   blend(T.SOURCE_COUNT_SURFACE, T.SOURCE_CHIP_BORDER, 0.25),
                   f'数据源计数胶囊 · {title}')
        center_text(board, px0 + pw / 2, 114, count, 13, MONITOR['text'], True)

    # Right status pill: 最近事件 18:41:09
    sx, sw = x + 972, 149
    board.rect(sx, 109, sw, 28, T.SOURCE_STATUS_SURFACE, 9,
               T.SOURCE_STATUS_BORDER, '最近事件状态胶囊')
    circle(board, '最近事件状态圆点', sx + 12, 123, 3.75, [P.ink(MONITOR['accent_text'])])
    board.label(sx + 22, 114, '最近事件', 13, SOURCE_STATUS_INK)
    board.label(sx + 80, 114, '18:41:09', 13, MONITOR['text'], True)

    board.rect(x, 162, 1137, 123, MONITOR['panel'], 14, MONITOR['border'],
               layer_name('theme', 'surface', '会话摘要卡片 · 全局卡片底色'))
    board.label(x + 20, 177, 'WorkBuddy', 18, MONITOR['text'], True)
    board.label(x + 136, 181, 'deepseek-v4.2-preview · max', 13, MONITOR['muted'])
    vector(board, '会话摘要分隔线', polygon([(x+20, 212), (x+1117, 212)], False),
           line=stroke(MONITOR['grid'], 1))
    board.label(x + 20, 223, '会话  实时监控数据接入验证', 14, MONITOR['text'], True)
    board.label(x + 20, 256, '会话时长  31:03', 13, MONITOR['muted'])


def package():
    with ZipFile(REF/'bench-controls.penpot') as archive:
        old = json.loads(archive.read('manifest.json'))['files'][0]
        template = json.loads(archive.read('files/'+old['id']+'.json'))
    page = P.Page(0, PAGE_NAME)
    art = page.frame('editable', BOARD_NAME, 0, 0, 1480, 924)
    art.frame['fills'] = [P.ink(MONITOR['bg'])]
    draw_shell(art)
    art.label(276, 308, 'Token 与上下文', 19, MONITOR['text'], True)
    draw_card(art, 'speed', 276, 342, 81.2, 200)
    draw_card(art, 'context', 855, 342, .184, 1)
    art.label(276, 746, '全局统一采用 Noto Sans SC Medium (500) / Bold (700) 2D 对称抗锯齿与等宽数字，匹配 Moss & Stone 柔和精密风格。',
              14, MONITOR['muted'])
    art.label(276, 780, '旋转一圈秒数（双表共用）：', 14, MONITOR['text'])
    timing = art.label(491, 780, f'{SUN_PERIOD:.1f}', 14, MONITOR['text'], True)
    timing['name'] = layer_name('speed', 'period', '⟷ 旋转周期秒数 · 编辑数字（2–20）')
    art.label(554, 780, '顺时针；连续动效在原生 Demo 播放。', 14, MONITOR['muted'])
    art.label(276, 818, '可编辑属性：渐变两端色、进度弧线宽、Logo、光束渐变与峰值透明度、边框及全局底色。', 13, MONITOR['muted'])
    fid = P.uid('file')
    meta = {k: template[k] for k in ('features', 'version', 'migrations') if k in template}
    meta.update(id=fid, name=NAME, revn=0, vern=0, isShared=False, options={})
    manifest = dict(type='penpot/export-files', version=1, generatedBy='bench-demo-editable/1',
                    files=[dict(id=fid, name=NAME, features=meta['features'])], relations=[])
    root = 'files/'+fid
    with ZipFile(OUT, 'w', ZIP_DEFLATED) as z:
        P.WRITE(z, 'manifest.json', manifest)
        P.WRITE(z, root+'.json', meta)
        prefix = root+'/pages/'+page.id
        P.WRITE(z, prefix+'.json', dict(id=page.id, index=0, name=page.name, background='#e8dfce'))
        for sid, shape in page.objects.items():
            P.WRITE(z, prefix+'/'+sid+'.json', shape)
    style = read_penpot(OUT)
    assert len(page.objects) > 50 and not P.DATA
    assert theme_values(style) == THEME_DEFAULTS
    print(f'{OUT} ({len(page.objects)} native layers, '
          f'{sum(map(len, style.values()))} linked design roles; {sha256(OUT.read_bytes()).hexdigest()[:12]})')


if __name__ == '__main__':
    package()
