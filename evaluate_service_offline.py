"""Frozen paired experiment (no network, credentials, clients, or writes to inputs).

Examples and exact denominators are documented in the audit evidence directory.
The new grouped arm is deliberately experimental and is NOT used to alert users.
"""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
import csv
from functools import lru_cache
import gzip
import hashlib
from itertools import combinations
import json
import math
import os
from pathlib import Path
import random
import statistics
import sys
import time

os.environ['OPENBLAS_NUM_THREADS']='1'
import numpy as np
import evaluate_audit_offline as F

SEED=261226
SIZES=(3,6,12,18,30,60,100,150,300,600)
RATES=(0,1,2,3,5,10,15,20,30,50,100)
MODES=('fixed','iid','burst','intermittent','periodic','time-switch','recovery','three','four')
FAULTS=('complete','missing','timeout','truncated','duplicate','out-of-range','response-name','deployment','template')
METHODS=('V2','V3','GroupE')
ROOT=Path(__file__).resolve().parent


def write(out,name,obj):
    file=out/name
    if name.endswith('.json'):
        file.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')
    else:
        with file.open('x',encoding='utf-8-sig',newline='') as fp:
            writer=csv.DictWriter(fp,fieldnames=list(obj[0]))
            writer.writeheader()
            writer.writerows(obj)


def check_inputs(history,path):
    for name,file in (('v2','baseline.json'),('v3','frozen-v3.json')):
        for f,digest in F.read(path/file)['hashes'].items():
            if F.sha(path/name/f)!=digest:
                raise ValueError(f'Freeze mismatch: {name}/{f}')
    signature=hashlib.sha256(json.dumps([F.sha(path/'baseline.json'),
        *[F.sha(history/f'paired-{name}.json') for name in F.CHANNELS]],sort_keys=True).encode()).hexdigest()
    if F.sha(path/'rank-cache.json.gz')!=F.read(path/'frozen-replay/manifest.json')['rankCache']:
        raise ValueError('Frozen ranking index has changed')
    sys.path[:0]=[str(path/'v2/app'),str(path/'v3/app')]
    global V,R,T
    import version_verifier as V
    import audit_risk as R
    import audit_timeline as T
    for module,base in ((V,'v2'),(R,'v3'),(T,'v3')):
        if Path(module.__file__).resolve().parent!=path/base/'app':
            raise ValueError('Run the offline experiment in a fresh interpreter')
    ranking={}
    with gzip.open(path/'rank-cache.json.gz','rt',encoding='utf8') as fp:
        if fp.readline().strip()!=signature:
            raise ValueError('History and reference hashes do not match')
        for line in fp:
            channel,ix,decision,scores=json.loads(line)
            ranking[channel,tuple(ix)]=decision,[dict(model=m,score=s) for m,s in scores]
    return F.panels(history,path/'v2'),ranking,signature


def placements(mode,n,rate,rng):
    k=math.floor(n*rate/100+.5)
    if mode=='iid':
        pos=[j for j in range(n) if rng.random()<rate/100]
    elif mode=='burst':
        j=rng.randrange(n-k+1)
        pos=list(range(j,j+k))
    elif mode=='intermittent':
        pos=sorted(range(n),key=lambda j:((j//3)%2,rng.random()))[:k]
    elif mode=='periodic':
        shift=rng.randrange(n)
        pos=[(shift+i*n//k)%n for i in range(k)]
    elif mode=='time-switch':
        pos=list(range(n-k,n))
    elif mode=='recovery':
        pos=list(range((n-k)//2,(n-k)//2+k))
    else:
        pos=rng.sample(range(n),k)
    out=[0]*n
    for j,i in enumerate(pos):
        out[i]=1+j%({'three':2,'four':3}.get(mode,1))
    return out


@lru_cache(maxsize=1024)
def upper(successes,n,alpha=.05):
    """One-sided binomial design diagnostic only. Training LOO groups need not be i.i.d."""
    if successes>=n:
        return 1.
    lo,hi=0.,1.
    for _ in range(52):
        x=(lo+hi)/2
        tail=sum(math.comb(n,k)*x**k*(1-x)**(n-k) for k in range(successes+1))
        if tail<alpha:
            hi=x
        else:
            lo=x
    return hi


def grouped(score,arm_count,epoch):
    """One Bernoulli event / triple / challenger. Lag the primary; allocate across all arms.
    Uses an upper sensitivity envelope on LOO group reversal frequency, NOT a valid
    production null bound. An empirical LOO tail is not an independent calibration.
    """
    if not score:
        return False
    threshold=math.log((arm_count-1)*epoch*(epoch+1)/.01)
    for k,n,q in score.values():
        if q>=1 or k<2:
            continue
        logs=[]
        for fraction in (.1,.25,.5,.8):
            p=q+fraction*(1-q)
            logs.append(k*math.log(p/q)+(n-k)*math.log((1-p)/(1-q)))
        peak=max(logs)
        if peak+math.log(sum(math.exp(x-peak) for x in logs)/len(logs))>=threshold:
            return True
    return False


class Channel:
    def __init__(self,name,record,path,ranking):
        from dubias_kernel._rerank import _unpack
        self.name=name
        self.doc,raw,answers,self.base,self.paired=record
        self.nraw=len(raw)
        self.raw=raw
        self.rank=ranking
        self.v=V.Verifier(V.DD.DubiasDetector())
        self.ref=R.Reference(self.v)
        self.new_ranks=0
        self.d=[]
        self.feats={}
        self.votes={}
        self.training={tuple(x) for g in self.v.art['rerank'] for x in _unpack(g)}
        banks=[F.read(path/'v2/app/data'/f'dubias_{s}_samples.json') for s in ('demo','retest')]
        labels=[self.doc['model'],self.doc['controls']]
        self.labels=labels+sorted(set(banks[0])-set(labels))
        self.answers=answers+[o for b in banks for o in b[self.labels[3]]['outputs']]
        seen=set()
        for ix in F.chunks(range(len(self.answers))):
            b=self.v.score([self.answers[i] for i in ix])
            if (name,ix) in ranking:
                expected=ranking[name,ix]
                if expected[1]!=[dict(model=r['model'],score=r['score']) for r in b.analysis['results']]:
                    raise ValueError('Rank cache score differed')
            for i,d in zip(ix,b.analysis['diagnostics'],strict=True):
                if i<self.nraw and raw[i].get('outOfRange'):
                    d['raw_out_of_range_count']=raw[i]['outOfRange']
                self.d.append(d)
                if V.quality_of([d]):
                    continue
                o=self.answers[i]
                seq=tuple(V.DD.requested_numbers(V.DD.parse_numbers(o['text']),o['expected_count']))
                if seq in self.training or seq in seen:
                    raise ValueError('Unreported answer reuse')
                seen.add(seq)
                self.feats[i]=self.v._features([list(seq)])[0]
        self.valid=tuple(i for i in range(self.nraw) if i in self.feats)
        if self.valid[:30]!=self.base:
            raise ValueError('Changed original panel')
        self.original_count=len(self.valid)
        self.alt=self.nraw
        self.triplet=lru_cache(maxsize=8192)(self.triplet)
        self.assess=lru_cache(maxsize=25000)(self.assess)

    def triplet(self,ix):
        if (self.name,ix) not in self.rank:
            self.new_ranks+=1
            return self.v.score([self.answers[i] for i in ix])
        state,scores=self.rank[self.name,ix]
        features=np.stack([self.feats[i] for i in ix]) if state=='scored' and all(i in self.feats for i in ix) else None
        return V.Batch(dict(results=scores,decision=state,diagnostics=[self.d[i] for i in ix]),features)

    def assess(self,indices,bootstrap):
        triples=F.chunks(indices)
        batches=[self.triplet(t) for t in triples]
        ds=[d for b in batches for d in b.analysis['diagnostics']]
        quality=(next((V.quality_of([x]) for x in ds if V.quality_of([x])), '') if bootstrap else V.quality_of(ds))
        review=self.v.compare(batches)
        review.update(V.summarize(review,quality,False))
        facts=self.ref.extract(review,batches,quality)
        facts.update(independent=sum(not V.quality_of([d]) for d in ds),warnings=[])
        # Attribute each qualifying alternative event to the original triple, not each vote.
        grouped_hits=Counter()
        if facts['eligible']:
            signals=iter(facts['signals'])
            for b in batches:
                seen=set()
                for d in b.analysis['diagnostics']:
                    if d['winner']!=facts['primary']:
                        s=next(signals)
                        if s['strong']:
                            seen.add(s['winner'])
                grouped_hits.update(seen)
        return facts,grouped_hits

    def trial(self,ids,boot=True,fault='complete'):
        labels=[0 if i<self.nraw else 1+(i-self.nraw)//6 for i in ids]
        counts=Counter(labels)
        injected=[i for i,x in enumerate(labels,1) if x]
        modes=counts.most_common()
        tie=len(modes)>1 and modes[0][1]==modes[1][1]
        truth=self.labels[modes[0][0]]
        n=len(ids)
        used=n-n%3
        first=[None]*3
        rows=[]
        primary=None
        group_counts={}
        group_n=group_epoch=0
        valid=0
        max_strong=0
        for start in range(0,used,30):
            seq=tuple(ids[start:min(used,start+30)])
            facts,hits=self.assess(seq,boot)
            eligible=facts['independent']
            if fault!='complete' and start==0:
                # A defect is declared at the first scored position. Treat the block as
                # ineligible for every arm before comparing alerts. Not a real service trace.
                eligible-=int(fault in ('missing','timeout','truncated','duplicate','out-of-range'))
                facts=dict(facts,identity=None,eligible=False,batchStatus='insufficient',state='insufficient',
                           independent=eligible,reason=fault)
            valid+=eligible
            rows.append(facts)
            active,epoch=T.segment(rows)
            risk=R.decide(active,epoch)
            max_strong=max(max_strong,risk['strong'])
            g_available=False
            g_alarm=False
            if facts['eligible']:
                if primary and primary==facts['primary']:
                    g_available=True
                    groups=len(seq)//3
                    for mid,item in facts['alternatives'].items():
                        ref=item['reference']
                        # Count groups with any geometric reversal. A cluster with >=2
                        # consumes at least two reversals; this is a conservative upper count.
                        q=upper(min(ref['groups'][0],ref['reversals']-ref['clusters']),ref['groups'][0])
                        group_counts.setdefault(mid,[0,group_n,q])
                    for mid,arm in group_counts.items():
                        arm[0]+=hits[mid]
                        arm[1]+=groups
                    group_n+=groups
                    g_alarm=grouped(group_counts,facts['models'],group_epoch)
                elif facts['identity']:
                    group_epoch+=1
                    primary=facts['identity']
                    group_counts={}
                    group_n=0
                else:
                    primary=None
                    group_counts={}
                    group_n=0
            for j,flag in enumerate((facts['batchStatus']=='suspected',risk['alarm'],g_alarm)):
                if flag and first[j] is None:
                    first[j]=start+len(seq)
        prediction=facts['identity']
        family=V.DD.model_family_info
        result=dict(n=n,scored=used,valid=valid,unique=len(set(ids)),drawsBeyondUnique=n-len(set(ids)),
            inserted=len(injected),insertedScored=sum(i<=used for i in injected),
            sources=len(counts),mixture=len(counts)>1,labels=dict(counts),firstChange=injected[0] if injected else None,
            prediction=prediction,majority=None if tie else truth,primaryStatus='tie' if tie else
            'abstain' if not prediction else 'correct' if prediction==truth else 'wrong',
            familyCorrect=None if tie else bool(prediction and family(prediction)[0]==family(truth)[0]),
            maxStrong=max_strong,ordinal=first,abstain=[not first[0] and facts['batchStatus']=='insufficient',
            not first[1] and risk['level'] in ('insufficient','outside'),not first[2] and not g_available],
            plannedTransmissions=n,actualNewTransmissions=0,tokenCost=None,minutesToFirstAlarm=None)
        return result

    def indices(self,mask,shift):
        return [self.base[i%30] if not m else self.alt+6*(m-1)+(i+shift)%6 for i,m in enumerate(mask)]


def ratio(a,b):
    return round(a/b,7) if b else None


def aggregate(channel,mode,rate,rows,*,fault='complete',scope='stress'):
    count=len(rows)
    assessable=[x for x in rows if x['primaryStatus']!='tie']
    mixed=[x for x in rows if x['mixture']]
    pure=[x for x in rows if not x['mixture']]
    target=len(assessable)
    for i,method in enumerate(METHODS):
        alarms=[x for x in rows if x['ordinal'][i]]
        first=[x['ordinal'][i] for x in alarms]
        delay=[x['ordinal'][i]-x['firstChange'] for x in alarms if x['mixture'] and
               x['firstChange'] is not None and x['ordinal'][i]>=x['firstChange']]
        detected=sum(x['mixture'] and x['ordinal'][i]>=x['firstChange'] for x in alarms)
        fp=sum(not x['mixture'] for x in alarms)
        yield dict(channel=channel,scope=scope,method=method,mode=mode,n=rows[0]['n'],targetRate=rate,
            quality=fault,trials=count,trialPositions=sum(r['n'] for r in rows),
            uniqueMin=min(r['unique'] for r in rows),uniqueMax=max(r['unique'] for r in rows),
            bootstrapDraws=sum(r['n'] for r in rows) if scope=='stress' else 0,
            inserted=sum(r['inserted'] for r in rows),insertedScored=sum(r['insertedScored'] for r in rows),
            actualMin=min(r['inserted'] for r in rows),actualMax=max(r['inserted'] for r in rows),
            tie=count-target,identityDenominator=target,
            correct=ratio(sum(r['primaryStatus']=='correct' for r in rows),target),
            wrong=ratio(sum(r['primaryStatus']=='wrong' for r in rows),target),
            abstain=ratio(sum(r['primaryStatus']=='abstain' for r in rows),target),
            familyCorrect=ratio(sum(bool(r['familyCorrect']) for r in rows),target),
            mixed=len(mixed),pure=len(pure),alarms=len(alarms),detected=detected,missed=len(mixed)-detected,
            conditional=ratio(detected,len(mixed)),miss=ratio(len(mixed)-detected,len(mixed)),
            planYieldResampled=ratio(detected,count) if rate>0 and rate<100 else None,
            independentEndToEnd=None,apparentPureFP=ratio(fp,len(pure)),fp=fp,
            routeAbstain=ratio(sum(x['abstain'][i] for x in rows),count),
            firstPositionMedian=statistics.median(first) if first else None,firstAlertClock=None,
            meanDelayPositions=statistics.mean(delay) if delay else None,unknownFalseAttribution=None,
            meanValid=statistics.mean(x['valid'] for x in rows),actualNewTransmissions=0,realTokens=None,
            productionCost=None,independentCI=None,release=False)


def controls(ch,out):
    base=ch.base
    rows=[]
    for n,k in [(6,0),(6,1),(6,2),(6,3),(30,1)]:
        cases=[]
        for j in range(0,30,n):
            for positions in combinations(range(n),k):
                # Exhaust every position and every control at k=1. For k=2,3 use
                # the matching per-position control (one permutation per subset).
                for ctrl in range(6 if k==1 else 1):
                    seq=list(base[j:j+n])
                    for pos in positions:
                        seq[pos]=ch.alt+(ctrl if k==1 else pos)
                    case=ch.trial(seq,False)
                    cases.append(case)
                    print(json.dumps(dict(channel=ch.name,indices=seq,**case),separators=(',',':')),file=out)
        rows.extend(aggregate(ch.name,'position-'+str(k),100*k/n,cases,scope='enumeration'))
    for label,seqs in [('original6',[range(i,i+6) for i in range(0,30,6)]),
                       ('original30',[range(30)]),('eligible30',[base])]:
        rows.extend(aggregate(ch.name,label,0,[ch.trial(x,False) for x in seqs],scope='transport'))
    return rows


def diagnostics(ch):
    primary,alt=ch.labels[:2]
    ref=ch.ref.pair(primary,alt)
    diag=[]
    for n in SIZES:
        floor=math.log((len(ch.v.art['model_ids'])-1)*2/R.ALPHA)
        best=None
        for k in range(2,n+1):
            a=R.log_e(k,n,ref['noise'])
            b=R.log_e(k,n,ref['tailNoise'])
            if max(a,b)+math.log((1+math.exp(-abs(a-b)))/2)>=floor:
                best=k
                break
        diag.append(dict(channel=ch.name,left=primary,right=alt,n=n,geometricNoise=ref['noise'],
            tailNoise=ref['tailNoise'],groups=ref['groups'][0],reversals=ref['reversals'],
            clusters=ref['clusters'],bestCaseRequired=best,threshold=floor,
            groupUpperSensitivity=upper(ref['reversals']-ref['clusters'],ref['groups'][0])))
    return diag


def execute(args):
    t0=time.monotonic()
    history,path=args.history.resolve(),args.freeze.resolve()
    data,ranks,signature=check_inputs(history,path)
    out=args.out.resolve()
    if path in out.parents or history in out.parents:
        raise ValueError('Keep historical freezes read-only')
    out.mkdir(parents=True,exist_ok=False)
    matrix=[]
    metrics=[]
    tests=[]
    design=[]
    transport=[]
    rerun=[]
    with gzip.open(out/'controlled.jsonl.gz','xt',encoding='utf8') as small, \
            gzip.open(out/'traces.jsonl.gz','xt',encoding='utf8') as long:
        for name in F.CHANNELS:
            ch=Channel(name,data[name],path,ranks)
            panels=controls(ch,small)
            metrics.extend(panels)
            print(name,[(x['n'],x['mode'],x['alarms'],x['trials']) for x in panels if x['method']=='V2'],flush=True)
            design.extend(diagnostics(ch))
            transport.append(dict(channel=name,attempts=ch.nraw,valid=len(ch.valid),selected=len(ch.base),
                    input=ch.doc['inputTokens'],output=ch.doc['outputTokens'],seconds=sum(x['elapsed'] for x in ch.raw),
                    errors=ch.doc['allStatus'],fees=None,independence='unknown'))
            if args.controls:
                continue
            for arm,seq,expected in ch.paired:
                result=ch.trial(seq,False)
                route='alarm' if result['ordinal'][0] else 'abstain' if result['abstain'][0] else 'no_alert'
                if (result['prediction'],route)!=(expected['main'],expected['route']):
                    raise ValueError(f'Frozen V2 mismatch: {name} {arm}')
                rerun.append(dict(channel=name,arm=arm,main=result['prediction'],route=route,
                    v3=bool(result['ordinal'][1]),grouped=bool(result['ordinal'][2])))
            for n in SIZES:
                for rate in RATES:
                    for mode in MODES:
                        trials=[]
                        for j in range(args.repeats):
                            rng=random.Random(f'{SEED}:{name}:{n}:{rate}:{mode}:{j}')
                            mask=placements(mode,n,rate,rng)
                            shift=rng.randrange(6)
                            indices=ch.indices(mask,shift)
                            rec=ch.trial(indices)
                            trials.append(rec)
                            print(json.dumps(dict(channel=name,mode=mode,rate=rate,repeat=j,shift=shift,
                                ids=indices,**rec),separators=(',',':')),file=long)
                        matrix.extend(aggregate(name,mode,rate,trials))
                    for f in FAULTS:
                        cases=[]
                        for shift in range(3):
                            mask=placements('fixed',n,rate,random.Random(f'{SEED}:{n}:{rate}:{shift}:fault'))
                            cases.append(ch.trial(ch.indices(mask,shift),True,f))
                        tests.extend(aggregate(name,'first-block-gate',rate,cases,fault=f,scope='fault-injection'))
                print(name,n,'new exact ranks',ch.new_ranks,'elapsed',round(time.monotonic()-t0,1),flush=True)
            ch.assess.cache_clear()
            ch.triplet.cache_clear()
    for title,rows in [('controls',metrics),('sensitivity',design),('matrix',matrix),('faults',tests),('paired',rerun)]:
        if rows:
            write(out,title+'.csv',rows)
    write(out,'manifest.json',dict(frozen=signature,seed=SEED,raw=transport,paired=len(rerun),repeats=args.repeats,
        positions=SIZES,rates=RATES,modes=MODES,quality=FAULTS,algorithms=METHODS,panels=len(matrix)//3*args.repeats,
        script=F.sha(Path(__file__)),newTransmissions=0,independentValidation=False,elapsed=time.monotonic()-t0,
        unsupported=['unknown mixture: no independently identified unknown source',
                     'wall-clock alarm delay, realized prices, pure production identity',
                     'fault cross-product outside declared first-block gate'],
        method='Counterfactual bootstrap stress. Each 30-position window is scored in triples. '
               'Reported identity is last block vs whole-trajectory majority; ties separate. '
               'Controls are fixed supplied fixtures; not independent trials or measured production rates.'))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history',type=Path)
    parser.add_argument('freeze',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--repeats',type=int,default=12,choices=range(1,101))
    parser.add_argument('--controls',action='store_true')
    execute(parser.parse_args())
