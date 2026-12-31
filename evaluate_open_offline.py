"""Independent, transport-free research sandbox. Nothing here changes runtime decisions.

The numeric open-set classifier is refitted from raw reference triples; it never
uses a learned projection or reranker that has seen a held-out class. The
distributions use disjoint occurrences from a *histogram*; actual session
independence and production calibration cannot be inferred.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys

os.environ['OPENBLAS_NUM_THREADS']='1'
import numpy as np

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'app'))
import dubias_detector as DD
from dubias_kernel._rerank import _unpack
import fingerprint_evidence as E
import model_identifier as MI
import six_checks as SC

SEED=261226
FOLDS=5


def save(out,name,rows):
    with (out/(name+'.csv')).open('x',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def transform(seq):
    # No learned parameters here, in particular none of the Dubias SDK projections.
    x=np.asarray(seq,dtype=np.int64)-1
    if not len(x) or min(x)<0 or max(x)>=355:
        raise ValueError('Unusable reference')
    def hist(a,bins):
        y=np.bincount(a,minlength=bins)
        return np.sqrt(y/y.sum())
    lengths=np.array([len(x)/332,len(set(x.tolist()))/len(x)])
    gaps=np.abs(np.diff(x))
    return np.concatenate([hist(x,355),hist(x%10,10),hist(x%7,7),hist(np.minimum(gaps//10,35),36),
        hist((x[:-1]%10)*10+x[1:]%10,100),hist(x[:30],355),lengths])


def numeric(out,*,full=True):
    art=DD.DubiasDetector()._ensure_loaded()
    triples={}
    all_digests=set()
    discarded=0
    for m,bank in zip(art['model_ids'],art['rerank'],strict=True):
        seqs=_unpack(bank)
        eligible=[]
        for i in range(0,len(seqs),3):
            block=seqs[i:i+3]
            lower,upper=(292,332) if full else (183,333)
            if any(not lower<=len(s)<=upper for s in block):
                discarded+=1
                continue
            digests={E.sequence_hash(s) for s in block}
            if len(digests)!=3 or all_digests.intersection(digests):
                raise ValueError('Reference group overlap')
            all_digests.update(digests)
            eligible.append((i//3,np.mean([transform(x) for x in block],axis=0)))
        if len(eligible)>=10:
            random.Random(f'{SEED}:{m}').shuffle(eligible)
            triples[m]=eligible
    names=sorted(triples)
    random.Random(SEED).shuffle(names)
    records=[]
    splits=[]
    for fold in range(FOLDS):
        unknown=set(names[fold::FOLDS])
        known=sorted(set(names)-unknown)
        # 6 training triples / 2 calibration / 2 test; unknown classes have zero fit or calibration rows.
        train=np.stack([[x[1] for x in triples[m][:6]] for m in known])
        mu=train.mean(axis=1)
        scales=np.maximum(.01,train.std(axis=(0,1)))
        def ranks(m,pos):
            query=np.mean([x[1] for x in triples[m][pos:pos+2]],axis=0)
            ds=np.mean(((query-mu)/scales)**2,axis=1)
            first,second=np.argsort(ds)[:2]
            return known[first],float(ds[first]),float(ds[second]-ds[first])
        calibration=[ranks(m,6) for m in known]
        radius=float(np.quantile([x[1] for x in calibration],.95))
        gap_floor=float(np.quantile([x[2] for x in calibration],.05))
        for m in names:
            u=m in unknown
            groups=[x[0] for x in triples[m]]
            splits.append(dict(fold=fold,model=m,unknown=u,enrollment=[] if u else groups[:6],
                               calibration=[] if u else groups[6:8],test=groups[8:10]))
            nearest,d,gap=ranks(m,8)
            reject=d>radius or gap<gap_floor
            records.append(dict(fold=fold,model=m,unknown=u,nearest=nearest,referenceCount=len(known),
                radius=radius,distance=d,gapFloor=gap_floor,margin=gap,declined=reject,
                outcome='abstain' if reject else 'incorrect' if u or nearest!=m else 'correct',
                familyMatch=False if reject else SC.family(nearest)==SC.family(m)))
    prefix='' if full else 'rank-only-'
    save(out,prefix+'held-out-models',records)
    (out/(prefix+'splits.json')).write_text(E.canonical(splits),encoding='utf8')
    return dict(lengthRange=[lower,upper],models=len(names),excludedModels=sorted(set(art['model_ids'])-set(names)),excludedTriples=discarded,
        groupsPerKnown=dict(fit=6,calibration=2,test=2),folds=FOLDS,requestsPerTest=6,
        known=dict(Counter(r['outcome'] for r in records if not r['unknown'])),
        unknown=dict(Counter(r['outcome'] for r in records if r['unknown'])),
        caveat='Whole model out before fitting. Known test blocks are reused across folds. '
               'This experimental classifier is NOT the fitted production reranker.')


def draw(counts,rng,n,temperature=1.):
    return rng.choices(list(counts),weights=[c**(1/temperature) for c in counts.values()],k=n)


def js(candidate,obs):
    # Upstream JSD iterates a union of keys. Use stable integer labels per
    # cell so PYTHONHASHSEED cannot turn an exact tie into a unique win.
    # This only renames words; the observed and reference counts are unchanged.
    def cell(k):
        a,b=candidate[k]['counts'],obs[k]
        labels=sorted(set(a)|set(b))
        return MI.pamela_jsd({i:a.get(w,0) for i,w in enumerate(labels)},
                             {i:b.get(w,0) for i,w in enumerate(labels)})
    return round(math.fsum(cell(k) for k in sorted(obs))/len(obs),12)


def choices(train,obs):
    # Finite-choice view = fixed per-cell top 4 training words and an OTHER bin.
    # This is not a new conversation with a forced-choice prompt.
    out={}
    for k in obs:
        allowed=set(w for w,_ in Counter(train[k]['counts']).most_common(4))
        out[k]=Counter(w if w in allowed else '__other__' for w,n in obs[k].items() for _ in range(n))
    return out


def distribution(out):
    pamela=json.loads(MI.PAMELA_BANK_PATH.read_text('utf8'))
    bank=pamela['models']
    ids=sorted(bank)
    cells=[p['id'] for p in MI.PAMELA_PROBES]
    complete=[m for m in ids if all(sum(bank[m][c]['counts'].values())>=12 for c in cells)]
    train={}
    calibration={}
    test={}
    # Occurrence splits are reproducible but no API/session keys exist in the upstream summary.
    for m in complete:
        train[m]={}
        calibration[m]={}
        test[m]={}
        for c in cells:
            words=list(Counter(bank[m][c]['counts']).elements())
            random.Random(f'{SEED}:{m}:{c}').shuffle(words)
            train[m][c]=dict(counts=Counter(words[:6]))
            calibration[m][c]=Counter(words[6:9])
            test[m][c]=Counter(words[9:12])
    rows=[]
    for m in complete:
        rng=random.Random(f'{SEED}:{m}')
        candidates=sorted(set(complete)-{m})
        alternatives=rng.sample(candidates,2)
        diff=js(train[m],test[m])
        known=sorted((js(train[alt],test[m]),alt) for alt in candidates)
        for k in (8,32,len(complete)):
            subset=sorted((js(train[alt],test[m]),alt) for alt in rng.sample(candidates,k-1))
            rows.append(dict(model=m,candidates=k,selfJSD=diff,bestOther=subset[0][1],
                nearestOtherJSD=subset[0][0],gap=subset[0][0]-diff,correct=diff<subset[0][0],
                tie=diff==subset[0][0],knownRank=1+sum(d<diff for d,_ in known)))
    save(out,'candidate-sensitivity',rows)
    full=[r for r in rows if r['candidates']==len(complete)]
    finite=[]
    groups=defaultdict(list)
    for count in (4,8):
        domain=cells[:count]
        thresholds={}
        for view in ('words','finite'):
            ds=[]
            for mid in complete:
                sample={k:calibration[mid][k] for k in domain}
                if view=='finite':
                    sample=choices(train[mid],sample)
                ds.append(js(train[mid],sample))
            thresholds[view]=float(np.quantile(ds,.95))
        for i,mid in enumerate(complete):
            others=sorted(set(complete)-{mid})
            rng=random.Random(f'{SEED}:{mid}:alt')
            alt,third=rng.sample(others,2)
            for temp in (.7,1.,1.4):
                for rate in (0,.01,.03,.05,.1,.2,.3,.5,1.):
                    for mode in ('fixed','three'):
                        rng=random.Random(f'{SEED}:{mid}:{count}:{temp}:{rate}:{mode}')
                        n=count*5
                        changed=set(rng.sample(range(n),math.floor(n*rate+.5)))
                        sample={k:Counter() for k in domain}
                        for j in range(n):
                            src=mid if j not in changed else (third if mode=='three' and j%2 else alt)
                            key=domain[j%count]
                            word=draw(test[src][key],rng,1,temp)[0]
                            sample[key][word]+=1
                        # Do not use the 3/occurrence calibration cutoff on 5/cell simulated data.
                        for view in ('words','finite'):
                            obs=sample if view=='words' else choices(train[mid],sample)
                            d=js(train[mid],obs)
                            family=SC.family(mid)==SC.family(alt)
                            groups[count,view,mode,rate,temp].append((d,len(changed),family))
        for view in ('words','finite'):
            for mid in complete:
                obs={c:test[mid][c] for c in domain}
                if view=='finite':
                    obs=choices(train[mid],obs)
                d=js(train[mid],obs)
                finite.append(dict(model=mid,cells=count,n=count*3,view=view,distance=d,
                    calibration=thresholds[view],outside=d>thresholds[view]))
    effects=[]
    for (count,view,mode,rate,temp),values in groups.items():
        same=[d for d,_,s in values if s]
        other=[d for d,_,s in values if not s]
        effects.append(dict(cells=count,view=view,mode=mode,target=rate,tempReweight=temp,n=5*count,
            trials=len(values),actual=values[0][1],meanJSD=np.mean([x[0] for x in values]),
            sameFamily=len(same),sameJSD=np.mean(same) if same else None,crossFamily=len(other),
            crossJSD=np.mean(other) if other else None,threshold=None,formalDetection=None))
    save(out,'behavioral-distance',effects)
    save(out,'behavioral-calibration',finite)
    return dict(full=len(ids),complete=len(complete),cells=cells,split='6/3/3 occurrence partition per cell, discarded excess',
        closedSetUniqueFirst=sum(r['correct'] for r in full),closedSetTied=sum(r['tie'] for r in full),
        distanceDecimals=12,testsPerModel=24,controls='Test split resampled for 5/cell; temperature is histogram reweighting only.',
        caveat='No timing, provider or session metadata. No formal distributional alarm calibration.')


def tokenizer(out):
    raw=json.loads(MI.TOKENIZER_BANK_PATH.read_text('utf8'))
    bank=MI._PreparedTokenizerBank(raw)
    ids=bank.next_probes(None,set(),4)
    rows=[]
    for k in range(1,5):
        lookup=Counter(tuple(c['counts'][bank.index[id_]] for id_ in ids[:k]) for c in bank.classes)
        rows.append(dict(probes=k,withEmptyBaseline=k+1,wordLists=len(bank.classes),
            distinctPatterns=len(lookup),singleton=sum(x==1 for x in lookup.values()),
            worstCollision=max(lookup.values()),candidates=raw['source']['candidates']))
    save(out,'metering',rows)
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    result=dict(seed=SEED,source=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                numeric=numeric(args.out),rankingSensitivity=numeric(args.out,full=False),tokenizer=tokenizer(args.out),distribution=distribution(args.out),
                liveRequests=0,productionValidation=False)
    (args.out/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(E.canonical(result))


if __name__=='__main__':
    main()
