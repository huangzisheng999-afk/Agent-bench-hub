"""Offline native Penpot boards for minimalist anime snow, driven by WebView2 scene records."""
import json
import uuid

from build_instrument_penpot import P, ROOT, ROLES, label, draw_dial, draw_card, save_board
from instrument_design import SNOW_PAGE, board_defaults

OUT = ROOT / 'bench-snowy-anime-minimal.penpot'
EVIDENCE = ROOT / 'evidence/snow'
ROLES.update(flake='飘雪微粒', crystal='六瓣冰晶', drift='弧缘积雪',
             shade='雪影描边', sparkle='星芒冰光', glint='雪面高光')
FIELDS = dict(flakes='雪粒密度', crystals='冰晶数量', speed='飘落 px/s', sway='摇曳幅度',
              drift='积雪厚度', sparkles='星芒数量', sheds='扬雪 / 分钟')


def package():
    P.NS = uuid.UUID('4b7e2a19-9c31-4e82-a51d-76e3f8102c44')
    page = P.Page(0, SNOW_PAGE)
    scenes = json.loads((EVIDENCE / 'scenes.json').read_text('utf8'))
    defaults = board_defaults(snow=True)
    style = defaults['snowy']
    used = set()

    def mark(side, role):
        key = f'[bench.dial.snowy.{side}.{role}]'
        if key in used:
            return ''
        used.add(key)
        return ' ' + key

    art = page.frame('snow-controls', '极简动漫雪落 · F4 读取带标记的属性和数字', 0, 0, 1224, 386)
    art.frame['fills'] = [P.ink(style['speed']['card']['color'])]

    def caption(x, y, value, size=14, binding='', width=120):
        label(art, str(value) + binding, str(value), x, y, size, '#162b3d', 600, width)

    caption(148, 38, '极简动漫雪落   /   降雪预设', 18, width=278)
    caption(741, 38, '监控画布')
    art.rect(794, 22, 66, 32, style['canvas'], 7, '#cdd9e3', '画布' + mark('paper', 'canvas'))
    caption(1004, 38, '目标帧率  24 – 60', width=168)
    caption(1137, 38, style['fps'], 18, mark('motion', 'fps'))
    for j, title in enumerate(FIELDS.values()):
        caption(225 + j * 148, 93, title)
    for i, (level, title) in enumerate(zip(('light', 'moderate', 'heavy'), ('小雪', '中雪', '大雪'))):
        y = 140 + i * 54
        art.rect(22, y - 21, 1180, 42, ['#f1f6fb', '#e6f0f8', '#dae8f4'][i], 9, None, title + ' · 参数底板')
        caption(80, y, title, 16)
        for j, field in enumerate(FIELDS):
            caption(225 + j * 148, y, style['levels'][level][field], 16, mark(level, field))

    for j, (key, name) in enumerate(zip(('gust', 'swell', 'delay', 'glint'),
            ('微风幅度  %', '疏密起伏  %', '右至左时差  ms', '星芒周期  0.1s'))):
        x = 28 + j * 296
        art.rect(x, 301, 277, 59, '#edf4fa', 9, None, name + ' · 参数底板')
        caption(x + 92, 330, name, 15, width=165)
        caption(x + 223, 330, style['flow'][key], 18, mark('flow', key), width=82)

    titles = ('春 · 小雪', '春 · 中雪', '春 · 大雪 · 主样式', '大雪 · 告警 ≥80%',
              '大雪 · 有采样零值', '大雪 · 暂无采样', '冬 · 大雪', '个性化 · 强度切换')
    for i, title in enumerate(titles):
        scene = scenes[i]
        art = page.frame(f'snow-{i}', title, 1304 * (i % 2), 482 + 478 * (i // 2), scene['w'], scene['h'])
        art.frame['fills'] = [P.ink(scene['bg'])]

        def binding(side, role, reveal=1):
            if i == 3 and side == 'context' and role == 'progress':
                return mark(side, 'alert')
            if i != 2 or role not in style[side] or role == 'alert':
                return ''
            return mark(side, role)

        for layer in scene['layers']:
            draw_card(art, layer, binding)
        for dial in scene['dials']:
            draw_dial(art, dial, binding)

    save_board(page, SNOW_PAGE, OUT, EVIDENCE, defaults, len(used))


if __name__ == '__main__':
    package()
