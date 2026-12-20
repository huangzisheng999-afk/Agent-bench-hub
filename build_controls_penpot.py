"""Build the local control sheet using measurements from the isolated Bench window."""
import json
from pathlib import Path
import uuid
from zipfile import ZipFile, ZIP_DEFLATED

from control_design import PAGE, BASELINE
from focus_design import read_focus
from build_sunny_penpot import P, vector, stroke

HERE = Path(__file__).resolve().parent
OUT = HERE/'bench-controls.penpot'


def measure(c):
    ev=c.expr
    import time
    from verify_controls import mouse, key
    ev("""window.measure=(selector,pseudo=null)=>{
        const el=q(selector), cs=getComputedStyle(el,pseudo), r=el.getBoundingClientRect();
        const canvas=document.createElement('canvas'), ctx=canvas.getContext('2d',{willReadFrequently:true});
        function hex(color) {
            ctx.clearRect(0,0,1,1);ctx.fillStyle=color;ctx.fillRect(0,0,1,1);
            const bytes=ctx.getImageData(0,0,1,1).data;
            return bytes[3]?'#'+Array.from(bytes.slice(0,3),v=>v.toString(16).padStart(2,'0')).join(''):null;
        }
        let text=null;
        if(!pseudo && el.childNodes.length===1 && el.firstChild.nodeType===3) {
            const range=new Range(); range.selectNodeContents(el); const tr=range.getBoundingClientRect();
            text={label:el.textContent,x:tr.left-r.left,y:tr.top-r.top,w:tr.width,h:tr.height};
        }
        return {x:r.x,y:r.y,w:pseudo?parseFloat(cs.width):r.width,h:pseudo?parseFloat(cs.height):r.height,
          radius:parseFloat(cs.borderTopLeftRadius),border:parseFloat(cs.borderTopWidth),
          line:hex(cs.borderTopColor),fill:hex(cs.backgroundColor),color:hex(cs.color),
          size:parseFloat(cs.fontSize),weight:parseInt(cs.fontWeight),text};
      };true""")
    def get(sel, pseudo=None):
        return ev(f"measure({json.dumps(sel)},{json.dumps(pseudo)})")
    mouse(c,'mouseMoved',804,183)
    ev("q('#fp-check-six').click();document.activeElement.blur()")
    time.sleep(.25)
    result={'bg':get('.topbar')['fill'] or get('.main-shell')['fill'],'action':get('#fp-id-run-btn'),
            'play':get('#fp-id-run-btn','::after'),'tray':get('#fp-check-six')['color'],
            'segments':[get('#fp-check-short'),get('#fp-check-six')],
            'buttons':[get('#btn-win-'+k) for k in ('min','max','close')]}
    ev("q('#fp-check-six').parentElement.dataset.testTray='1'")
    result['tray']=get('[data-test-tray]')
    ev("delete q('[data-test-tray]').dataset.testTray")
    ev("q('#btn-topbar-refresh').focus()")
    key(c)
    assert ev("active()")== 'btn-win-min'
    result['winring']=get('#btn-win-min','::after')
    ev("document.activeElement.blur()")
    mouse(c,'mouseMoved',1370,26)
    time.sleep(.2)
    result['winhover']=get('#btn-win-min','::before')
    result['winink']=get('#btn-win-min')['color']
    a=result['action']
    x,y=a['x']+a['w']/2,a['y']+a['h']/2
    mouse(c,'mouseMoved',x,y)
    time.sleep(.25)
    result['hover']=get('#fp-id-run-btn')
    mouse(c,'mousePressed',x,y)
    time.sleep(.09)
    result['pressed']=get('#fp-id-run-btn')
    mouse(c,'mouseMoved',805,y)
    mouse(c,'mouseReleased',805,y)
    return result


def package(d):
    P.NS=uuid.UUID('bbf07f55-b14c-4927-ad32-580398f7b190')
    page=P.Page(0,PAGE)
    styles={}
    def rect(art, x, y, el, name, key=None):
        if key:
            name+=f' [bench.ui.{key}]'
            styles[key]=el['line'] if key=='winring' else el['fill']
        o=art.rect(x,y,el['w'],el['h'],el['fill'],el['radius'],el['line'] if el['border'] else None,name)
        if el['border']: o['strokes'][0]['strokeWidth']=el['border']
        if key=='winring':
            styles.update(winwidth=f"{el['border']:g}px",winradius=f"{el['radius']:g}px")
        if key=='action': styles.update(radius=f"{el['radius']:g}px")
        if el.get('text'):
            t=el['text']
            label=art.label(x+t['x'],y+t['y'],t['label'],el['size'],el['color'],el['weight']>=600)
            label['name']=name.split(' [')[0]+' · 文案'
    for i,(tag,title) in enumerate([('action','主要操作 · 默认'),('hover','主要操作 · 悬停'),
                                    ('pressed','主要操作 · 按下'),('tray','验证范围 · 当前选中')]):
        el=d[tag]
        art=page.frame(tag,title,0,i*130,el['w']+40,el['h']+40)
        art.frame['fills']=[P.ink(d['bg'])]
        rect(art,20,20,el,title,tag)
        if tag=='tray':
            for j,seg in enumerate(d['segments']):
                rect(art,20+seg['x']-el['x'],20+seg['y']-el['y'],seg,'分段 · '+seg['text']['label'],'segment' if j else None)
        else:
            play=d['play']
            tx=20+el['text']['x']-8-play['w']
            ty=20+(el['h']-play['h'])/2
            vector(art,'执行标记','M.08 .02 L1 .5 L.08 .98 Z',fill=el['color'],
                   transform=lambda p:(tx+p[0]*play['w'],ty+p[1]*play['h']))
    icons=[('最小化','M2 6 H10',1.25),('最大化','M3 2 H9 Q10 2 10 3 V9 Q10 10 9 10 H3 Q2 10 2 9 V3 Q2 2 3 2Z',1.2),
           ('关闭','M2.5 2.5 L9.5 9.5 M9.5 2.5 L2.5 9.5',1.3)]
    for i,(tag,title) in enumerate([('idle','窗口 · 默认'),('winhover','窗口 · 鼠标悬停'),('winring','窗口 · 键盘焦点')]):
        art=page.frame(tag,title,550,i*130,sum(b['w'] for b in d['buttons']),d['buttons'][0]['h'])
        art.frame['fills']=[P.ink(d['bg'])]
        x=0
        for j,(b,(name,path,weight)) in enumerate(zip(d['buttons'],icons)):
            rect(art,x,0,b,name+' · 点击区域')
            if not j and i:
                shape=d[tag]
                rect(art,x+(b['w']-shape['w'])/2,(b['h']-shape['h'])/2,shape,title,tag)
            color=d['winink'] if j==0 and tag=='winhover' else b['color']
            vector(art,name,path,line=stroke(color,weight*11/12,j==2),
                   transform=lambda p:(x+b['w']/2+(p[0]-6)*11/12,b['h']/2+(p[1]-6)*11/12))
            x+=b['w']
    with ZipFile(HERE/'bench-five-checks.penpot') as source:
        orig=json.loads(source.read('manifest.json'))['files'][0]['id']
        meta=json.loads(source.read('files/'+orig+'.json'))
    fid=P.uid('file')
    meta.update(id=fid,name=PAGE)
    root='files/'+fid
    prefix=root+'/pages/'+page.id
    with ZipFile(OUT,'w',ZIP_DEFLATED) as z:
        P.WRITE(z,'manifest.json',dict(type='penpot/export-files',version=1,generatedBy='bench-controls/1',
              files=[dict(id=fid,name=PAGE,features=meta['features'])],relations=[]))
        P.WRITE(z,root+'.json',meta)
        P.WRITE(z,prefix+'.json',dict(id=page.id,index=0,name=PAGE,background='#dae6ef'))
        for uid,shape in page.objects.items():
            assert all(child in page.objects for child in shape.get('shapes',[]))
            P.WRITE(z,prefix+'/'+uid+'.json',shape)
    BASELINE.write_text(json.dumps(styles,sort_keys=True,indent=2)+'\n','utf8')
    with ZipFile(OUT) as z:
        assert z.testzip() is None
    assert read_focus(OUT.read_bytes())=={'controls':{}}
    print('CONTROLS_PENPOT_OK',len(page.objects),'native objects',styles)


if __name__=='__main__':
    from verify_controls import app,E
    with app() as (c,tmp):
        data=measure(c)
        (E/'controls-layout.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),'utf8')
        package(data)
