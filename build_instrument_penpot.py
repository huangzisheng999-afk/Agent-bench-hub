"""Generate editable native Penpot layers from verify_instruments.py boards.
No rasters, screenshot tracing, live agent data or network dependencies.
"""
import json
import math
from pathlib import Path
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from build_sunny_penpot import P, vector, circle, stroke, polygon
from instrument_design import board_defaults, PAGE, TAG, defaults
from focus_design import read_focus

ROOT = Path(__file__).resolve().parent
EVIDENCE = ROOT / 'evidence/gauges'
OUT = ROOT / 'bench-sunny-cloudy.penpot'
NAME = 'Agent Bench · 晴天伴飞与多云微冷双仪表'
P.NS = uuid.UUID('6eb5e40a-ccad-4a87-bf58-fef72316ed58')
ROLES = dict(track='底轨', rim='内缘', major='主刻度', minor='次刻度', progress='进度弧',
             needle='锥形指针', hub='转轴', pin='轴芯', counterweight='尾配重',
             label='刻度字', value='读数', unit='单位', status='采样状态', lead='进度前段',
             behind='后景云', front='前景云')
ROLES.update({'beam-inner':'圆柱光束 · 内束','beam-outer':'圆柱光束 · 柔边',
              'sun-rays':'伴飞暖阳 · 八道光芒','sun-core':'伴飞暖阳 · 渐变圆芯'})


def label(art, name, text, x, y, size, color, weight=500, width=150, centered=True):
    """x/y describe the physical text center, not its baseline."""
    weight = str(weight)
    h = size*1.3
    obj = art.add(name, 'text', x-width/2 if centered else x, y-h/2, width, h)
    opts = dict(lineHeight='1.2',fontStyle='normal',textTransform='none',
                textAlign='center' if centered else 'left',fontId='gfont-noto-sans-sc',
                fontSize=f'{size:g}',fontWeight=weight,fontVariantId=weight,
                textDecoration='none',letterSpacing='0',fills=[P.ink(color)],fontFamily='Noto Sans SC')
    obj.update(growType='fixed',content=dict(type='root',verticalAlign='center',
        children=[dict(type='paragraph-set',children=[
            dict(opts,type='paragraph',children=[dict(opts,text=text)])])]))
    return obj


def ramp(item, value, transform):
    bounds = item['selrect']
    def project(point):
        x,y = transform(point)
        return ((x-bounds['x'])/bounds['width'],(y-bounds['y'])/bounds['height'])
    a,b = project(value['from']),project(value['to'])
    return dict(type='linear',width=1,startX=a[0],startY=a[1],endX=b[0],endY=b[1],
                stops=[dict(offset=0,color=value['a'],opacity=value['alpha']),
                       dict(offset=1,color=value['b'],opacity=1)])


def draw_dial(art, dial, binding):
    cx,cy = dial['x'] + dial['w']/2,dial['y'] + dial['h']/2
    scale = dial['width']/272
    side = dial['side']
    for cmd in dial['scene']:
        role,kind = cmd['role'],cmd['kind']
        name = ('速度 · ' if side=='speed' else '占用 · ')+ROLES[role]
        if kind=='text':
            name += ' · '+cmd['value']
        name += binding(side,role,cmd.get('reveal',1))
        def project(pt):
            x,y=pt
            if kind=='svg':
                a=cmd['angle']
                dx,dy=(x-64)*cmd['scale'],(y-64)*cmd['scale']
                x=cmd['x']+dx*math.cos(a)-dy*math.sin(a)
                y=cmd['y']+dx*math.sin(a)+dy*math.cos(a)
            return cx+x*scale,cy+y*scale
        if kind=='text':
            x,y=project((cmd['x'],cmd['y']))
            label(art,name,cmd['value'],x,y,cmd['size']*scale,cmd['fill'],
                  cmd['weight'],(cmd['max']+3)*scale)
            continue
        if kind=='circle':
            x,y=project((cmd['x'],cmd['y']))
            item=circle(art,name,x,y,cmd['r']*scale,[])
        else:
            if kind=='arc':
                r=cmd['r']
                a,b=cmd['from'],cmd['to']
                path=(f'M{r*math.cos(a)},{r*math.sin(a)} A{r},{r} 0 '
                      f'{int(b-a>math.pi)} 1 {r*math.cos(b)},{r*math.sin(b)}')
            elif kind=='svg':
                path=cmd['source']
            elif kind=='polygon':
                path=polygon(cmd['points'])
            elif kind=='lines':
                path=' '.join(polygon(points,False) for points in cmd['lines'])
            else:
                raise ValueError(kind)
            item=vector(art,name,path,transform=project)
        def global_point(pt):
            x,y=project(pt)
            return x+art.frame['x'],y+art.frame['y']
        item['opacity']=cmd.get('opacity',1)
        if c:=cmd.get('fill'):
            item['fills']=[dict(fillColorGradient=ramp(item,c,global_point),fillOpacity=1)
                           if isinstance(c,dict) else P.ink(c)]
        if c:=cmd.get('stroke'):
            paint=stroke(c,cmd['width']*scale*cmd.get('scale',1),kind in ('arc','lines'))
            if isinstance(c,dict):
                del paint['strokeColor']
                paint['strokeColorGradient']=ramp(item,c,global_point)
            item['strokes']=[paint]


def draw_card(art, item, binding):
    kind = item['kind']
    x,y,w,h = (item[k] for k in ('x','y','w','h'))
    if kind=='box':
        name=item['name']
        if item.get('mode'):
            name += binding(item['mode'],'card')
        obj=art.rect(x,y,w,h,item['fill'],item['r'],item['stroke'] if item['line'] else None,name)
        if item['line']:
            obj['strokes'][0]['strokeWidth']=item['line']
    elif kind=='text':
        label(art,item['text'],item['text'],x+w/2,y+h/2,item['size'],item['fill'],
              item['weight'],max(w*1.12+4,item['size']+4))
    elif kind=='line':
        pts=[(x,y),(x,y+h) if item['vertical'] else (x+w,y)]
        vector(art,'统计分隔线',polygon(pts,False),line=stroke(item['stroke'],item['line']))
    elif kind=='spark':
        opts=item.get('opts') or {}
        if 'refLine' in opts:
            yy=y+4+(h-8)*(1-(opts['refLine']-opts['min'])/(opts['max']-opts['min']))
            path=' '.join(polygon([(x+i,yy),(x+min(w-3,i+3),yy)],False) for i in range(3,int(w-3),6))
            ref=vector(art,'80% 告警线',path,line=stroke(opts['warning'],1))
            ref['opacity']=.52
        if not item['coords']:
            return
        pts=[(x+a,y+b) for a,b in item['coords']]
        color=item['color']
        if len(pts)>1:
            area=vector(art,'趋势 · 渐隐',polygon([(pts[0][0],y+h),*pts,(pts[-1][0],y+h)]))
            top=(art.frame['y']+y-area['selrect']['y'])/area['selrect']['height']
            grad=dict(type='linear',width=1,startX=.5,startY=top,endX=.5,endY=1,
                      stops=[dict(color=color,offset=0,opacity=.22),dict(color=color,offset=1,opacity=.01)])
            area['fills']=[dict(fillColorGradient=grad,fillOpacity=1)]
            vector(art,'趋势 · 折线',polygon(pts,False),line=stroke(color,1.8,True))
        circle(art,'趋势 · 最新采样',*pts[-1],2.4,[P.ink(color)])

def parameters(page, y):
    art=page.frame('tokens','动效与底色 · 仅带标记的图层通过 F4 预览',0,y,1224,225)
    art.frame['fills']=[P.ink('#fcfefe')]
    def text(content,x,y,w,size=14,bold=False,name=None):
        label(art,name or content,content,x,y,size,'#242119',700 if bold else 500,w,False)
    for i,weather in enumerate(('clear-day','cloudy')):
        sunny=not i
        left=i*610+32
        spec=defaults()[weather]
        text('晴天 · 伴飞暖阳' if sunny else '多云 · 微冷',left,35,450,18,True)
        caption='光芒转一圈（秒）' if sunny else '浮动目标帧率（帧 / 秒）'
        text(caption,left,83,214)
        art.rect(left+215,61,84,44,'#f4f8f7',9,'#cbd7c6','数值输入底框')
        value=spec['speed']['period']['seconds'] if sunny else spec['fps']
        key='speed.period' if sunny else 'motion.fps'
        label(art,caption+f' [bench.dial.{weather}.{key}]',f'{value:g}',left+257,83,19,'#242119',700,58)
        text('2–20' if sunny else '24–60',left+316,83,160)
        text('监控页底色 · 混合 64%',left,135,220)
        art.rect(left+215,118,84,34,spec['canvas'],8,'#cbd7c6',f'底色 [bench.dial.{weather}.paper.canvas]')
        text(spec['canvas'].upper(),left+316,135,170)
        text('进度、刻度、读数和单位的样式分别绑定两块表。' if sunny else
             '主表样式取自 C；A、B、C 各自绑定前后云层。',left,186,520)
    vector(art,'分隔',polygon([(610,28),(610,196)],False),line=stroke('#dce6da',1))


def package():
    scenes=json.loads((EVIDENCE/'native-scenes.json').read_text('utf8'))
    page=P.Page(0,PAGE)
    rows=[
        ((0,'晴天 · 伴飞暖阳'),(1,'多云 C · 双云叠搭')),
        ((2,'多云 A · 交错穿插'),(3,'多云 B · 沿外侧掠过')),
        ((7,'个性化 · 晴天 · 固定读数'),(5,'个性化 · 多云 · 排列选择')),
        ((8,'晴天 · 有采样，读数为零'),(11,'多云 · 暂无采样')),
        ((9,'晴天 · 上下文告警'),(10,'多云 C · 上下文告警')),
    ]
    used=set()
    y=0
    for row in rows:
        for col,(index,title) in enumerate(row):
            frame=scenes[index]
            weather=frame['weather']
            art=page.frame(f'pair-{index}',title,col*1304,y,frame['w'],frame['h'])
            art.frame['fills']=[P.ink(frame['bg'])]
            def binding(side, role, reveal=1):
                if index not in (0,1,2,3) or reveal<1:
                    return ''
                if role in ('behind','front'):
                    side=frame['variant']
                elif index>1 or role not in defaults()[weather][side]:
                    return ''
                key=f'[bench.dial.{weather}.{side}.{role}]'
                if key in used:
                    return ''
                used.add(key)
                return ' '+key
            for layer in frame['layers']:
                draw_card(art,layer,binding)
            for dial in frame['dials']:
                draw_dial(art,dial,binding)
        y+=math.ceil(max(scenes[i]['h'] for i,_ in row))+90
    parameters(page,y)
    save_board(page,NAME,OUT,EVIDENCE,board_defaults(),len(used)+4)


def save_board(page,name,out,evidence,expected,count):
    with ZipFile(ROOT/'bench-controls.penpot') as source:
        file=json.loads(source.read('manifest.json'))['files'][0]
        template=json.loads(source.read(f"files/{file['id']}.json"))
    fid=P.uid('file')
    meta={k:template[k] for k in ('features','version','migrations') if k in template}
    meta.update(id=fid,name=name,revn=0,vern=0,isShared=False,options={})
    pref='files/'+fid+'/pages/'+page.id
    from io import BytesIO
    data=BytesIO()
    with ZipFile(data,'w',ZIP_DEFLATED) as z:
        P.WRITE(z,'manifest.json',dict(type='penpot/export-files',version=1,
            generatedBy='bench-weather-instruments/1',files=[dict(id=fid,name=name,features=meta['features'])],relations=[]))
        P.WRITE(z,'files/'+fid+'.json',meta)
        P.WRITE(z,pref+'.json',dict(id=page.id,index=0,name=page.name,background='#e9ede8'))
        for k,obj in page.objects.items():
            assert all(c in page.objects for c in obj.get('shapes',[]))
            P.WRITE(z,pref+'/'+k+'.json',obj)
    with ZipFile(data) as z:
        assert z.testzip() is None and all(f.endswith('.json') for f in z.namelist())
    assert read_focus(data.getvalue())['instruments']==expected
    from collections import Counter
    totals=Counter(item['type'] for item in page.objects.values())
    bindings=[item['name'] for item in page.objects.values() if TAG.search(item.get('name',''))]
    assert len(bindings)==len(set(bindings))==count
    out.write_bytes(data.getvalue())
    info=dict(file=out.name,objects=len(page.objects),artboards=len(page.root['shapes']),types=totals,
              boundLayers=len(bindings),roundTrip=True,bindings=bindings)
    (evidence/'penpot-check.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),'utf8')
    print('PENPOT_OK',len(page.root['shapes']),'boards,',len(page.objects),'native objects,',len(bindings),'bindings,',totals)


if __name__=='__main__':
    package()
