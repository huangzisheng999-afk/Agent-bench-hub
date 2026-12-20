"""Package native, editable Penpot objects from the measured focus dashboard."""
from hashlib import blake2b
from io import BytesIO
import json
from pathlib import Path
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from build_sunny_penpot import P, stroke, vector
from focus_design import BASELINE, KEYS, LINES, PAGE, read_focus

HERE = Path(__file__).resolve().parent
OUT = HERE/'bench-five-checks.penpot'
REFERENCE = HERE/'bench-controls.penpot'
NAME = 'Agent Bench · 五项核验与证据'
P.NS = uuid.UUID('9c49b662-8028-4918-99f7-20261216ea46')


def package():
    scenes = json.loads((HERE/'evidence/focus-layout.json').read_text(encoding='utf-8'))
    page = P.Page(0, PAGE)
    colors = {}
    offset = 0
    media = {}
    for index, scene in enumerate(scenes):
        width, height = scene['width'], scene['height']
        title = scene['title']
        if index % 2 == 0:
            offset = 0
        art = page.frame(f'scene-{index}',title,offset,1440*(index//2),width,height)
        art.frame['fills'] = [P.ink(scene['bg'])]
        offset += width + 52
        for layer in scene['layers']:
            x, y, w, h = (layer.get(k,0) for k in 'xywh')
            part = layer['type']
            fill = layer.get('fill')
            line = layer.get('stroke')
            if part == 'rect':
                name = layer['name']
                key = layer.get('token')
                if key in KEYS and key not in colors:
                    colors[key] = fill
                    if key == 'banner':
                        colors['radius'] = f"{layer['radius']:g}px"
                    name += ' [bench.focus.' + key + ']'
                shape = art.rect(x,y,w,h,fill,layer.get('radius',0),line,name)
                if line and layer.get('strokeWidth'):
                    shape['strokes'][0]['strokeWidth'] = layer['strokeWidth']
            elif part == 'text' and fill:
                weight = layer.get('weight') or 700
                shape = art.label(x,y,layer['text'],layer['size'],fill,weight>=650)
                for item in (shape['content']['children'][0]['children'][0],shape['content']['children'][0]['children'][0]['children'][0]):
                    item['fontWeight'] = item['fontVariantId'] = str(weight)
            elif part == 'path':
                part=layer.get('part')
                name=layer['name']
                key={'进度':'arc','六角晶':'ice','水面':'rain','前云':'cloud','暖阳':'sun','日芯':'sunlight','伴飞光束':'beam'}.get(part)
                # Use the actual unified-dial roles. Select a solid progress arc;
                # the sunny gradient is a separate, independently editable paint.
                key={'progress':'arc','crystal':'ice','streak':'rain','front':'cloud',
                     'sun-rays':'sun','sun-core':'sunlight','beam-inner':'beam'}.get(part,key)
                if key=='arc' and (not line or title!='多云'): key=None
                if key in ('sunlight','cloud') and not layer.get('stops'): key=None
                pigment=fill if key in ('cloud','sun') else line
                if key in ('sunlight','cloud'): pigment=layer['stops'][0]['color']
                if key=='beam': pigment=layer['alpha']
                if key in LINES and pigment and key not in colors:
                    name+=' [bench.focus.'+key+']'
                    colors[key]=pigment
                    if key=='arc': colors['width']=round(layer['strokeWidth'],4)
                mx,my,tx,ty=layer.get('matrix') or [1,1,0,0]
                skewx,skewy=layer.get('skew') or [0,0]
                pen=stroke(line,layer['strokeWidth'],True) if line else None
                if pen: pen['strokeOpacity']=layer.get('alpha',1)
                shape=vector(art,name,layer['path'],fill=fill,line=pen,alpha=layer.get('alpha',1),
                             transform=lambda p: (p[0]*mx+p[1]*skewx+x+tx,p[1]*my+p[0]*skewy+y+ty))
                if layer.get('stops'):
                    gradient=dict(type='linear',width=1,startX=.5,startY=0,endX=.5,endY=1,stops=layer['stops'])
                    if layer.get('paint')=='stroke':
                        shape['strokes']=[dict(stroke(layer['stops'][0]['color'],layer['strokeWidth'],True),strokeColorGradient=gradient)]
                    else:
                        shape['fills']=[dict(fillColorGradient=gradient,fillOpacity=layer.get('alpha',1))]
            elif part == 'asset':
                logo = HERE/'evidence'/'icons'/(layer['id']+'.png')
                assert logo.is_file(),logo
                mid, oid = P.uid('media/'+layer['id']), P.uid('blob/'+layer['id'])
                blob = logo.read_bytes()
                with Image.open(BytesIO(blob)) as im:
                    iw, ih = im.size
                media[mid] = (oid,layer['id'],blob,iw,ih)
                shape = art.rect(x,y,w,h,None,name=layer['id']+' · 现有 Agent 图标')
                shape['fills'] = [dict(fillOpacity=1,fillImage=dict(id=mid,width=iw,height=ih,mtype='image/png',keepAspectRatio=True))]
    assert set(colors) == KEYS | LINES | {'radius','width'} and all(colors.values()), colors
    with ZipFile(REFERENCE) as archive:
        old = json.loads(archive.read('manifest.json'))['files'][0]
        template = json.loads(archive.read(f"files/{old['id']}.json"))
    fid = P.uid('file')
    meta = {k:template[k] for k in ('features','version','migrations') if k in template}
    meta.update(id=fid,name=NAME,revn=0,vern=0,isShared=False,options={})
    root = 'files/' + fid
    pref = root + '/pages/' + page.id
    with ZipFile(OUT,'w',ZIP_DEFLATED) as z:
        P.WRITE(z,'manifest.json',dict(type='penpot/export-files',version=1,
            generatedBy='bench-moss-stone/1',files=[dict(id=fid,name=NAME,features=meta['features'])],relations=[]))
        P.WRITE(z,root+'.json',meta)
        P.WRITE(z,pref+'.json',dict(id=page.id,index=0,name=page.name,background=scenes[0]['bg']))
        for k,o in page.objects.items():
            assert all(v in page.objects for v in o.get('shapes',[]))
            P.WRITE(z,pref+'/'+k+'.json',o)
        for mid,(oid,kind,blob,iw,ih) in media.items():
            P.WRITE(z,root+'/media/'+mid+'.json',dict(id=mid,mediaId=oid,name=kind,isLocal=True,mtype='image/png',width=iw,height=ih))
            P.WRITE(z,'objects/'+oid+'.json',dict(id=oid,hash='blake2b:'+blake2b(blob,digest_size=32).hexdigest(),
                size=len(blob),bucket='file-media-object',contentType='image/png'))
            z.writestr('objects/'+oid+'.png',blob)
    BASELINE.write_text(json.dumps(colors,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    with ZipFile(OUT) as z:
        assert z.testzip() is None
    assert read_focus(OUT.read_bytes()) == {}
    assert sum(o['type']=='path' for o in page.objects.values())>100
    required=['五项核验','混合路由','精确版本','模型家族','推理能力','工具调用','76.4','37.2%','88.0%','最近缓存','监控','工具调用分布','模型指纹','L1 模型身份归因与主动微探针','+ 新增分组','+ 新增模型','L0 会话健康与标识观测','opencode go','D1 api','自定义配置','接口地址 / 端口','API Key','保存并启用','能力筛查 · 四类短题','输出上限','有异常','未见异常','工作总览','文件检索中心','存储与资产结构分析']
    missing=set(required)-{o.get('name') for o in page.objects.values()}
    assert not missing, missing
    print(f'PENPOT_OK {len(page.objects)} native objects · {len(colors)} bound styles · {len(media)} existing logo assets')


if __name__=='__main__':
    package()

