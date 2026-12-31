"""Reference inventory and fail-closed admission for external knowledge contrasts."""
from __future__ import annotations

from collections import Counter
import statistics
import threading

from dubias_kernel._rerank import _unpack
import fingerprint_evidence as E
from fingerprint_knowledge import (
    KNOWLEDGE_FORMAT, MIN_CONTRAST, SPLITS, coverage, index, knowledge, tolerance, validate_knowledge,
)
import model_profiles as MP
import six_checks as SC
import version_verifier as V

_INVENTORY_LOCK = threading.Lock()
_INVENTORY_CACHE: tuple[tuple, dict] | None = None


def _overrides_stamp(owner=None):
    p = MP.overrides_path_for(owner) if owner is not None else MP._default_overrides_path()
    if p is None:
        return None
    try:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _base_inventory(owner):
    global _INVENTORY_CACHE
    detector=owner.dubias
    art=detector._ensure_loaded()
    has_kernel=detector._ensure_kernel() is not None
    det_hash=SC.ref_hash(detector.detector_path)
    kbf_hash=SC.ref_hash(SC.KBF)
    prof_hash=SC.ref_hash(MP.PROFILES_PATH)
    ov_path=MP.overrides_path_for(owner)
    cache_key=(det_hash,id(art),art.get('base_sha256'),kbf_hash,prof_hash,has_kernel,
               _overrides_stamp(owner),id(owner.pamela),len(owner.pamela.get('models') or {}),
               id(owner.tokenizer_raw),len(owner.tok_bank.classes))
    with _INVENTORY_LOCK:
        if _INVENTORY_CACHE is not None and _INVENTORY_CACHE[0]==cache_key:
            return _INVENTORY_CACHE[1]
    ids=tuple(art['model_ids'])
    grid=coverage(ids,kbf_hash)
    counts=Counter(m for row in grid if row['distinct'] for m in (row['left'],row['right']))
    ov_map=MP.load_user_overrides(ov_path)
    records=[]
    for i,mid in enumerate(ids):
        profile=MP.resolve_profile(mid,overrides=ov_map)
        refs=art.get('rerank') or []
        sequences=_unpack(refs[i]) if i<len(refs) else []
        n=len(sequences)
        shaped=sum(292<=len(s)<=332 for s in sequences)
        complete=sum(all(292<=len(s)<=332 for s in sequences[j:j+3]) for j in range(0,n,3))
        ready=n>=3*V.MIN_GROUPS and has_kernel
        records.append(dict(model=mid,source='Dubias',date=str(art.get('bank_built_at',''))[:10],
            version=art['schema'],groups=n//3,valid=shaped,rawSamples=n,lengthGroups=complete,
            qualification='仅核对长度，不代表原始请求无异常',validated=False,protocols=['openai','responses','anthropic','gemini'],
            exact='experimental' if ready and E.exact_claim(mid,mid) else 'unavailable',routing='experimental' if ready else 'unavailable',
            checks=['numeric',*(profile.get('recommendedProbes') or [])] if profile['matched'] else ['numeric'],
            knowledgeQuestions=len(index(SC.find_reference(mid))),contrastPairs=counts[mid],
            approvedPairs=0,grade='B' if ready else 'C'))
    for mid, cells in owner.pamela['models'].items():
        records.append(dict(model=mid,source='Pamela',date=owner.pamela['generatedAt'][:10],
            version=owner.pamela['id'],groups=len(cells),valid=sum(sum(c['counts'].values()) for c in cells.values()),
            validated=False,protocols=['openai'],exact='unavailable',routing='experimental',checks=['distribution'],
            knowledgeQuestions=len(index(SC.find_reference(mid))),contrastPairs=None,approvedPairs=0,grade='B'))
    base=dict(records=tuple(records),independentlyValidated=0,numeric=len(ids),behavioral=len(owner.pamela['models']),
        tokenizerModels=owner.tokenizer_raw['source']['candidates'],tokenizerClasses=len(owner.tok_bank.classes),
        knowledge=dict(models=len(SC.knowledge_bank()),pairs=len(grid),histogram=dict(Counter(r['distinct'] for r in grid)),
                       usable=sum(r['eligible'] for r in grid),digest=kbf_hash),
        reference=det_hash,policy='协议表示可采集，不代表同条件校准。B 公开参考，C 仅排名，L 本机，U 待核。')
    with _INVENTORY_LOCK:
        _INVENTORY_CACHE=(cache_key,base)
    return base


def inventory(owner):
    base=_base_inventory(owner)
    records=[dict(r) for r in base['records']]
    for mid,item in list(owner.custom_models.items()):
        records.append(dict(model=E.public_name(mid,default='本机条目'),source='演示' if item.get('simulated') else '本机',
            label=E.public_name(item.get('label'),default='本机条目'),removable=bool(E.public_name(mid)),
            date=str(item.get('enrolledAt',''))[:10],version='local',groups=len(item.get('cells',{})),
            valid=sum(sum(x.get('counts',{}).values()) for x in item.get('cells',{}).values()),
            validated=False,protocols=[],exact='unavailable',routing='unavailable',checks=['distribution'],
            knowledgeQuestions=None,contrastPairs=None,approvedPairs=0,grade='L' if item.get('channelId') else 'U'))
    return dict(base,records=records,knowledge=dict(base['knowledge'],histogram=dict(base['knowledge']['histogram'])))


def _word_reference(owner,payload):
    """Fetch a sealed local report, never a caller's copy, raw words or label."""
    import fingerprint_history as H
    import fingerprint_plan as P
    import fingerprint_verify as FV

    doc=H.load(owner,payload['id'])
    if payload.get('sha256')!=doc['sha256']:
        raise ValueError('报告摘要不匹配')
    raw=doc['evidence']
    ctx=doc['result']['context']
    if (ctx['source']!='http' or not doc['result']['distribution'].get('canEnroll')
            or ctx['reference']!=P.reference_hash(owner) or ctx['scorer']!=P.scorer_hash()):
        raise ValueError('不完整、演示、冲突或异版本数据不作为本机参考')
    FV.verify(doc)
    dist=raw['distribution']
    wires={a.get('wireTag','') for a in raw['ledger']['entries'] if a['section']=='distribution'}
    if len(wires)!=1:
        raise ValueError('传输格式有变化，不能自收录')
    counts={cell:Counter() for cell in dist['counts']}
    for x in dist['records']:
        if x['usable']:
            counts[x['cell']][x['scoredDigest']]+=1
    cells={name:dict(n=sum(c.values()),counts=dict(c)) for name,c in counts.items()}
    return dict(kind='service-local-1',sourceRunId=raw['id'],objectId=ctx['objectId'],channelId=ctx['channelId'],
                wireTag=wires.pop(),label=ctx['claimedModel'],vendor='local',mode='http',simulated=False,
                sourceDigest=doc['sha256'],referenceOnly=True,cells=cells)


def enroll_local(owner,payload):
    """L-grade historical observation only. Never enters the public candidate pool."""
    from datetime import datetime
    if payload.get('confirm') is not True:
        raise ValueError('请明确确认自收录')
    entry=_word_reference(owner,payload)
    mid='local/'+entry['sourceRunId']
    with owner._lock:
        if mid in owner.custom_models or mid in owner.pamela['models']:
            raise ValueError('已收录，未覆盖原记录')
        entry.update(id=mid,enrolledAt=datetime.now().astimezone().isoformat())
        owner.custom_models[mid]=entry
        try:
            owner._save_custom_bank()
        except Exception:
            owner.custom_models.pop(mid,None)
            raise
    return dict(id=mid,grade='L',independent=False)


def compare_local(owner,payload):
    """Compare only matched environments, excluding the source run itself.
    Re-read each reference from its original sealed evidence (not mutable JSON).
    """
    import model_identifier as MI
    current=_word_reference(owner,payload)
    fields=('kind','channelId','objectId','wireTag')
    with owner._lock:
        refs=[(mid,x) for mid,x in owner.custom_models.items()
              if all(x.get(k)==current[k] for k in fields) and x.get('sourceRunId')!=current['sourceRunId']]
    matches=[]
    skipped=0
    for mid,entry in refs:
        try:
            source=_word_reference(owner,dict(id=entry['sourceRunId'],sha256=entry['sourceDigest']))
            if any(entry.get(k)!=v for k,v in source.items()) or mid!='local/'+source['sourceRunId']:
                raise ValueError('本机参考无效')
            scores={k:MI.pamela_jsd(v['counts'],source['cells'][k]['counts']) for k,v in current['cells'].items()}
            matches.append(dict(id=mid,meanJsd=round(statistics.mean(scores.values()),6),
                                cells=len(scores),source=source['sourceRunId']))
        except (ValueError,TypeError,KeyError):
            skipped+=1
    return dict(matches=sorted(matches,key=lambda v:(v['meanJsd'],v['id'])),skipped=skipped,
                note='仅比较同一环境中的其他本机观察，不纳入公开盲排、版本支持或混用报警。')
