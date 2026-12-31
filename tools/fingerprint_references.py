"""Inspect shipped banks and validate independently collected paired knowledge. Offline only."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from itertools import combinations
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import fingerprint_evidence as E
import fingerprint_registry as G
import model_identifier as MI
import six_checks as SC
import version_verifier as V


def unique(pairs):
    if len(dict(pairs))!=len(pairs):
        raise ValueError('Duplicate JSON keys')
    return dict(pairs)


def load(path):
    if path.stat().st_size>16_000_000:
        raise ValueError('Reference file is too large')
    return json.loads(path.read_text(encoding='utf-8-sig'),object_pairs_hook=unique)


def admit(source,target,destination):
    if not re.fullmatch(r'[0-9a-f]{64}',target or ''):
        raise ValueError('Use the target channelId from the approved local plan, not a URL or account')
    doc=load(source)
    refs=G.validate_knowledge(doc,target_id=target)
    usable=[pair for pair in combinations(sorted(refs),2) if len(V.contrast(pair,refs.get))>=G.MIN_CONTRAST]
    result=dict(reviewedDigest=E.digest(doc),targetId=target,usable=len(usable),protocol=doc['protocol'])
    if destination:
        # A separate, explicit review step. No automatic download, installation or replacement.
        with destination.open('x',encoding='utf8') as fp:
            fp.write(E.canonical(dict(result,bank=doc)))
    return result


def inventory(out):
    manifest=load(ROOT/'tools/banks.json')
    allow={line.partition(' ')[2] for line in (ROOT/'release-files.txt').read_text('utf8').splitlines()
           if line.startswith('runtime ')}
    files={ROOT/'app/data'/k for k in manifest}
    files.update((ROOT/'app/dubias_kernel').glob('*.py'))
    files.update((ROOT/'app/data').glob('*LICENSE.txt'))
    files.update((ROOT/'app/data').glob('*.md'))
    files.add(ROOT/'app/data/media_atoms/NOTICE.txt')
    hashes=[]
    for f in sorted(files):
        path=f.relative_to(ROOT).as_posix()
        sha=SC.ref_hash(f)
        expected=manifest.get(path.removeprefix('app/data/'))
        if path not in allow or (expected and expected!=sha):
            raise ValueError('Release or digest mismatch: '+path)
        hashes.append(dict(path=path,sha256=sha,bytes=f.stat().st_size,allowlisted=True,pinned=expected is not None))
    with tempfile.TemporaryDirectory() as home:
        owner=MI.ModelIdentifier(custom_bank_path=Path(home)/'local.json',runs_store_path=Path(home)/'runs.json')
        catalog=G.inventory(owner)
        pairs=G.coverage(tuple(owner.dubias.model_ids),SC.ref_hash(SC.KBF))
    out.mkdir(parents=True,exist_ok=False)
    for name,data in [('coverage',pairs),('catalog',catalog['records']),('manifest',hashes)]:
        keys=list(dict.fromkeys(k for row in data for k in row))
        with (out/(name+'.csv')).open('x',encoding='utf-8-sig',newline='') as fp:
            w=csv.DictWriter(fp,fieldnames=keys)
            w.writeheader()
            w.writerows(data)
    (out/'inventory.json').write_text(E.canonical(catalog),encoding='utf8')
    return dict(files=len(files),pinned=len(manifest),models=len(catalog['records']),
                independent=catalog['independentlyValidated'],coverage=catalog['knowledge'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='operation',required=True)
    view=sub.add_parser('inventory')
    view.add_argument('--out',type=Path,required=True)
    bank=sub.add_parser('validate')
    bank.add_argument('source',type=Path)
    bank.add_argument('--target',required=True)
    bank.add_argument('--reviewed-out',type=Path,help='Only after independent source/license review; must not exist')
    args=parser.parse_args()
    try:
        result=inventory(args.out) if args.operation=='inventory' else admit(args.source,args.target,args.reviewed_out)
    except (ValueError,TypeError,KeyError,OSError,ArithmeticError,AttributeError) as exc:
        print('Rejected. Check schema, split isolation, permissions, or pinned files:',type(exc).__name__,file=sys.stderr)
        return 1
    print(E.canonical(result))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
