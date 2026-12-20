"""Record only the HWND created by this offline Demo launch, in real time."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import psutil
import win32con
import win32gui
import win32process

ROOT = Path(__file__).resolve().parent
HOST = (ROOT / 'host/BenchWebViewHost.exe').resolve()
OUT = ROOT / 'evidence/film'


def window_from_child(proc):
    wins = []
    for child in psutil.Process(proc.pid).children():
        if Path(child.exe()).resolve() != HOST:
            continue
        def collect(h, _):
            if (win32process.GetWindowThreadProcessId(h)[1] == child.pid and
                    win32gui.IsWindowVisible(h) and win32gui.GetClientRect(h)[2] > 660):
                wins.append(h)
            return True
        win32gui.EnumWindows(collect, None)
    if len(wins) == 1:
        return wins[0]
    return None


def record(tmp, seconds=14):
    env = os.environ.copy()
    env['AGENT_BENCH_HOME'] = str(tmp / 'bench-home')
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = '--force-device-scale-factor=1 --disable-background-networking'
    launcher = [sys.executable, '-B', '-X', 'utf8', 'run_demo.py', '--demo', '--weather', 'rainy', '--season', 'winter']
    proc = subprocess.Popen(launcher, cwd=ROOT, env=env)
    try:
        for i in range(160):
            if proc.poll() is not None:
                raise RuntimeError('Offline launcher exited early')
            hwnd = window_from_child(proc)
            if hwnd:
                break
            time.sleep(.1)
        if not hwnd:
            raise RuntimeError('Cannot identify the owned WebView2 window')
        time.sleep(3.8)
        assert window_from_child(proc) == hwnd
        size = win32gui.GetClientRect(hwnd)[2:]
        dest = tmp/'winter-window.mp4'
        # HWND-only capture. Never fall back to a desktop or monitor source.
        graph = (f'gfxcapture=hwnd={hwnd}:capture_cursor=0:capture_border=0:max_framerate=60,'
                 'hwdownload,format=bgra,crop=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p')
        start = time.monotonic()
        subprocess.run([shutil.which('ffmpeg'),'-hide_banner','-loglevel','error','-filter_complex',graph,
                        '-an','-t',str(seconds),'-r','60','-fps_mode','cfr','-c:v','libx264','-threads','5',
                        '-crf','14','-preset','veryfast','-movflags','+faststart',str(dest)],
                       check=True, timeout=seconds+24)
        elapsed = time.monotonic()-start
        assert window_from_child(proc)==hwnd
        report = json.loads(subprocess.check_output([shutil.which('ffprobe'),'-v','error',
            '-show_entries','stream=codec_name,width,height,nb_frames,duration,avg_frame_rate',
            '-of','json',str(dest)]))
        report.update(source='Windows Graphics Capture of the isolated WebView2 child HWND', synthetic=True,
                      weather='rainy',season='winter',intensity='moderate',clientSize=size,elapsed=elapsed)
        stream=report['streams'][0]
        assert int(stream['nb_frames'])==seconds*60 and int(stream['width'])>=size[0]-4
        OUT.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(dest,OUT/dest.name)
        (OUT/'winter-window.json').write_text(json.dumps(report,indent=2),'utf8')
        print(report)
    finally:
        if proc.poll() is None:
            owned=window_from_child(proc)
            if owned:
                win32gui.PostMessage(owned,win32con.WM_CLOSE,0,0)
            proc.wait(timeout=15)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='bench-window-',ignore_cleanup_errors=True) as temp:
        record(Path(temp))
