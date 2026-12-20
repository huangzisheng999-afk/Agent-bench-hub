"""Reproducible *in-bank simulation*, not an estimate of production error rates."""
from collections import Counter
from pathlib import Path
import json
import os
import random
import sys
import tempfile

DEMO = Path(__file__).resolve().parent
sys.path.insert(0,str(DEMO / 'app'))


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        os.environ['AGENT_BENCH_HOME']=home
        import model_identifier as MI
        import six_checks as S
        o=MI.ModelIdentifier(custom_bank_path=Path(home)/'local.json',runs_store_path=Path(home)/'runs.json')
        bank=o.pamela['models']
        seed=20261216
        names=sorted(bank)
        alternatives=random.Random(seed).sample(names,len(names))
        rows=[]
        for cells,n in [(4,5),(8,5),(8,10)]:
            for q in [0,.2,1/3,.5,1]:
                row=dict(design=f'{cells}x{n}',replacement=round(q,4),trials=0,rawReview=0,pooledReview=0,
                         sameFamily=0,sameFamilyReview=0,crossFamily=0,crossFamilyReview=0)
                for i,claim in enumerate(names):
                    rng=random.Random(f'{seed}:{cells}:{n}:{i}:{q}')
                    alt=alternatives[i] if alternatives[i]!=claim else names[(i+1)%len(names)]
                    family='sameFamily' if S.family(claim)==S.family(alt) else 'crossFamily'
                    obs={}
                    for p in MI.PAMELA_PROBES[:cells]:
                        key=p['id']
                        d=Counter()
                        for j in range(n):
                            source=alt if rng.random()<q else claim
                            cnt=bank[source][key]['counts']
                            d[rng.choices(list(cnt),weights=list(cnt.values()))[0]]+=1
                        obs[key]=d
                    test=S.mixture(bank,obs,claim)
                    row['trials']+=1
                    row[family]+=1
                    row['rawReview']+=int(test['gain']>=2 and test['support']>=2)
                    if test['state']=='review':
                        row['pooledReview']+=1
                        row[family+'Review']+=1
                rows.append(row)
                print(row['design'],row['replacement'],row['trials'],row['rawReview'],row['pooledReview'],flush=True)
        result=dict(method=S.VERSION,seed=seed,referenceDigest=S.digest(bank),gridFits=1440,
                    scope='Pamela only. Bernoulli draws from empirical reference histograms. '
                          'The same bank supplies samples and rankings. No independent calibration. '
                          'Rows count screening flags, not final identity conclusions.',
                    rows=rows)
        target=DEMO/'evidence'/'pamela-replay.json'
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':
    main()
