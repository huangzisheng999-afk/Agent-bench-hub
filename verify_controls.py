"""Synthetic, local-only UI regression for the WebView frontend. No live model requests."""
import asyncio
from base64 import b64decode
from contextlib import contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from zipfile import ZipFile, ZIP_DEFLATED

import uvicorn
from PIL import Image, ImageChops, ImageColor
from verify_collab_ui import browser, wait
from backend_server import BenchBackendState, create_app
from run_demo import _pick_free_port
from palette import palette, HUES, SKY

HERE = Path(__file__).resolve().parent
E = HERE / 'evidence' / 'controls'


@contextmanager
def app():
    E.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='bench-control-', ignore_cleanup_errors=True) as folder:
        tmp = Path(folder)
        os.environ['AGENT_BENCH_HOME'] = str(tmp / 'bench-home')
        state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False,
                                  is_capture=True, initial_season='winter', initial_weather='snowy')
        port = _pick_free_port()
        server = uvicorn.Server(uvicorn.Config(create_app(state),host='127.0.0.1',port=port,
                                               log_level='error',access_log=False))
        thread = threading.Thread(target=lambda: asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop),daemon=True)
        thread.start()
        try:
            wait(lambda: server.started)
            with browser(tmp, f'http://127.0.0.1:{port}/') as c:
                c.command('Emulation.setDeviceMetricsOverride',width=1480,height=946,deviceScaleFactor=1,mobile=False)
                c.expr("window.__benchPrepareCapture('fingerprint')")
                c.expr("document.fonts.ready.then(()=>true)")
                c.expr("""window.q = s => document.querySelector(s);
                window.active = () => document.activeElement.id;
                window.errors = []; window.actions = [];
                window.addEventListener('error', e => errors.push(e.message));
                window.addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
                window.waves = () => document.getAnimations().filter(a => a.id === 'bench-press');
                window.chrome.webview = {postMessage: m => { if (m.type==='window-action') actions.push(m.action) }};
                q('#fp-check-six').click();
                true""")
                time.sleep(.26)
                yield c, tmp
        finally:
            server.should_exit = True
            thread.join(6)
            state.stop()


def key(c, k='Tab', code=9):
    for typ in ('keyDown','keyUp'):
        c.command('Input.dispatchKeyEvent',type=typ,key=k,code=k,windowsVirtualKeyCode=code,
                  text='\r' if k=='Enter' and typ=='keyDown' else '')


def mouse(c,kind,x,y):
    c.command('Input.dispatchMouseEvent',type=kind,x=x,y=y,button='left' if kind!='mouseMoved' else 'none',
              buttons=int(kind=='mousePressed'),clickCount=1)


def shot(c,box=None):
    data = c.command('Page.captureScreenshot', format='png')['data']
    image = Image.open(BytesIO(b64decode(data))).convert('RGB')
    return image.crop(box) if box else image


def contrast():
    def lum(rgb):
        return sum(m * (v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4)
                   for m,v in zip((.2126,.7152,.0722), (x/255 for x in rgb)))
    def ratio(a,b=(255,255,255)):
        return (max(lum(a),lum(b))+.05)/(min(lum(a),lum(b))+.05)
    def mix(a,b,t):
        return tuple(round(u*t+v*(1-t)) for u,v in zip(a,b))
    results = {}
    for season in HUES:
        for weather in SKY:
            p = palette(season,weather)
            def col(k): return ImageColor.getrgb(p[k])
            normal = mix(col('accentText'),col('accent'),.54)
            hover = mix(normal,col('accent'),.74)
            scores = [ratio(normal),ratio(hover),ratio(col('primaryStrong')),
                      ratio(mix(hover,col('white'),.86)),ratio(col('accentText'),col('surface'))]
            assert min(scores)>=4.5, (season,weather,scores)
            results[season+'-'+weather] = [round(r,2) for r in scores]
    print('THEMES_OK',len(results),'minimum',min(min(r) for r in results.values()))
    return results


def titlebar(c):
    coords=(1340,0,1480,52)
    header=(1126,0,1480,52)
    idle=shot(c)
    idle.save(E/'fingerprint.png')
    base=idle.crop(coords)
    idle.crop(header).save(E/'idle.png')
    c.expr("q('#btn-topbar-refresh').focus()")
    for idx,action in enumerate(('min','max','close')):
        key(c)
        assert c.expr("active()")=='btn-win-'+action
        assert c.expr("document.activeElement.matches(':focus-visible')")
        assert c.expr("getComputedStyle(document.activeElement,'::after').pointerEvents")== 'none'
        frame=shot(c)
        diff=ImageChops.difference(base,frame.crop(coords)).getbbox()
        assert diff==(16+idx*44,12,44+idx*44,40), (action,diff)
        frame.crop(header).save(E/('focus-'+action+'.png'))
    for i in range(3):
        x=1370+i*44
        mouse(c,'mouseMoved',x,26)
        time.sleep(.2)
        shot(c,header).save(E/f'hover-{i}.png')
        c.click(x,26)
    assert c.expr('actions')==['minimize','toggle-maximize','close']
    c.click(1370,26)
    mouse(c,'mouseMoved',1110,184)
    time.sleep(.25)
    assert ImageChops.difference(shot(c,coords),base).getbbox() is None
    key(c,'Escape',27)
    assert ImageChops.difference(shot(c,coords),base).getbbox()==(16,12,44,40)
    for w,h,scale in [(760,600,1),(1024,728,1.25),(1366,768,1.5),(1480,946,1)]:
        c.command('Emulation.setDeviceMetricsOverride',width=w,height=h,deviceScaleFactor=scale,mobile=False)
        assert c.expr("""[...document.querySelectorAll('.win-ctrl-btn')].every((b,i)=>{
            const r=b.getBoundingClientRect();return r.width===44 && r.height===52 && r.right===innerWidth-88+44*i
              && document.elementFromPoint(r.left+22,26).closest('button')===b;})"""), (w,scale)
    c.expr("document.activeElement.blur()")
    print('TITLEBAR_OK: 3 rings inside 44x52, mouse, Escape, three window-action messages, 4 layouts')


def press(c):
    ev=c.expr
    rect=ev("q('#fp-id-run-btn').getBoundingClientRect().toJSON()")
    x,y=rect['x']+125,rect['y']+18
    box=tuple(round(v) for v in (rect['left']-14,rect['top']-13,rect['right']+14,rect['bottom']+13))
    frames=[]
    def record(duration):
        frame=shot(c,box)
        frames.append((frame,duration))
        return frame
    def freeze():
        return ev("""(()=>{const a=waves()[0]; if(!a)return false; a.pause();a.currentTime=0;
                      return [a.effect.getTiming().duration,a.effect.pseudoElement]})()""")
    record(550)
    mouse(c,'mouseMoved',x,y)
    time.sleep(.22)
    record(400).save(E/'action-hover.png')
    mouse(c,'mousePressed',x,y)
    assert freeze()==[320,'::before']
    assert ev("q('#fp-id-run-btn').getBoundingClientRect().toJSON()")==rect
    assert ev("q('#fp-id-run-btn').matches(':active')")
    time.sleep(.085)
    for t in range(0,320,20):
        if t==120:
            mouse(c,'mouseMoved',x+510,y)
            mouse(c,'mouseReleased',x+510,y)
        ev(f"waves()[0].currentTime={t}")
        im=record(20)
        if t==60: im.save(E/'action-down.png')
    ev("waves()[0].finish()")
    time.sleep(.21)
    record(750)
    assert ev("waves().length===0")
    assert ev("!q('#fp-id-run-btn').disabled")
    frames[0][0].save(E/'button-press.gif',save_all=True,append_images=[x[0] for x in frames[1:]],
                       duration=[x[1] for x in frames],loop=0,disposal=2)
    assert ImageChops.difference(frames[0][0], frames[-1][0]).getbbox() is None
    target=ev("(()=>{const r=q('#fp-check-six').getBoundingClientRect();return [r.left+32,r.top+12]})()")
    for _ in range(6):
        c.click(*target)
        assert ev("waves().length<=1")
    assert freeze()==[320,'::before']
    ev("window.dispatchEvent(new PointerEvent('pointercancel'));true")
    assert ev("waves().length===0")
    c.click(*target)
    assert freeze()==[320,'::before']
    c.command('Emulation.setEmulatedMedia',features=[{'name':'prefers-reduced-motion','value':'reduce'}])
    wait(lambda:ev("waves().length===0"))
    c.click(*target)
    assert ev("!waves().length && getComputedStyle(q('#fp-check-six')).transitionDuration==='0s'")
    c.command('Emulation.setEmulatedMedia',features=[{'name':'prefers-reduced-motion','value':'no-preference'}])
    time.sleep(.15)
    ev("q('#fp-id-run-btn').disabled=true; q('#fp-id-run-btn').setAttribute('aria-busy','true');true")
    c.click(x,y)
    assert ev("waves().length===0")
    assert ev("getComputedStyle(q('#fp-id-run-btn'),'::after').animationDuration==='0.8s'")
    ev("q('#fp-id-run-btn').disabled=false; q('#fp-id-run-btn').setAttribute('aria-busy','false');true")
    c.click(*target)
    key(c,'Escape',27)
    assert ev("!waves().length && document.activeElement.matches(':focus-visible')")
    for mode in ('short','six'):
        ev(f"q('#fp-check-{mode}').focus()")
        key(c,'Enter',13)
        assert ev(f"q('#fp-check-{mode}').ariaSelected==='true'")
    print('BUTTONS_OK: press playback, steady hit areas, rapid repeat, cancel, busy, keyboard, reduced motion')


def check_preview(c,tmp):
    from focus_design import read_focus
    from control_design import PAINTS
    original=HERE/'bench-controls.penpot'
    edited=tmp/'sample.penpot'
    assert read_focus(original.read_bytes())=={'controls':{}}
    with ZipFile(original) as src, ZipFile(edited,'w',ZIP_DEFLATED) as dst:
        for path in src.namelist():
            data=src.read(path)
            if path.endswith('.json') and b'[bench.ui.' in data:
                item=json.loads(data)
                ring='[bench.ui.winring]' in item['name']
                channel='stroke' if ring else 'fill'
                item[channel+'s'][0][channel+'Color']='#356874'
                if ring or '[bench.ui.action]' in item['name']:
                    for i in range(1,5): item[f'r{i}']=6
                if ring: item['strokes'][0]['strokeWidth']=3
                data=json.dumps(item).encode()
            dst.writestr(path,data)
    result=read_focus(edited.read_bytes())['controls']
    assert result=={**dict.fromkeys(PAINTS,'#356874'),'winwidth':'3px','radius':'6px','winradius':'6px'}
    ev=c.expr
    ev("""window.picked=false; q('#focus-file').addEventListener('click',e=>{
            e.preventDefault(); window.picked=true;},{once:true});document.activeElement.blur()""")
    key(c,'F4',115)
    assert ev('window.picked')
    root=c.command('DOM.getDocument')['root']['nodeId']
    node=c.command('DOM.querySelector',nodeId=root,selector='#focus-file')['nodeId']
    target='rgb(53, 104, 116)'
    c.command('DOM.setFileInputFiles',nodeId=node,files=[str(edited)])
    wait(lambda:ev("getComputedStyle(q('#fp-id-run-btn')).backgroundColor")==target)
    assert ev("getComputedStyle(q('#fp-id-run-btn')).borderTopLeftRadius")=='6px'
    assert ev("getComputedStyle(q('#fp-check-six')).backgroundColor")==target
    ev("q('#btn-topbar-refresh').focus()")
    key(c)
    assert ev("""(()=>{const s=getComputedStyle(q('#btn-win-min'),'::after');
        return [s.borderTopColor,s.borderTopWidth,s.borderTopLeftRadius]})()""")==[target,'3px','6px']
    c.command('DOM.setFileInputFiles',nodeId=node,files=[str(original)])
    wait(lambda:not ev("document.documentElement.style.getPropertyValue('--ui-winring')"))
    assert ev("getComputedStyle(q('#btn-win-min'),'::after').borderTopWidth")=='2px'
    print('PREVIEW_OK: 10 properties, F4, reset on original import')


def main():
    with app() as (c,tmp):
        scores=contrast()
        titlebar(c)
        press(c)
        check_preview(c,tmp)
        assert not c.expr('errors'),c.expr('errors')
        (E/'contrast.json').write_text(json.dumps(scores,indent=2)+'\n','utf8')
    print('CONTROLS_OK')


if __name__=='__main__':
    main()
