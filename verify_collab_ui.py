"""Local Edge CDP functional check and geometry export; no real Agent data."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import threading
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile
import time
import urllib.request

import uvicorn
import websocket

from backend_server import BenchBackendState, create_app
from run_demo import _pick_free_port

HERE = Path(__file__).resolve().parent
EDGE = Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
GET = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def wait(fn, timeout=16):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            result = fn()
            if result:
                return result
        except (OSError, ValueError):
            pass
        time.sleep(.08)
    raise AssertionError('Wait timed out: ' + repr(fn))


class CDP:
    def __init__(self, sock):
        self.sock = sock
        self.seq = 0

    def command(self, method, **params):
        self.seq += 1
        target = self.seq
        self.sock.send(json.dumps({'id':target,'method':method,'params':params}))
        while True:
            value = json.loads(self.sock.recv())
            if value.get('id') == target:
                assert 'error' not in value, value
                return value['result']

    def expr(self, expression):
        result = self.command('Runtime.evaluate', expression=expression, returnByValue=True, awaitPromise=True)
        assert 'exceptionDetails' not in result, result
        return result['result'].get('value')

    def click(self, x, y):
        for event in ('mousePressed','mouseReleased'):
            self.command('Input.dispatchMouseEvent',type=event,x=x,y=y,button='left',clickCount=1)


@contextmanager
def browser(tmp, url):
    port = _pick_free_port()
    proc = subprocess.Popen([str(EDGE),'--headless=new','--disable-gpu','--no-first-run',
        '--disable-background-networking','--disable-sync','--no-proxy-server',
        '--remote-debugging-port=' + str(port),'--user-data-dir=' + str(tmp/'edge'),url],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
    sock = None
    try:
        def endpoint():
            with GET.open(f'http://127.0.0.1:{port}/json/list',timeout=1) as r:
                return next((tab['webSocketDebuggerUrl'] for tab in json.load(r) if tab['type']=='page' and tab['url'].startswith(url)),None)
        sock = websocket.create_connection(wait(endpoint), suppress_origin=True, timeout=15,
                                            http_no_proxy=['127.0.0.1','localhost'])
        cdp = CDP(sock)
        wait(lambda:cdp.expr('Boolean(window.__benchReady)'))
        yield cdp
    finally:
        if sock:
            try:
                cdp.command('Browser.close')
            except (OSError, websocket.WebSocketException, ValueError):
                pass
            sock.close()
        # Shut down only the dedicated headless test session.
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=10)


def check_design_preview(cdp, tmp):
    original = HERE/'bench-superagent-collaboration.penpot'
    if not original.exists():
        return False
    changed = tmp/'edited.penpot'
    target = '#cbe3d4'
    with ZipFile(original) as source, ZipFile(changed,'w',ZIP_DEFLATED) as dest:
        for info in source.infolist():
            data = source.read(info)
            if info.filename.endswith('.json') and b'[bench.collab.hero]' in data:
                item = json.loads(data)
                item['fills'][0]['fillColor'] = target
                data = json.dumps(item).encode()
            dest.writestr(info.filename,data)
    cdp.expr("window.__benchPrepareCapture('collab')")
    root = cdp.command('DOM.getDocument')['root']['nodeId']
    node = cdp.command('DOM.querySelector',nodeId=root,selector='#collab-penpot-file')['nodeId']
    cdp.command('DOM.setFileInputFiles',nodeId=node,files=[str(changed)])
    wait(lambda:cdp.expr("getComputedStyle(document.querySelector('.collab-hero')).backgroundColor") == 'rgb(203, 227, 212)')
    assert cdp.expr("document.querySelector('#collab-root').style.length") == 1
    return True


def main():
    with TemporaryDirectory(prefix='bench-collab-cdp-') as temporary:
        tmp = Path(temporary)
        os.environ['AGENT_BENCH_HOME'] = str(tmp/'bench-home')
        state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
        port = _pick_free_port()
        server = uvicorn.Server(uvicorn.Config(create_app(state),host='127.0.0.1',port=port,
            log_level='error',access_log=False,ws='none'))
        worker = threading.Thread(target=lambda:asyncio.run(server.serve(),loop_factory=asyncio.SelectorEventLoop),daemon=True)
        worker.start()
        try:
            wait(lambda:server.started)
            with browser(tmp, f'http://127.0.0.1:{port}/') as cdp:
                cdp.command('Emulation.setTimezoneOverride',timezoneId='Asia/Shanghai')
                cdp.command('Emulation.setDeviceMetricsOverride',width=1480,height=950,deviceScaleFactor=1,mobile=False)
                cdp.expr("window.__benchPrepareCapture('collab')")
                assert cdp.expr("document.querySelector('#collab-connection').textContent") == '演示数据'
                assert cdp.expr("getComputedStyle(document.querySelector('#topbar-run-chip')).display") == 'none'
                assert cdp.expr("document.querySelectorAll('#collab-rows tr').length") == 6
                cdp.expr("document.querySelector('[data-filter=attention]').click()")
                assert cdp.expr("document.querySelectorAll('#collab-rows tr').length") == 1
                cdp.expr("document.querySelector('#collab-rows button').click()")
                assert cdp.expr("document.activeElement.id") == 'collab-close'
                assert '验收范围需要确认' in cdp.expr("document.querySelector('#collab-detail-body').innerText")
                cdp.command('Input.dispatchKeyEvent',type='keyDown',key='Escape',windowsVirtualKeyCode=27)
                cdp.command('Input.dispatchKeyEvent',type='keyUp',key='Escape',windowsVirtualKeyCode=27)
                assert cdp.expr("document.activeElement.dataset.ticket") == 'demo-03'
                cdp.expr("""(() => { const f = document.querySelector('#collab-search'); f.value='NO SUCH TICKET';
                        f.dispatchEvent(new InputEvent('input')); })()""")
                assert cdp.expr("document.querySelector('#collab-empty').innerText") == '没有匹配的工单'
                for target, text in [('collab-empty','暂无协作工单'),('collab-partial','已读取协作成员'),('collab-offline','未连接到本机 Superagent 服务')]:
                    cdp.expr(f"window.__benchPrepareCapture('{target}')")
                    assert text in cdp.expr("document.querySelector('#collab-root').innerText")
                    if target == 'collab-partial':
                        assert cdp.expr("document.querySelector('#collab-kpi-running').textContent") == '—'
                        assert cdp.expr("document.querySelectorAll('#collab-rows tr').length") == 0
                        assert '默认 high' in cdp.expr("document.querySelector('#collab-members').innerText")
                design = (HERE/'capture_collab_design.js').read_text(encoding='utf-8')
                scenes = []
                for width,height,target in ((1480,950,'collab-detail'),(900,700,'collab-detail'),(1480,950,'collab-offline'),(1480,950,'collab-partial')):
                    cdp.command('Emulation.setDeviceMetricsOverride',width=width,height=height,deviceScaleFactor=1,mobile=False)
                    cdp.expr(f"window.__benchPrepareCapture('{target}')")
                    time.sleep(.23)
                    assert cdp.expr("""(() => {const p=document.querySelector('#page-collab'), t=p.querySelector('.table-wrap');
                        return p.scrollWidth <= p.clientWidth && (t.clientWidth===0 || t.scrollWidth <= t.clientWidth);})()""")
                    if target == 'collab-detail':
                        assert cdp.expr("document.querySelector('#collab-workspace').dataset.detail") == 'true'
                        assert cdp.expr("""(() => {const b=document.querySelector('.collab-board').getBoundingClientRect(),
                           d=document.querySelector('.collab-detail').getBoundingClientRect();return Math.abs(b.top-d.top)<2;})()""") == (width==1480)
                    layer_data = cdp.expr(design)
                    layer_data.update(viewport=width,scene=target)
                    scenes.append(layer_data)
                evidence = HERE/'evidence'
                evidence.mkdir(exist_ok=True)
                icons = evidence/'icons'
                icons.mkdir(exist_ok=True)
                for kind in {layer['id'] for scene in scenes for layer in scene['layers'] if layer['type']=='asset'}:
                    assert kind in ('codex','claude','qoder','pi','workbuddy')
                    with GET.open(f'http://127.0.0.1:{port}/api/agent-logo/{kind}.png',timeout=2) as logo:
                        (icons/(kind+'.png')).write_bytes(logo.read())
                (evidence/'collab-design-layout.json').write_text(json.dumps(scenes,ensure_ascii=False),encoding='utf-8')
                cdp.command('Emulation.setDeviceMetricsOverride',width=760,height=600,deviceScaleFactor=1,mobile=False)
                cdp.expr("window.__benchPrepareCapture('collab')")
                assert cdp.expr("(() => {const p=document.querySelector('#page-collab'), t=p.querySelector('.table-wrap'); return p.scrollWidth <= p.clientWidth && t.scrollWidth <= t.clientWidth;})()")
                if check_design_preview(cdp, tmp):
                    print('DESIGN_IMPORT_OK: edited Penpot fill applied only to collaboration hero')
                print('EDGE_UI_OK 1480/900 · filter/keyboard/search/narrow/empty/offline · measured design exported')
        finally:
            server.should_exit = True
            worker.join(timeout=4)
            state.stop()


if __name__ == '__main__':
    main()

