"""Produce immutable, explicit allow-list archives. No working-directory globs."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import zipfile

ROOT = Path(__file__).resolve().parent
VERSION = "1.3.0"


def files(kind, *, root=None, include_host=True):
    root = ROOT if root is None else root
    if kind not in {'runtime','source'}:
        raise ValueError(kind)
    seen=set()
    for record in (root/'release-files.txt').read_text('utf8').splitlines():
        scope,name=record.split(' ',1)
        path=PurePosixPath(name)
        if (scope not in ('runtime','source') or path.is_absolute() or '..' in path.parts
                or ':' in name or '\\' in name or any(part.startswith('.') for part in path.parts)
                or set(path.parts)&{'evidence','build','dist','__pycache__','agent-logos','appearance.json','custom_providers.json'}
                or path.suffix.lower() in {'.db','.pyc','.log','.sqlite','.env','.lnk','.jsonl','.key'}
                or name.casefold() in seen):
            raise ValueError('Unsafe or duplicate entry: '+name)
        seen.add(name.casefold())
        if kind=='runtime' and scope!='runtime':
            continue
        if not include_host and path.parts[0]=='host' and path.suffix.lower() in {'.exe','.dll'}:
            continue
        item=root/path
        if item.resolve(strict=True)!=item or not item.is_file():
            raise ValueError('Missing or linked asset: '+name)
        yield name


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,default=ROOT/'dist')
    out=parser.parse_args().output
    out.mkdir(exist_ok=True,parents=True)
    checksums = []
    for kind in ('runtime','source'):
        names=list(files(kind))
        dest=out/f'AgentBench-{VERSION}-{kind}.zip'
        with zipfile.ZipFile(dest,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for name in names:
                z.write(ROOT/name,name)
        with zipfile.ZipFile(dest) as z:
            if z.testzip() or z.namelist()!=names:
                raise ValueError('ZIP verification failed')
        sha=hashlib.sha256(dest.read_bytes()).hexdigest()
        checksums.append(f'{sha}  {dest.name}\n')
        print(kind,len(names),dest.name,sha)
    (out/'SHA256SUMS.txt').write_text(''.join(checksums),encoding='utf-8',newline='\n')


if __name__=='__main__':
    main()

