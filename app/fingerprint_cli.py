"""Short-lived, owned process trees for local probes (not a general command runner)."""
from __future__ import annotations

import os
import sys
import json
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from fingerprint_budget import Stopped


def _environment(work, extra):
    keep = ('PATH','PATHEXT','SystemRoot','WINDIR','COMSPEC','SYSTEMDRIVE',
            'ProgramFiles','ProgramFiles(x86)','ProgramData','PROCESSOR_ARCHITECTURE',
            'LANG','LC_ALL','NUMBER_OF_PROCESSORS')
    env={k:os.environ[k] for k in keep if k in os.environ}
    # Do not expose the calling project's cwd, credentials, hooks, git settings
    # or dotfiles. CLIs requiring a logged-in profile may be unavailable.
    for name in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','XDG_CONFIG_HOME',
                 'XDG_CACHE_HOME','TMPDIR','TEMP','TMP'):
        env[name]=str(work)
    env.update(NO_COLOR='1',CI='1',PYTHONNOUSERSITE='1',PYTHONUTF8='1',PYTHONIOENCODING='utf8')
    env.update({k:v for k,v in extra.items() if k in ('NO_COLOR','CI','TERM')})
    return env


# A trusted, isolated Python gate blocks on stdin until it is *already* in the
# kill-on-close Job. The target CLI cannot create an orphan before assignment.
_GATE = """
import json,subprocess,sys
argv,stdin,receipt=json.load(sys.stdin)
try:
    child=subprocess.Popen(argv,shell=False,stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                           creationflags=subprocess.CREATE_NO_WINDOW)
except (OSError,ValueError):
    with open(receipt,'xb') as f: f.write(b'0')
    raise
with open(receipt,'xb') as f: f.write(b'1')
child.communicate(input=stdin.encode('utf8') if stdin is not None else None)
raise SystemExit(child.returncode)
"""


def run(cmd, prompt, timeout, cancel, extra, *, on_launch=None):
    if cancel is not None and cancel.is_set():
        raise Stopped('cancelled')
    deadline=time.monotonic()+timeout
    with tempfile.TemporaryDirectory(prefix='bench-probe-') as name:
        work=Path(name)/'work'
        work.mkdir()
        receipt=Path(name)/'started'
        opts=dict(cwd=work,env=_environment(work,extra),shell=False,stdin=subprocess.PIPE,
                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf8',errors='replace')
        job=None
        launch=cmd
        data=prompt
        if os.name=='nt':
            import win32job
            import win32api
            if getattr(sys,'frozen',False):
                raise RuntimeError('当前宿主无独立 Python 进程门，不启动 CLI')
            launch=[sys.executable,'-I','-S','-B','-X','utf8','-c',_GATE]
            data=json.dumps([list(map(str,cmd)),prompt,str(receipt)],ensure_ascii=True)
            job=win32job.CreateJobObject(None,'')
            info=win32job.QueryInformationJobObject(job,win32job.JobObjectExtendedLimitInformation)
            info['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job,win32job.JobObjectExtendedLimitInformation,info)
            opts.update(creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            opts.update(start_new_session=True)
        proc=None
        try:
            if cancel is not None and cancel.is_set():
                raise Stopped('cancelled')
            proc=subprocess.Popen(launch,**opts)
            if job is None and on_launch is not None:
                on_launch(True)
            if job is not None:
                try:
                    win32job.AssignProcessToJobObject(job, int(proc._handle))
                except Exception:
                    if proc.poll() is None:
                        proc.kill()
                    raise RuntimeError('无法隔离本轮 CLI 进程树，已停止') from None
            while True:
                if cancel is not None and cancel.is_set():
                    raise Stopped('cancelled')
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    raise subprocess.TimeoutExpired(cmd,timeout)
                try:
                    stdout,stderr=proc.communicate(input=data,timeout=min(.12,remaining))
                    return subprocess.CompletedProcess(cmd,proc.returncode,stdout,stderr)
                except subprocess.TimeoutExpired:
                    data=None
        finally:
            if job is not None:
                win32api.CloseHandle(job)
            elif proc is not None:
                try:
                    os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if proc is not None:
                try:
                    proc.communicate(timeout=3)
                except (OSError,ValueError,subprocess.TimeoutExpired):
                    if proc.poll() is None:
                        proc.kill()
                proc.wait(timeout=3)
                if job is not None and on_launch is not None:
                    # The gate acknowledges the target's Popen, never its own.
                    # A killed gate may not have written yet: do not guess.
                    try:
                        with receipt.open('rb') as f:
                            started={b'1':True,b'0':False}.get(f.read(2))
                    except OSError:
                        started=None
                    on_launch(started)
