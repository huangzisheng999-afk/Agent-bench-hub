"""Package native, editable Penpot objects from the measured collaboration DOM."""
from hashlib import blake2b
from io import BytesIO
import json
from pathlib import Path
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from build_sunny_penpot import P, stroke, vector
from collab_design import BASELINE, BOARD_TAG, KEYS, PAGE, read_styles

HERE = Path(__file__).resolve().parent
OUT = HERE/'bench-superagent-collaboration.penpot'
REFERENCE = HERE/'bench-controls.penpot'
NAME = 'Agent Bench · Superagent 协作'
P.NS = uuid.UUID('778a0597-09f1-45e2-94dc-d9beb8828800')


def package():
    scenes = json.loads((HERE/'evidence/collab-design-layout.json').read_text(encoding='utf-8'))
    page = P.Page(0, PAGE)
    colors = {}
    offset = 0
    media = {}
    for index, scene in enumerate(scenes):
        width, height = scene['width'], scene['height']
        title = ['多 Agent 协作 · 工单详情 ' + BOARD_TAG, '窄窗口 · 详情纵排', '服务离线 · 连接提示','部分可用 · 工作端在线'][index]
        art = page.frame(f'scene-{index}',title,offset,0,width,height)
        art.frame['fills'] = [P.ink(scene['bg'])]
        offset += width + 52
        for layer in scene['layers']:
            x, y, w, h = (layer[k] for k in 'xywh')
            part = layer['type']
            fill = layer.get('fill')
            line = layer.get('stroke')
            if part == 'rect':
                name = layer['name']
                key = layer.get('token')
                if index == 0 and key in KEYS and key not in colors:
                    colors[key] = fill
                    name += ' [bench.collab.' + key + ']'
                shape = art.rect(x,y,w,h,fill,layer.get('radius',0),line,name)
                if line and layer.get('strokeWidth'):
                    shape['strokes'][0]['strokeWidth'] = layer['strokeWidth']
            elif part == 'text' and fill:
                shape = art.label(x,y,layer['text'],layer['size'],fill,layer['weight']>=650)
                shape['width'] = max(shape['width'],w+1)
            elif part == 'path' and line:
                vector(art,layer['name'],layer['path'],line=stroke(line,layer['strokeWidth'],True),
                       transform=lambda p, x=x, y=y: (p[0]+x,p[1]+y))
            elif part == 'asset':
                logo = HERE/'evidence'/'icons'/(layer['id']+'.png')
                if not logo.is_file():
                    continue
                mid, oid = P.uid('media/'+layer['id']), P.uid('blob/'+layer['id'])
                blob = logo.read_bytes()
                with Image.open(BytesIO(blob)) as im:
                    iw, ih = im.size
                media[mid] = (oid,layer['id'],blob,iw,ih)
                shape = art.rect(x,y,w,h,None,name=layer['id']+' · 现有 Agent 图标')
                shape['fills'] = [dict(fillOpacity=1,fillImage=dict(id=mid,width=iw,height=ih,mtype='image/png',keepAspectRatio=True))]
    assert set(colors) == KEYS and all(colors.values()), colors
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
            generatedBy='bench-collaboration/1',files=[dict(id=fid,name=NAME,features=meta['features'])],relations=[]))
        P.WRITE(z,root+'.json',meta)
        P.WRITE(z,pref+'.json',dict(id=page.id,index=0,name=page.name,background='#e4eef4'))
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
    assert read_styles(OUT.read_bytes()) == {}
    print(f'PENPOT_OK {len(page.objects)} native objects · {len(colors)} bound styles · {len(media)} existing logo assets')


if __name__=='__main__':
    package()

