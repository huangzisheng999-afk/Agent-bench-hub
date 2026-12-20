"""Offline native boards driven by WebView2 scene records, never screenshots."""
import json
import uuid

from build_instrument_penpot import P, ROOT, ROLES, label, draw_dial, draw_card, save_board
from instrument_design import RAIN_PAGE, board_defaults

OUT = ROOT / 'bench-rainy-anime-droplets.penpot'
EVIDENCE = ROOT / 'evidence/rain'
ROLES.update(streak='阵风雨丝', impact='入射雨滴', splash='弧形水花与溅珠', film='贴弧水膜',wake='液桥与尾滴',
             bead='弧缘汇珠', glint='水珠高光', drip='边缘滴落')
FIELDS = dict(streaks='基准密度', speed='速度 px/s', slant='倾斜 %', hits='落点上限',
              beads='汇珠上限', glide='滑落速度', length='膜长 px', drips='滴落 / 分钟')


def package():
    P.NS = uuid.UUID('8c9a1f02-a65a-4f4f-916b-333085d23589')
    page = P.Page(0, RAIN_PAGE)
    scenes = json.loads((EVIDENCE/'scenes.json').read_text('utf8'))
    defaults = board_defaults(True)
    style = defaults['rainy']
    used = set()

    def mark(side, role):
        key = f'[bench.dial.rainy.{side}.{role}]'
        if key in used:
            return ''
        used.add(key)
        return ' '+key

    art = page.frame('rain-controls', '风过双表 · F4 读取带标记的属性和数字', 0, 0, 1224, 386)
    art.frame['fills'] = [P.ink(style['speed']['card']['color'])]

    def caption(x, y, value, size=14, binding='', width=112):
        label(art, str(value)+binding, str(value), x, y, size, '#183835', 600, width)

    caption(142, 38, '风过双表   /   降水预设', 18, width=258)
    caption(741, 38, '监控画布')
    art.rect(794, 22, 66, 32, style['canvas'], 7, '#bad4ce', '画布'+mark('paper','canvas'))
    caption(1004, 38, '目标帧率  24 – 60', width=168)
    caption(1137, 38, style['fps'], 18, mark('motion','fps'))
    for j, title in enumerate(FIELDS.values()):
        caption(215+j*133, 93, title)
    for i, (level, title) in enumerate(zip(('light','moderate','heavy'),('小雨','中雨','大雨'))):
        y = 140+i*54
        art.rect(22,y-21,1180,42,['#edf6f3','#e0eeec','#d0e6e5'][i],9,None,title+' · 参数底板')
        caption(80, y, title, 16)
        for j, field in enumerate(FIELDS):
            caption(215+j*133, y, style['levels'][level][field], 16, mark(level,field))

    for j,(key,name) in enumerate(zip(('gust','swell','delay','hold'),
            ('阵风幅度  %','疏密起伏  %','右至左时差  ms','挂滴基准  ms'))):
        x=28+j*296
        art.rect(x,301,277,59,'#edf6f6',9,None,name+' · 参数底板')
        caption(x+92,330,name,15,width=165)
        caption(x+223,330,style['flow'][key],18,mark('flow',key),width=82)

    for i, title in enumerate(('春 · 小雨','春 · 中雨','春 · 大雨 · 主样式','大雨 · 告警 ≥80%',
                               '大雨 · 有采样零值','大雨 · 暂无采样','冬 · 大雨','个性化 · 强度切换')):
        scene = scenes[i]
        art = page.frame(f'rain-{i}',title,1304*(i%2),482+478*(i//2),scene['w'],scene['h'])
        art.frame['fills'] = [P.ink(scene['bg'])]

        def binding(side, role, reveal=1):
            if i==3 and side=='context' and role=='progress':
                return mark(side,'alert')
            if i!=2 or role not in style[side] or role=='alert':
                return ''
            return mark(side,role)

        for layer in scene['layers']:
            draw_card(art, layer, binding)
        for dial in scene['dials']:
            draw_dial(art, dial, binding)

    # Keep one continuous event, as actually drawn. Omit the ambient rain
    # and unrelated dial markings here so each water layer stays selectable.
    frames=json.loads((EVIDENCE/'timeline.json').read_text('utf8'))
    art=page.frame('flow','主滴过程 · 大雨速度表实机关键帧',1304,0,1224,386)
    art.frame['fills']=[P.ink(style['canvas'])]
    for i,frame in enumerate(frames):
        x=17+i*171
        art.rect(x,17,163,352,style['speed']['card']['color'],12,None,'阶段 · '+frame['title'])
        caption(x+81,54,frame['title'],16)
        caption(x+81,339,f"{frame['time']:.3f} s",13)
        water=[cmd for cmd in frame['scene'] if cmd['role'] in
               ('progress','impact','splash','film','wake','bead','glint','drip')]
        def bind_water(side,role,reveal=1):
            return mark(side,role) if role in style[side] else ''
        draw_dial(art,dict(frame,x=x+160,y=205,w=0,h=0,scene=water),bind_water)
    save_board(page, RAIN_PAGE, OUT, EVIDENCE, defaults, len(used))


if __name__ == '__main__':
    package()

