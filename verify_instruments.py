"""Measure, exercise and record the *mounted* WebView2 demo against local fixtures.
This extra harness is never mounted in run_demo.py. No changes to a running Bench.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import threading
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import Request
from fastapi.responses import Response
import uvicorn

from run_demo import _pick_free_port, _wait_server, HOST_EXE
from backend_server import BenchBackendState, create_app
from focus_design import read_focus
from instrument_design import board_defaults

HERE = Path(__file__).resolve().parent
OUT = HERE / 'evidence/gauges'
ART = HERE / 'bench-sunny-cloudy.penpot'
BOARDS = ['weather-clear-day', 'cloud-c', 'cloud-a', 'cloud-b', 'cloud-c',
          'personalize-sample', 'weather-clear-day', 'personalize-sample',
          'zero', 'warning', 'weather-cloudy', 'missing']


RAIN_BOARDS = ['spring-light','spring-moderate','spring-heavy','warning','zero','missing',
               'winter-heavy','personalize-heavy','personalize-tokens']


def variation(target):
    """Only touch a temporary copy, then check the actual F4 endpoint in WebView2."""
    with ZipFile(ART) as source, ZipFile(target, 'w', ZIP_DEFLATED) as dest:
        for entry in source.infolist():
            raw = source.read(entry)
            obj = json.loads(raw)
            name = obj.get('name', '')
            if name.endswith('[bench.dial.clear-day.speed.progress]'):
                obj['strokes'][0]['strokeWidth'] = 18
                obj['strokes'][0]['strokeColorGradient']['stops'][1]['color'] = '#ce5a24'
            elif name.endswith('[bench.dial.clear-day.speed.beam-inner]'):
                obj['opacity'] *= .5
            elif name.endswith('[bench.dial.clear-day.speed.period]'):
                obj['content']['children'][0]['children'][0]['children'][0]['text'] = '12'
            elif name.endswith('[bench.dial.cloudy.c.front]'):
                obj['opacity'] = .65
            elif name.endswith('[bench.dial.cloudy.context.card]'):
                obj['fills'][0]['fillColor'] = '#eff7ff'
            elif name.endswith('[bench.dial.cloudy.motion.fps]'):
                obj['content']['children'][0]['children'][0]['children'][0]['text'] = '30'
            elif name.endswith('[bench.dial.cloudy.speed.unit]'):
                obj['content']['children'][0]['children'][0]['children'][0]['fills'][0]['fillColor'] = '#235277'
            else:
                dest.writestr(entry.filename, raw)
                continue
            dest.writestr(entry.filename, json.dumps(obj, ensure_ascii=False).encode())
    assert read_focus(ART.read_bytes())['instruments'] == board_defaults()
    new = read_focus(target.read_bytes())['instruments']
    assert new['clear-day']['speed']['progress']['width'] == 18
    assert new['cloudy']['clouds']['c']['front']['alpha'] == .65


def rain_variation(target):
    with ZipFile(HERE/'bench-rainy-anime-droplets.penpot') as src, ZipFile(target,'w',ZIP_DEFLATED) as dst:
        for name in src.namelist():
            raw=src.read(name)
            if b'[bench.dial.rainy.' in raw:
                item=json.loads(raw)
                label=item['name']
                for k,color in {'streak':'#387e9f','splash':'#489bbc','film':'#90d5ed','bead':'#558899'}.items():
                    if label.endswith('.speed.'+k+']'):
                        if k=='bead':
                            item['fills'][0]['fillColor']=color
                        else:
                            item['strokes'][0]['strokeColor']=color
                if label.endswith('.heavy.streaks]') or label.endswith('.motion.fps]'):
                    item['content']['children'][0]['children'][0]['children'][0]['text']='30'
                for field,value in dict(gust=9,swell=15,delay=160,hold=420).items():
                    if label.endswith('.flow.'+field+']'):
                        item['content']['children'][0]['children'][0]['children'][0]['text']=str(value)
                raw=json.dumps(item).encode()
            dst.writestr(name,raw)


def exercise(tmp, mode, width, height):
    result = []
    snow = mode == 'snow'
    rain = mode in ('rain','compact','dpi125','dpi150')
    boards = RAIN_BOARDS if mode in ('rain','snow') else ['heavy-warning'] if rain else BOARDS
    out = OUT.parent / mode if rain or snow or mode in ('film','raincheck') else OUT
    out.mkdir(exist_ok=True,parents=True)
    key = '/_test_' + secrets.token_hex(16)
    clip_dir = tmp / 'frames'
    fixture = tmp / 'variation.penpot'
    if mode in ('clip','film'):
        clip_dir.mkdir()
    if mode == 'raincheck':
        rain_variation(fixture)
    if mode == 'review':
        variation(fixture)
    init_weather = 'snowy' if snow else 'rainy' if rain or mode in ('film','raincheck') else 'clear-day'
    state = BenchBackendState(initial_weather=init_weather, initial_season='spring',
                              use_live_host=False, auto_weather=False,
                              allow_geo_sync=False, is_capture=True)
    assert not state.use_live_host and not state.auto_weather and state.is_capture
    app = create_app(state)
    source = (HERE / 'measure_instruments.js').read_text('utf8')
    js = f'<script>window.probeSetup={json.dumps(dict(mode=mode,key=key))};\n{source}</script>'

    @app.middleware('http')
    async def fixture_harness(request, call_next):
        res = await call_next(request)
        if request.url.path != '/':
            return res
        body = b''.join([part async for part in res.body_iterator]).decode()
        tag = '<script src="/static/app.js"></script>'
        assert tag in body
        return Response(body.replace(tag, js+tag+'<script>window.startProbe()</script>'), media_type='text/html')

    @app.post(key)
    async def report(request: Request):
        assert request.client.host == '127.0.0.1'
        result.append(await request.json())
        return {'ok': True}

    @app.get(key+'/variation')
    async def variation_file():
        return Response(fixture.read_bytes(), media_type='application/octet-stream')

    @app.post(key+'/sequence')
    async def sequence(request: Request):
        assert mode=='rain' and request.client.host=='127.0.0.1'
        data=await request.body()
        assert len(data)<2_500_000 and data.startswith(b'\x89PNG')
        (out/'runoff.png').write_bytes(data)
        return {'ok': True}

    @app.post(key+'/frame/{index}')
    async def frame(index: int, request: Request):
        assert request.client.host == '127.0.0.1' and mode in ('clip','film') and 0 <= index < 1440
        data = await request.body()
        assert len(data) < 2_500_000 and data.startswith(b'\x89PNG')
        (clip_dir / f'{index:04d}.png').write_bytes(data)
        return {'ok': True}

    port = _pick_free_port()
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', access_log=False))
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop),daemon=True)
    thread.start()
    try:
        assert _wait_server(port)
        cmd = [str(HOST_EXE), '--url', f'http://127.0.0.1:{port}/', '--userdata', str(tmp/'profile'),
               '--title', 'Agent Bench · 离线仪表验收', '--icon', str(HERE/'app/agent-bench.ico'),
               '--width', str(width), '--height', str(height), '--bg', '#f4f8f7']
        if mode == 'boards' or rain or snow:
            cmd.extend(['--capture-dir', str(tmp/'captures'), '--capture-pages', ','.join(boards)])
        env=os.environ.copy()
        dpi={'dpi125':1.25,'dpi150':1.5}.get(mode,1)
        env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS']=f'--force-device-scale-factor={dpi} --disable-background-networking'
        subprocess.run(cmd, timeout=300 if mode=='film' else 150, check=True, env=env)
    finally:
        server.should_exit = True
        state.stop()
        thread.join(timeout=4)
    for record in result:
        if record.get('error'):
            raise AssertionError(record['error'])
    label = f'{mode}-{width}x{height}'
    assert result, 'No WebView2 results'
    if rain or snow:
        assert [r['target'] for r in result] == boards, [r.get('target') for r in result]
        expected_weather = 'snowy' if snow else 'rainy'
        for scene in result:
            assert scene['weather']==expected_weather and scene['viewport'][2]==dpi, scene['viewport']
            if 'sequence' in scene:
                details=scene.pop('sequence')
                assert len(details)==7
                (out/'timeline.json').write_text(json.dumps(details,ensure_ascii=False),'utf8')
            name='webview2-'+scene['target']+'.png'
            shutil.copyfile(tmp/'captures'/name,out/name)
            print(scene['target'],scene['viewport'],scene['dials'][0]['width'])
        (out/'scenes.json').write_text(json.dumps(result,ensure_ascii=False),'utf8')
        return
    if mode == 'boards':
        assert [r['target'] for r in result] == BOARDS, [r.get('target') for r in result]
        for rec in result:
            print(rec['target'], rec['weather'], rec['w'], rec['h'], len(rec['dials']))
        assert result[0]['dials'][0]['width'] == 272
        (OUT/'native-scenes.json').write_text(json.dumps(result, ensure_ascii=False, indent=1), 'utf8')
    elif mode in ('clip','film'):
        assert result[-1]['frames'] == len(list(clip_dir.glob('*.png'))) == (1440 if mode=='film' else 600)
        ffmpeg = shutil.which('ffmpeg')
        clip = tmp/('rain-shared-gusts.mp4' if mode=='film' else 'instrument-motion.mp4')
        subprocess.run([ffmpeg,'-hide_banner','-loglevel','error','-framerate',str(result[-1]['fps']),
                        '-i',str(clip_dir/'%04d.png'),'-an','-pix_fmt','yuv420p','-c:v','libx264',
                        '-threads','5','-crf','14','-preset','medium','-movflags','+faststart',str(clip)],check=True)
        info = json.loads(subprocess.check_output([shutil.which('ffprobe'),'-v','error',
                          '-show_entries','stream=codec_name,width,height,nb_frames,duration,avg_frame_rate',
                          '-of','json',str(clip)]))
        assert info['streams'][0]['nb_frames']==str(result[-1]['frames'])
        assert float(info['streams'][0]['duration'])==result[-1]['seconds']
        shutil.copyfile(clip, out/clip.name)
        result.append(info)
        print(info)
    else:
        assert result[-1]['passed'], result[-1]
        print(label, len(result[-1]['checks']), 'checks', result[-1]['samples'])
    if mode != 'boards':
        (out/(label+'.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf8')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('mode', choices=['boards','review','layout','clip','rain','snow','compact','dpi125','dpi150','film','raincheck'])
    p.add_argument('--width', type=int, default=1480)
    p.add_argument('--height', type=int, default=950)
    args = p.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix='bench-pair-',ignore_cleanup_errors=True) as folder:
        os.environ['AGENT_BENCH_HOME'] = str(Path(folder) / 'synthetic-only')
        exercise(Path(folder), args.mode, args.width, args.height)
