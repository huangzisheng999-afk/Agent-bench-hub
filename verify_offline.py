"""Rebuild visual fixtures with the native host, then collect every pytest file."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def main():
    node = shutil.which('node')
    if not node:
        raise SystemExit('Node.js 24 is required by the offline UI tests')
    with tempfile.TemporaryDirectory(prefix='bench-offline-') as temp:
        root = Path(temp)
        env = {k:os.environ[k] for k in ('SystemRoot','WINDIR','COMSPEC','PATHEXT','ProgramFiles',
               'ProgramFiles(x86)','ProgramData','SYSTEMDRIVE','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS')
               if k in os.environ}
        env.update(USERNAME='offline',USERDOMAIN='LAB',PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',
                   PYTHONNOUSERSITE='1',PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',NO_PROXY='*',
                   PATH=os.pathsep.join((str(Path(sys.executable).parent),os.environ['SystemRoot']+'\\System32',
                                        os.environ['SystemRoot'],str(Path(node).parent))))
        for key,rel in {'TEMP':'tmp','TMP':'tmp','HOME':'user','USERPROFILE':'user',
                        'APPDATA':'user/AppData/Roaming','LOCALAPPDATA':'user/AppData/Local'}.items():
            env[key]=str(root/rel)
            Path(env[key]).mkdir(parents=True,exist_ok=True)
        env['HOMEDRIVE']=root.drive
        env['HOMEPATH']=env['USERPROFILE'][len(root.drive):]
        def run(label,*args):
            path=root/label
            path.mkdir()
            env['AGENT_BENCH_HOME']=str(path)
            print('>',sys.executable,*args,'empty home:',not any(path.iterdir()),flush=True)
            subprocess.run([sys.executable,'-B','-X','utf8',*args],cwd=ROOT,env=env,check=True,timeout=600)
        for mode in ('snow','rain','boards'):
            run(mode,'verify_instruments.py',mode)
        run('pytest','-m','pytest','-vv','--tb=short','-p','no:cacheprovider','--ignore=tests_installer.py')


if __name__=='__main__':
    main()

