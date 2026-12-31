"""Fail-closed admission for external knowledge contrasts."""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from itertools import combinations
import json
import math
import re
from datetime import date
import statistics

import fingerprint_evidence as E
import six_checks as SC
import version_verifier as V

KNOWLEDGE_FORMAT='bench-knowledge-1'
MIN_CONTRAST=2
SPLITS=('enrollment','calibration','blind')


def index(ref):
    return {(d,q):v for d,items in (ref or {}).get('groups',{}).items() for q,v in items}


@lru_cache(maxsize=3)
def coverage(ids, kbf_hash):
    lookup={m:SC.find_reference(m) for m in ids}
    questions={m:index(r) for m,r in lookup.items()}
    result=[]
    for a,b in combinations(ids,2):
        common=questions[a].keys() & questions[b].keys()
        differences=V.contrast((a,b), lookup.get)
        result.append(dict(left=a,right=b,leftReference=bool(lookup[a]),rightReference=bool(lookup[b]),
            common=len(common),distinct=len(differences),minimum=MIN_CONTRAST,
            meetsCount=len(differences)>=MIN_CONTRAST,orderValidated=False,stable=None,
            environmentVerified=False,eligible=False,questionDigest=E.digest(differences)))
    return result


def tolerance(domain,v):
    return max(1e-10,abs(v))*.05 if domain in ('astronomy','chinese_geography') else .5


def validate_knowledge(doc, *, target_id=None, protocol=None):
    """External paired records only. Gate both fit and two disjoint validation splits.

    A digest identifies a *reviewed file*, not a third-party attestation.
    Calibration/holdout examples can veto a question but never fit its value.
    """
    if doc.get('schema')!=KNOWLEDGE_FORMAT or not doc.get('license') or not doc.get('attribution'):
        raise ValueError('缺少知识库许可、署名或版本')
    if not doc.get('environment') or doc.get('protocol') not in ('openai','responses','anthropic','gemini'):
        raise ValueError('知识参考环境缺失')
    if protocol and doc['protocol']!=protocol:
        raise ValueError('知识参考协议不同')
    seen=set()
    by_group={}
    data=defaultdict(lambda:defaultdict(list))
    for item in doc['records']:
        mid,source,split=item['model'],item['source'],item['split']
        domain,q=item['domain'],item['question']
        group=item['group']
        if (not mid or not source or source==target_id or split not in SPLITS or not group or
                domain not in SC.DOMAINS or not isinstance(q,str) or not 1<=len(q)<=160 or
                '\n' in q or '\r' in q or not E.public_name(q) or not item.get('date')
                or item.get('origin')!='independent' or item.get('protocol')!=doc['protocol']
                or item.get('environment')!=doc['environment']):
            raise ValueError('知识样本来源、题目或采样条件不符')
        if not (isinstance(source,str) and re.fullmatch('[a-f0-9]{64}',source) and
                isinstance(mid,str) and E.public_name(mid) and isinstance(group,str) and E.public_name(group)):
            raise ValueError('渠道必须为隔离摘要，型号与组号须为公开标识')
        date.fromisoformat(item['date'])
        event=item['sampleId']
        if (not isinstance(event,str) or not event or event in seen
                or by_group.setdefault((source,group),split)!=split):
            raise ValueError('样本重复或分组泄漏')
        seen.add(event)
        value=item.get('value')
        if type(value) not in (int,float) or not math.isfinite(value) or abs(value)>=1e16:
            raise ValueError('知识参考值无效')
        if item['order'] not in ('forward','reverse'):
            raise ValueError('缺少顺序对照')
        data[mid,domain,q][split].append((source,group,item['order'],value))
    refs={}
    for (mid,domain,q),split in data.items():
        fit=split['enrollment']
        if not fit:
            continue
        center=statistics.median(v for _,_,_,v in fit)
        valid=True
        for partition in SPLITS:
            rows=split[partition]
            if (len({(a,b) for a,b,_,_ in rows})<3 or len({o for _,_,o,_ in rows})<2 or
                    not all(abs(v-center)<=tolerance(domain,center) for _,_,_,v in rows)):
                valid=False
        if valid:
            refs.setdefault(mid,dict(groups=defaultdict(list)))['groups'][domain].append([q,center])
    if not any(len(V.contrast(pair,refs.get))>=MIN_CONTRAST for pair in combinations(refs,2)):
        raise ValueError('没有满足独立性、稳定性与顺序要求的两道差异题')
    return refs


def knowledge(owner, channel_id, protocol):
    """No remote imports, automatic downloads, generated answers or user-supplied paths."""
    path=E.store_path(owner).with_name('reviewed-knowledge.json')
    if not path.is_file():
        return {},None,'内置成对知识参考不足，已跳过付费请求'
    try:
        if path.stat().st_size>16_000_000:
            raise ValueError
        doc=json.loads(path.read_text(encoding='utf-8-sig'))
        if doc.get('reviewedDigest')!=E.digest(doc.get('bank')) or doc.get('targetId')!=channel_id:
            raise ValueError
        refs=validate_knowledge(doc['bank'],target_id=channel_id,protocol=protocol)
        return refs,doc['reviewedDigest'],'仅当盲选候选对有至少两道稳定差异题时执行'
    except (ValueError,TypeError,KeyError,OSError,AttributeError,ArithmeticError,RecursionError):
        return {},None,'外部知识参考未通过当前环境准入，不派发'
