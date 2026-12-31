"""Redacted numerical sufficient statistics, open-set guard and independent evidence views.

The ranking and V2/V3 geometries see the same triples. Their votes must never be
multiplied or counted more than once. No reference is fitted to the tested answers.
"""
from __future__ import annotations

from collections import Counter
import math

import audit_risk as AR
import dubias_detector as DD
import fingerprint_evidence as E
import six_checks as SC
import version_verifier as V


def blank_review():
    return dict(pair=[],batches=[],references=[],version=V.VERSION,method='unavailable',
                tau=None,calibratedOpenSet=False)


def numeric(detector,outputs,claim):
    """The only numeric scorer used by the workbench, both online and for L3."""
    result=dict(rows=[],review=blank_review(),ranks=[],geometry=None,deltas=[])
    if not outputs:
        return result
    try:
        v=V.Verifier(detector)
    except ValueError:
        v=None
    batches=[]
    for i in range(0,len(outputs),3):
        part=outputs[i:i+3]
        if len(part)!=3:
            raise ValueError('未绑定的数值题位')
        b=v.score(part) if v else V.Batch(detector.analyze_outputs(part,allow_partial=True),None)
        batches.append(b)
        for j,d in enumerate(SC.challenge_evidence(b.analysis,claim)):
            d.update(index=i+j,attemptId=part[j].get('attemptId'))
            result['rows'].append(d)
        result['ranks'].append(dict(method=b.analysis['method'],decision=b.analysis['decision'],
            scores=[[x['model'],x['score']] for x in b.analysis['results']]))
    if v:
        review=result['review']=v.compare(batches)
        if review['pair']:
            left,right=[v.reference(mid).mean(0) for mid in review['pair']]
            result['deltas']=[None if b.features is None else
                (V._dist(b.features,right)-V._dist(b.features,left)).tolist() for b in batches]
        quality=SC.version_quality(result['rows'])
        if review['pair'] and len(batches)>=2 and not quality and all(review['batches']):
            # Preserve primitive measurements; eligibility is recomputed after provenance checks.
            temp=dict(review,**V.summarize(review,quality,False))
            ref=AR.Reference(v)
            facts=ref.extract(temp,batches,quality)
            if temp['status'] not in ('outside','insufficient'):
                main,other=review['pair']
                result['geometry']=dict(models=len(ref.ids),outside=facts['outside'],
                    main=ref.pair(main,other),signals=facts['signals'],
                    references={m:x['reference'] for m,x in facts['alternatives'].items()})
    return result


def rankings(num):
    """Raw mean rank scores; not softmax weights, not calibrated for partial batches."""
    totals=Counter()
    valid=[b for b in num['ranks'] if b['decision']=='scored']
    use=valid or [b for b in num['ranks'] if b['scores']]
    for batch in use:
        totals.update(dict(batch['scores']))
    return [dict(model=m,family=SC.family(m),score=round(s/len(use),6))
            for m,s in totals.most_common(5)]


def environment(ledger):
    attempts=[a for a in ledger['entries'] if a['kind'] not in ('upload','cleanup') and
              a['status'] in ('ok','tool','truncated')]
    # Wire formats for different modalities are expected to differ. Check the numerical design only.
    numeric=[a for a in attempts if a.get('section')=='numbers']
    facts={}
    for key in ('modelTag','deploymentTag','wireTag'):
        seq=numeric if key=='wireTag' else attempts
        facts[key]=sorted({a.get(key,'') for a in seq})
    return dict(**facts,changed=any(len(x)>1 for x in facts.values()),
                responseConflict=any(a.get('nameConflict') for a in attempts))


def observed_context(plan,env):
    base=plan['binding']
    if not any(env[k] for k in ('modelTag','deploymentTag','wireTag')):
        return dict(base)
    deployment=E.digest([base['deploymentId'],env])
    return dict(base,deploymentId=deployment,objectId=E.digest([base['objectId'],deployment]))


def duplicate_keys(row,attempt):
    keys={'answer:'+x for x in E.keys(row)}
    if attempt.get('requestTag'):
        keys.add('reply:'+attempt['requestTag'])
    return keys


def repeated_attempts(raw):
    """Deduplicate provider reply IDs across *all* tests, not just numbers.

    Distribution probes finish in arbitrary order. Their collector has already
    chosen the first logical occurrence, so do not mark a second 'first' by
    using thread scheduling order for that group.
    """
    prior=set(raw.get('prior',{}).get('seen',()))
    selected={r['attemptId']:r for r in (raw.get('distribution') or {}).get('records',[])}
    first={}
    duplicates=set()
    for a in raw['ledger']['entries']:
        tag=a.get('requestTag')
        if not tag:
            continue
        key=a['attemptId']
        if 'reply:'+tag in prior:
            duplicates.add(key)
        elif key in selected and first.get(tag,'distribution')=='distribution':
            if selected[key].get('duplicate'):
                duplicates.add(key)
        elif tag in first:
            duplicates.add(key)
        first.setdefault(tag,a.get('section'))
    return duplicates


def samples(raw,ctx,prior):
    attempts={a['attemptId']:a for a in raw['ledger']['entries']}
    seen=set(prior)
    out=[]
    rows=raw['numeric']['rows']
    manual=E.manual_latest(raw)
    for i,d in enumerate(rows):
        a=attempts.get(d.get('attemptId'),{})
        tags=duplicate_keys(d,a)
        repeat=not seen.isdisjoint(tags)
        seen.update(tags)
        sample=E.numeric_sample(d,raw['id'],ctx,i,repeat,session=raw['session'],attempt=a)
        if sample['challengeId'] in manual and ctx['source']=='manual':
            update=manual[sample['challengeId']]
            sample.update(at=update['at'],answerVersion=update['version'])
        if sample['grade']=='A' and (not a.get('requestTag') or not a.get('modelTag')
                                     or a.get('nameConflict') or a.get('terminalUnreported') or a.get('protocolMismatch')):
            sample.update({k:False for k in E.USES[1:]})
            sample.update(independent=False,grade='B')
            sample['reasons'].append('responseConflict' if a.get('nameConflict') else
                                     'terminalUnreported' if a.get('terminalUnreported') else
                                     'protocolMismatch' if a.get('protocolMismatch') else 'unverifiedSource')
        if (not E.row_valid(d) or (not a and ctx['source']!='manual') or raw['environment']['changed']
                or raw.get('referenceChanged')):
            sample.update({k:False for k in E.USES[1:]})
            sample.update(independent=False)
            if sample['grade'] in ('A','B'):
                sample.update(grade='C')
                sample['reasons'].append('environment' if raw['environment']['changed'] else 'unbound')
        out.append(sample)
    return out


def _facts(review,num,quality,changed):
    pair=review['pair']
    geom=num.get('geometry')
    facts=dict(primary=pair[0] if pair else None,identity=review['identity']['model'],
        batchStatus=review['routing']['status'],models=max(2,(geom or {}).get('models',2)),
        state=review['status'],alternatives={},signals=[],outside=0,votes=0,
        eligible=False,reason=quality or '')
    if not geom or quality or changed or review['status'] in ('outside','insufficient'):
        return facts
    votes=V._votes(review)
    facts.update(outside=geom['outside'],votes=votes[pair[0]])
    for s in geom['signals']:
        m=s['winner']
        ref=geom['references'][m]
        alt=facts['alternatives'].setdefault(m,dict(strong=0,weak=0,extreme=0,support=votes[m],reference=ref))
        strong=bool(ref['usable'] and s['distance']<=s['radius'] and s['excess']>0
                    and s['margin']>=V.MIN_MARGIN and s['rankGap']>=V.MIN_MARGIN)
        extreme=strong and s['primaryDistance']-s['distance']>4*ref['floor']
        alt['strong' if strong else 'weak']+=1
        alt['extreme']+=int(extreme)
        facts['signals'].append(dict(s,strong=strong,extreme=extreme))
    if facts['outside']*3>=len(num['rows']):
        facts.update(state='outside',reason='多条回答超出单题留组参考范围')
    elif not geom['main']['usable'] or not all(v['usable'] for v in geom['references'].values()):
        facts.update(reason='可区分参考不足')
    elif not votes[pair[0]] or facts['batchStatus']=='insufficient':
        facts.update(reason='缺少主要批次支持或分歧过散')
    else:
        facts['eligible']=True
    return facts


def knowledge_view(raw):
    k=raw.get('knowledge')
    if not k:
        return None
    data=[x for x in raw['ledger']['entries'] if x['section']=='knowledge']
    a=data[-1] if data else {}
    if (not k.get('matches') or not a.get('requestTag') or not a.get('modelTag')
            or a.get('status')!='ok' or a.get('attemptId')!=k.get('attemptId')
            or a.get('nameConflict') or a.get('terminalUnreported') or a.get('protocolMismatch')
            or a.get('attemptId') in repeated_attempts(raw)
            or raw['environment']['changed'] or raw['referenceChanged']):
        return dict(status='缺测',count=k['count'],opposes=False)
    return k


def identity(raw,ctx,items,distribution,tokenizer):
    plan=raw['plan']
    num=raw['numeric']
    rows=num['rows']
    quality=SC.version_quality(rows)
    changed=raw['environment']['changed']
    ranked=rankings(num)
    first=ranked[0]['model'] if ranked else None
    gap=round(ranked[0]['score']-ranked[1]['score'],6) if len(ranked)>1 else None
    single=Counter(d['winner'] for d in rows if d.get('winner'))
    review=dict(num['review'])
    know=knowledge_view(raw)
    if know:
        matches=know.get('matches') or [0,0]
        review['knowledge']=dict(know,opposes=know['count']>=2 and matches[1]>=matches[0]+2)
    if not all(s['canSupportVersion'] for s in items):
        quality=quality or '来源、独立性或样本质量不满足正式条件'
    if raw.get('referenceChanged'):
        quality='采样期间参考或评分器已变更'
    review.update(V.summarize(review,quality,changed))
    facts=_facts(review,num,quality,changed)
    reasons=[]
    if review['status']=='outside' or facts['state']=='outside':
        reasons.append('绝对距离超出参考范围')
    if first and len(rows)==3 and plan['design']['numbers']==3 and not quality:
        # Even a three-answer screen must pass an absolute fit check. A high
        # relative weight can occur far from *every* known population.
        if (not review['pair'] or not all(review['batches'])
                or any(r['groups']<V.MIN_GROUPS or r['looWins']<V.MIN_LOO*r['groups']
                       or r['gapFloor']<=0 for r in review['references'])
                or not V._votes(review)[first]):
            reasons.append('本批与留组参考的绝对距离或分离度不足')
    if first and gap is not None and gap<V.MIN_MARGIN:
        reasons.append('前两名分差不足')
    strict=plan['design'].get('strictScreen')
    if strict and first and quality and plan['design']['numbers']==3:
        reasons.append('本批来源、完整性或独立性不足，保留排名仅供观察')
    if first and (single[first]*2<len(rows) or strict and single[first]*2==len(rows)):
        reasons.append('单题首选未形成多数')
    if review['status']!='supported' and plan['design']['numbers']>=6:
        reasons.append(review['reason'])
    if len(rows)!=plan['design']['numbers']:
        reasons.append('数值采样未完成')
    if raw['environment']['responseConflict']:
        reasons.append('响应标识与请求型号有差异')
    if tokenizer.get('conflict'):
        reasons.append('稳定的词表计量与声明不符')
    disagreement=bool(distribution.get('eligible') and first and distribution.get('first')
                    and not E.same_model(distribution['first'],first) and distribution.get('clearGap'))
    if distribution.get('rejected'):
        reasons.append('短回答分布超出可用参考范围')
    if disagreement:
        reasons.append('短回答与数值首选存在分歧')
    if changed:
        reasons.append('部署、模板或响应标识变化')
    supported=bool(first and not reasons and plan['flags']['identity'] and review['status']=='supported'
                   and len(rows)>=6 and not quality)
    batch=bool(first and plan['flags']['identity'] and not reasons and len(rows)==3
               and (not strict or not quality) and len(items)==3 and all(s['canSupportIdentity'] for s in items))
    exact=ctx['alias']=='exact'
    if not supported:
        facts['identity']=None
    if (not plan['flags']['routing'] or quality or changed or raw['ledger']['stop'] or facts['state']=='outside'
            or raw['environment']['responseConflict'] or len(rows)!=plan['design']['numbers']):
        facts.update(eligible=False)
    if tokenizer.get('conflict') or distribution.get('rejected') or disagreement:
        # Keep the separate V2 observation. Do not accumulate an unresolved
        # environment or source as a new independent V3 checkpoint.
        facts.update(eligible=False,reason='词表或同设计行为分布存在分歧，暂不累计')
    if not facts['eligible'] and not facts['reason']:
        facts['reason']='不累计：未启用、环境变化或采样不完整'
    # Never call an alias an exact version. Advisory rankings are preserved on abstention.
    compatible=(first==ctx['model']) if supported and exact else None
    return dict(candidates=ranked,nearest=first or distribution.get('first'),gap=gap,
        family=SC.family(first or distribution.get('first')),singleVotes=dict(single),
        batchVotes=dict(V._votes(review)) if review['pair'] and all(review['batches']) else {},
        review=review,primary=first if supported else None,versionSupported=supported and exact and bool(compatible),
        compatible=compatible,batchCompatible=first==ctx['model'] if batch and exact else None,
        quality=quality if plan['design']['numbers'] else None,openSet=dict(rejected=bool(reasons),reasons=reasons,
        calibrated=False,label='当前参考库无法可靠解释该模型行为' if reasons and rows else
        '主要候选有支持' if supported else '未检测' if not rows and not distribution['enabled'] else '仅供观察')),facts


def distribution_view(raw):
    result=raw.get('distribution') or {}
    plan=raw['plan']
    n=plan['parts']['distribution']
    per=plan['design']['samplesPerCell']
    active=result.get('counts',{})
    valid=sum(active.values())
    hits=result.get('ranked',[])
    complete=bool(n and valid==n and len(active)*per==n and all(v==per for v in active.values()))
    duplicate_ids=repeated_attempts(raw)
    replayed=[r for r in result.get('records',()) if r['attemptId'] in duplicate_ids]
    replay=bool(replayed)
    if replay:
        active=dict(active)
        for record in replayed:
            if record.get('usable'):
                active[record['cell']]-=1
                valid-=1
        # Distances measured on previously consumed replies must not be used
        # as an independently obtained second opinion.
        hits=[]
    valid_source=bool(complete and not replay and result.get('uniqueRequests') and
                      plan['source']=='http' and not raw['environment']['changed'] and
                      not raw['environment']['responseConflict'] and not raw['referenceChanged']
                      and all(a.get('modelTag') and not a.get('terminalUnreported')
                              and not a.get('protocolMismatch') and a['status']=='ok'
                              for a in raw['ledger']['entries'] if a['section']=='distribution'))
    eligible=bool(valid_source and hits and plan['upstreamDistribution'] and result.get('cutoff') is not None
                  and not raw['ledger']['stop'])
    threshold=result['cutoff'] if eligible else None
    return dict(enabled=bool(n),valid=valid,planned=n,eligible=eligible,complete=complete and not replay,
        canEnroll=bool(valid_source and per>=5 and len(active)>=4 and not raw['ledger']['stop']
                       and not raw['errors'] and not raw['ledger']['retries']),
        replay=replay,threshold=threshold,
        rejected=bool(eligible and hits[0]['meanJsd']>threshold),first=hits[0]['model'] if hits else None,
        clearGap=bool(len(hits)>1 and hits[1]['meanJsd']-hits[0]['meanJsd']>=.08),
        calibrated=False,cellCounts=active,ranked=hits,mixture=None if replay else result.get('mixture'),
        note='同设计上游探索阈值；无独立校准' if eligible else '不套用异渠道、缺测或非独立样本阈值')


def tokenizer_view(raw):
    t=raw.get('tokenizer') or {}
    enabled=bool(raw['plan']['parts']['tokenizer'])
    classes=t.get('topClasses') or []
    top=classes[0] if classes else {}
    claim=(t.get('verdict') or {}).get('claim') or {}
    counts=t.get('repeatCounts') or []
    base=t.get('baselines') or []
    duplicate_ids=repeated_attempts(raw) if 'ledger' in raw else set()
    replay=any(a['section']=='tokenizer' and a['attemptId'] in duplicate_ids
               for a in raw.get('ledger',{}).get('entries',()))
    complete=bool(not replay and len(base)==3 and len(counts)==2 and all(len(c)==3 and all(c) for c in counts)
                  and all(base) and t.get('supported'))
    stable=bool(complete and len(set(base))==1 and all(len(set(c))==1 for c in counts))
    return dict(enabled=enabled,complete=complete,replay=replay,stable=stable if complete else None,
        nearest=top.get('id') if complete else None,
        measured=base,repeatCounts=counts,templateTokens=top.get('overhead'),shared=t.get('members',0)>1,
        members=t.get('members'),models=t.get('models'),classes=t.get('classes'),claim=claim.get('status') if stable else None,
        conflict=bool(stable and claim.get('status') in ('mismatch','conflict','inconsistent','different')),
        note='等价类与额外输入开销是辅助证据，不能定位版本。')
