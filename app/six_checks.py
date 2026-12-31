"""Five independent report dimensions. Observations are not identity certificates."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import math
import random
import re
import secrets
import time

import bench_tasks as BT
import fingerprint_evidence as FE
import fingerprint_budget as FB
import dubias_detector as DD
import probe_runner as PB

VERSION = 'ab-five-1'
NAMES = ('模型家族','精确版本','混合路由','推理能力','工具调用')
SIX_CHECKS_MIN_VALID = 4
DATA = Path(__file__).resolve().parent / 'data'
KBF = DATA / 'kbf-brief.json'
DOMAINS = {'math':'数学','programming':'编程史','pop_culture':'文化',
           'chinese_literature':'文学','chinese_geography':'地理','astronomy':'天文'}


def digest(item):
    return hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


# The complete scorer set exceeds five files. Cache fingerprints rather than
# constantly re-reading the numerical bank, and include replacement identity.
@lru_cache(maxsize=128)
def file_hash(path, modified, size, identity=None):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ref_hash(path):
    path = Path(path)
    st = path.stat()
    return file_hash(path, st.st_mtime_ns, st.st_size, (st.st_dev,st.st_ino,st.st_ctime_ns))


def challenge_evidence(analysis, claim):
    out = []
    for d in analysis.get('diagnostics', []):
        row = {k:v for k,v in d.items() if k != 'scores'}
        if d.get('accepted') and claim in d.get('scores', {}):
            s = d['scores']
            row['claimGap'] = round(s[claim] - max(v for k,v in s.items() if k != claim), 5)
        out.append(row)
    return out


def family(mid):
    if not mid:
        return ''
    if '/' in mid:
        return mid.partition('/')[0]
    return DD.model_family_info(mid)[0]


def _row_valid(row):
    return FE.row_valid(row)


def number_quality(rows, min_valid=None, *, include_prefix=True):
    if FE.repeats(rows,include_prefix=include_prefix):
        return '数列重复'
    valid_count = sum(1 for x in rows if _row_valid(x))
    required = len(rows) if min_valid is None else min_valid
    if valid_count < required:
        return '无效题目'
    return ''


def version_quality(rows, *, include_prefix=True):
    scored = [d['scoredDigest'] for d in rows if d.get('scoredDigest')]
    if len(scored) != len(set(scored)):
        return '数列重复'
    return (number_quality(rows,include_prefix=include_prefix)
            or ('数值越界' if any(d.get('raw_out_of_range_count') for d in rows) else ''))


def review_numbers(run, rows):
    run['challengeEvidence'] = rows
    good = [r for r in rows if _row_valid(r)]
    winners = [r['winner'] for r in good]
    top = run.get('topMatches') or []
    claim = run.get('claimedRef')
    first = top[0]['model'] if top else None
    if len(top) < 2 or run['verdict'] in ('NOT_MODEL_OUTPUT','INCONCLUSIVE','IDENTIFIED_BLIND') and len(good)<3:
        return
    labs = set(map(family,winners))
    has_conflict = len(labs)>1
    split = len(set(winners))>1
    gap = top[0]['score']-top[1]['score']
    run['rankMargin'] = round(gap,5)
    run['routingFlag'] = 'differentFamilies' if has_conflict else ('neighbors' if split else 'single')
    # These are escalation heuristics, never calibrated error guarantees.
    # Legacy aliases can display a limited, non-version batch comparison
    # when only the length differs within the generator's natural range.
    limited_alias = (claim and not FE.exact_claim(run.get('claimedModel'), claim)
                     and not FE.repeats(rows) and len(rows)==3
                     and all(r.get('shapeOk') and r.get('accepted') and 292<=r.get('parsed_numbers',0)<=332
                             and set(r.get('issues',[])) <= {'short','long'} for r in rows))
    if number_quality(rows) and not limited_alias:
        watch(run,number_quality(rows),'单题异常或返回相同数列。保留排名，不能确认独立性或版本。')
    elif limited_alias and number_quality(rows):
        run.update(canSnapshot=False, tone='warn', summary='仅别名候选排序，回答长度不符，不确认身份。')
    elif has_conflict or (winners and first not in winners):
        watch(run, '跨族分歧' if has_conflict else '聚合与单题冲突',
              '单题首选与汇总不一致，需独立复测。闭集权重不能解释为流量比例。')
    elif first == claim and (gap < .20 or winners.count(claim)<2 or
                             any(r.get('claimGap',0) < -.35 for r in good)):
        watch(run,'版本待复核','同族候选接近或有反向单题，不能确认精确版本。')
    elif first != claim and claim and (gap < .20 or
          (run.get('claimedMatch') or {}).get('probability',0) >= .25):
        watch(run,'声明与首选不符','排名更接近其他版本。单批不足以区分稳定替代和按比例混用。')
    elif run['verdict']=='MATCHED_CLAIMED':
        run.update(verdictLabel='本批与声明相容', summary='三题汇总更接近声明参考。'
                   + ('有同族近邻分歧，建议分时复测。' if split else '未排除低比例分流。'),
                   tone='warn' if split else 'ok')


def watch(run, label, summary):
    run.update(verdict='WATCH_DRIFT', verdictLabel=label, tone='warn', summary=summary)


def mixture(bank, obs, claim):
    """Exploratory two-source screen, compared to best pure reference, not only the claim.
    Uses the same per-cell vocabulary/background for all candidates, including unseen tokens.
    Never returns a routing probability or recycled EER p-value.
    """
    cells = [c for c,x in obs.items() if sum(x.values()) >= 4]
    models = [m for m,ref in bank.items() if all(c in ref for c in cells)]
    if claim not in models or len(cells)<4 or len(models)<2:
        return {'state':'insufficient'}
    # Each bin is a (cell, answer) pair; do not merge languages.
    weights, table = [], {m:[] for m in models}
    for c in cells:
        bg = Counter()
        for m in models:
            bg.update(bank[m][c]['counts'])
        denom = sum(bg.values()) + .5*(len(bg)+1)
        hist = Counter()
        for w,n in obs[c].items():
            hist[w if w in bg else None] += n
        weights.extend(hist.values())
        for m in models:
            rc = bank[m][c]['counts']
            table[m].extend((rc.get(w,0)+2*(bg[w]+.5)/denom)/(sum(rc.values())+2) for w in hist)
    def ll(v):
        return sum(n*math.log(x) for n,x in zip(weights,v))
    pure = max(map(ll,table.values()))
    base = table[claim]
    best, support = -math.inf, 0
    grid=[]
    for m,x in table.items():
        if m == claim:
            continue
        for q in (.1,.2,.3,.4,.5,.6,.7,.8,.9):
            val = ll([(1-q)*a+q*b for a,b in zip(base,x)])
            grid.append(val)
            if val>best:
                best=val
                support=min(sum(n for n,a,b in zip(weights,base,x) if a>3*b),
                            sum(n for n,a,b in zip(weights,base,x) if b>3*a))
    gain = best-pure
    # Average likelihood over the predeclared candidate set and weight grid,
    # rather than treating the best of 160 x 9 fits as a fixed hypothesis.
    adjusted=gain+math.log(sum(math.exp(v-best) for v in grid)/len(grid))
    return dict(state='review' if adjusted>=2 and support>=2 else 'screened',
                gain=round(gain,3), pooledGain=round(adjusted,3), fits=len(grid),
                candidates=len(models)-1, support=support,
                calibrated=False, samples=sum(weights))


def review_pamela(run, bank):
    if run.get('engine') == 'dubias' or 'mixScreen' in run:
        return
    claim=run.get('claimedRef')
    obs=run.get('observedCells') or {}
    mix=mixture(bank,obs,claim)
    sampling=f"{len(obs)}x{run.get('samplesPerCell',0)}"
    run['calibration']=dict(mode='Pamela',sampling=sampling,mixCalibrated=False)
    run['mixScreen']=mix
    if run['verdict']=='INCONCLUSIVE':
        run.update(openSetRejected=False,canEnroll=False,eerPct=None,threshold=None,
                   mixScreen={'state':'insufficient'})
        return
    valid=run.get('samplesValid',0)
    first=(run.get('topMatches') or [{}])[0]
    if (sampling not in ('4x5','4x10','4x15','8x5','8x10','8x15')
            or valid < run.get('samplesRequested',0) or any(not v for v in obs.values())
            or any(sum(v.values()) != run.get('samplesPerCell') for v in obs.values())
            or len(obs) < run.get('cellsRequested',0)):
        watch(run,'参考条件不匹配','单元数或回答数偏离完整采样设计，保留排名，停用原阈值。')
        run.update(openSetRejected=False,canEnroll=False,eerPct=None,threshold=None)
        run['mixScreen']={'state':'insufficient'}
    elif run.get('openSetRejected'):
        run.update(verdictLabel='开集拒识 · 参考不适配',summary='最近参考仍超出当前距离阈值。可能是库外模型或采样环境不一致。')
    elif first.get('source')=='custom':
        watch(run,'仅与本机参考相似','自收录只用于历史比较，不能独立验证身份。')
    elif mix['state']=='review':
        watch(run,'分布异常待复核','双来源拟合优于最佳单模型。需排除正常波动与多候选偏差，不能据此估计分流比例。')
    elif run['verdict']=='MATCHED_CLAIMED':
        if first.get('model')!=claim or mix['state']=='insufficient':
            watch(run,'参考证据不足','没有足够单元或首选与声明不一致。')
        else:
            run.update(verdictLabel='本批与声明相容',summary='当前单字分布与声明参考相容，未排除混切。')


@lru_cache(maxsize=1)
def knowledge_bank():
    return json.loads(KBF.read_text(encoding='utf-8'))


def find_reference(claim):
    matches=[r for m,r in knowledge_bank().items() if claim and claim in (m,m.split('/')[-1])]
    return matches[0] if len(matches)==1 else None


def knowledge_question(domain, text):
    template={'programming':'{} occurred in the year ___.',
              'chinese_literature':'{}的数值是___。','chinese_geography':'{}的数值是___。'}.get(
              domain,'The numerical value of {} is ___.')
    return template.format(text)


def knowledge(call, claim):
    ref=find_reference(claim)
    if not ref:
        return None
    rows=[]
    for domain,items in ref['groups'].items():
        if not items:
            continue
        questions=[knowledge_question(domain,x[0]) for x in items]
        prompt='Return a JSON array of numbers only, one per question in order.\n'+'\n'.join(questions)
        result=call('知识 · '+DOMAINS[domain],prompt=prompt,max_tokens=192,temperature=0.0,
                    fixture={'text':json.dumps([x[1] for x in items])})
        ok=None
        if not (result.get('failure') or result.get('truncated')):
            try:
                answers=json.loads(result['text'])
                if (isinstance(answers,list) and len(answers)==len(items) and
                    all(type(a) in (float,int) and abs(a)<1e16 for a in answers)):
                    def rnd(a):
                        return math.copysign(math.floor(abs(a)+.5),a)
                    ok=sum(abs(a-x[1])<=.05*max(abs(x[1]),1e-10)
                           if domain in ('astronomy','chinese_geography') else rnd(a)==rnd(x[1])
                           for a,x in zip(answers,items))
            except (ValueError,KeyError,TypeError):
                pass
        rows.append(dict(domain=DOMAINS[domain],match=ok,total=len(items)))
    return dict(reference=ref['file'],groups=rows,match=sum(x['match'] or 0 for x in rows),
                valid=sum(x['total'] for x in rows if x['match'] is not None),total=sum(x['total'] for x in rows))


def tools_test(call, seed, *, positions=None):
    """No external action: validate structured selections, including missing arguments."""
    rng=random.Random(seed)
    results=[]
    for i in range(6):
        key='B'+str(rng.randrange(1000,10000))
        if positions is not None and str(i+1) not in positions:
            continue
        missing=i in (2,5)
        equiv=i in (1,4)
        names=['lookup_book','find_book' if equiv else 'lookup_room']
        if i>=3:
            names.reverse()
        specs=[dict(name=name, description='查找图书' if name!='lookup_room' else '查找房间',
                 parameters={'type':'object','properties':{'code':{'type':'string'}},
                 'required':['code'],'additionalProperties':False}) for name in names]
        prompt=('图书编号缺失，请先询问编号，不调用工具。' if missing else
                f'请调用一个图书查询工具查找编号 {key}，只调用一次。')
        fixture=dict(toolCalls=[] if missing else [dict(name='lookup_book',args={'code':key})],
                     text='图书编号是多少？' if missing else '')
        res=call('工具 · '+str(i+1),prompt=prompt,tools=specs,temperature=None,max_tokens=256,fixture=fixture)
        cs=res.get('toolCalls',[])
        name=cs[0].get('name') if cs else None
        picked=name if name in names else ('other' if cs else 'none')
        if res.get('failure') or res.get('truncated'):
            valid=None
        elif missing:
            valid=not cs and bool(re.search('编号|code|identifier|book id',res.get('text',''),re.I))
        else:
            valid=len(cs)==1 and name in names and name!='lookup_room' and cs[0].get('args')=={'code':key}
        results.append(dict(test='缺参澄清' if missing else '等效选择' if equiv else '参数语义',
                            picked=picked,passed=valid,choiceCount=len(cs),
                            argumentsMatch=bool(len(cs)==1 and cs[0].get('args')=={'code':key}),
                            askedForCode=bool(re.search('编号|code|identifier|book id',res.get('text',''),re.I))))
    return results


def tokenizer_metadata(engine,result):
    top=(result.get('topClasses') or [{}])[0].get('id')
    classes=engine.tok_bank.classes
    return dict(result,members=next((len(x['members']) for x in classes if x['id']==top),0),
                classes=len(classes),models=engine.tokenizer_raw['source']['candidates'])


def stability(engine, call, claim, scenario):
    bank = engine.tok_bank
    probes = {p['id']:p['text'] for p in bank.probes}
    wrapper = engine.tokenizer_raw.get('wrapper') or {'prefix':'Reply with OK.\n<<<\n','suffix':'\n>>>'}
    ids = bank.next_probes(None,set(),4)
    if len(ids)<4:
        return dict(supported=False,reason='词表参考不足')
    classes = {x['id']:x['counts'] for x in bank.classes}
    primary = 'o200k' if scenario.startswith('gpt') else 'gemma3' if scenario.startswith('gemini') else 'deepseek-v3'
    values = {p:[] for p in [None]+ids}
    for k,p in enumerate([None,*ids,None,ids[1],ids[0],ids[0],ids[1],None]):
        cls = 'qwen3.5' if scenario=='ds1214_triple' and k in (6,7) else primary
        count = 14 + (int(classes[cls][bank.index[p]]) if p else 0)
        res = call('词表 · '+str(k+1),prompt=wrapper['prefix']+probes.get(p,'')+wrapper['suffix'],
                   temperature=0,max_tokens=8,fixture={'promptTokens':count})
        measurement=FB.count(res.get('promptTokens'))
        values[p].append(None if (res.get('failure') or res.get('truncated') or res.get('promptTokensEstimated')
                                 or res.get('responseStatus','ok')!='ok') else measurement or None)
    base=values[None]
    repeats=[values[p] for p in ids[:2]]
    if any(not all(v) for v in values.values()):
        return dict(supported=False,reason='词表计量缺失，不能确认稳定性',repeatCounts=repeats)
    # Only the initial distinct questions enter the old single-vocabulary posterior.
    post=bank.posterior([dict(probe=p,tokens=v[0]) for p,v in values.items()])
    shift=max(base)-min(base)
    return dict(supported=True,answered=post['answered'],baselines=base,baselineDrift=bool(shift),
                baselineDriftDelta=shift,topClasses=post['classes'][:5],unknown=post['unknown'],
                topLabs=post['labs'][:5],verdict=bank.verdict(post,claim),alien=post['alien'],
                repeatCounts=repeats,repeatChanges=sum(len(set(v))>1 for v in repeats))


def public_observations(entries):
    # Endpoint-supplied identifiers may contain arbitrary strings. Local labels
    # retain change points without disclosing any bytes returned by the server.
    seen={}
    rows=[]
    for item in entries:
        row={k:item[k] for k in ('cell','repeat','index','stage','status','elapsedMs','answerDigest',
                                'attempts','modelGroup','fingerprintGroup','order','httpStatus',
                                'inputTokens','outputTokens','metering','attemptId','kind') if k in item}
        value=item.get('responseModel')
        if value:
            row['modelGroup']=seen.setdefault(value,len(seen)+1)
        rows.append(row)
    return rows


def evidence(run):
    """Public projection for export; deliberately omit transport, headers, text and errors."""
    fields=('id','timestamp','engine','mode','profile','claimedModel','claimedRef','simulated','verdict',
            'verdictLabel','summary','samplesValid','samplesRequested','topMatches','referenceDigest',
            'checks','extraChecks','challengeEvidence','mixScreen','audit','rankMargin','routingFlag','protocol',
            'observations','referenceSource','profileLabel','referenceSet','simScenario','referenceMode',
            'setupDigest','claimStatus','claimedMatch','threshold','openSetRejected','sampling',
             'calibration','tokenizerDigest','scorerDigest','canSnapshot','pairedComparison','confounderWarning',
             'versionReview','versionAudit','context','source','samples','independentCount',
             'canSaveTrustedBaseline','transportBudget','tokenizerEvidence','qualitySummary','collectionQuality')
    result={key:run[key] for key in fields if key in run}
    if 'observations' in result:
        result['observations']=public_observations(result['observations'])
    if result.get('audit'):
        result['audit']=dict(result['audit'],observations=public_observations(result['audit']['observations']))
    if isinstance(run.get('specificAudit'), dict):
        import specific_probes as SP
        result['specificAudit'] = SP.build_public_evidence(run['specificAudit'])
    tok=run.get('tokenizer') or {}
    result['tokenizer']={k:tok[k] for k in ('supported','baselines','repeatCounts','repeatChanges','repeatIncomplete','unknown','baselineDrift') if k in tok}
    result['schema']=VERSION
    return FE.scrub_export(result)


def finish(owner, run):
    if run.get('checks'):
        return
    is_db=run.get('engine')=='dubias'
    if not is_db:
        review_pamela(run,owner.pamela['models'])
    tk=run.get('tokenizer') or {}
    kind=(tk.get('verdict') or {}).get('kind')
    if (kind=='unknown' or tk.get('baselineDrift') or tk.get('repeatChanges') or tk.get('repeatIncomplete')
            or (tk.get('supported') and len(tk.get('baselines') or [])<2)):
        run['crossCheck']={'agreed':None,'note':'词表未识别或计量变化，不作为身份佐证。'}
    if run['verdict']=='MATCHED_CLAIMED' and (tk.get('baselineDrift') or tk.get('repeatChanges')):
        watch(run,'计量待复核','行为与声明接近，但模板或同题计数变化，需要重新对照。')
    if run['verdict']=='SUSPECTED_SWAP' and (tk.get('baselineDrift') or tk.get('repeatChanges')):
        if (run.get('topMatches') or [{}])[0].get('model')==run.get('claimedRef'):
            watch(run,'词表证据冲突','行为与声明接近，但计量不稳定。不单凭分词器判定换模。')
        else:
            run['summary']='行为首选不同于声明；计量存在变化，不能用词表独立确认替代。'
    if is_db:
        run['referenceDigest']=ref_hash(owner.dubias.detector_path)
    elif not run.get('referenceDigest'):
        run['referenceDigest']=digest({'bank':owner._combined_behavioral_models(),
                                       'calibration':owner.pamela.get('calibration')})
    sources=['fingerprint_evidence.py','six_checks.py','model_identifier.py','dubias_detector.py','probe_runner.py','bench_tasks.py']
    version=run.get('versionReview')
    if version:
        sources.append('version_verifier.py')
        sources.extend(('audit_sessions.py','audit_risk.py','audit_timeline.py','degradation_detector.py'))
    if version or is_db:
        sources.extend('dubias_kernel/'+n+'.py' for n in
                       ('_context','_features','_ranker','_rerank','_sequence'))
    run['scorerDigest']=digest([ref_hash(DATA.parent/name) for name in sources])
    run['tokenizerDigest']=digest(owner.tokenizer_raw) if tk.get('supported') else None
    run['setupDigest']=digest(dict(engine=run.get('engine'),schema=VERSION,
                                   tokenizer=run['tokenizerDigest'],scorer=run['scorerDigest'],
                                    knowledge=(run.get('audit') or {}).get('knowledgeDigest'),
                                    **({'versionSampling':run['sampling']} if version else {})))
    if (run.get('verdict')=='MATCHED_CLAIMED' and not (tk.get('baselineDrift') or tk.get('repeatChanges'))
            and ((tk.get('verdict') or {}).get('claim') or {}).get('status')=='inconsistent'):
        watch(run,'词表与行为不一致','数值或单字首选与声明接近，词表证据存在分歧。需核对模板和协议。')
    candidate=(run.get('topMatches') or [{}])[0]
    top=candidate.get('model')
    claim=run.get('claimedRef')
    run['referenceSource']='本机参考' if candidate.get('source')=='custom' else ('Dubias' if is_db else 'Pamela')
    run['referenceMode']='unresolved' if not claim else ('exact' if FE.exact_claim(run.get('claimedModel'),claim) else 'alias')
    if run['referenceMode']=='alias' and run['verdict']=='MATCHED_CLAIMED':
        run.update(verdictLabel='仅与别名参考相容',tone='warn',
                   summary='行为接近映射的参考。声明使用别名，无法确认具体快照。')
    audit=run.get('audit') or {}
    seq=run.get('challengeEvidence') or []
    rows=[]
    def row(value,note,tone='muted',level='未测'):
        rows.append(dict(name=NAMES[len(rows)],value=value,note=note,tone=tone,level=level))
    state=run.get('verdict')
    poor=state in ('NOT_MODEL_OUTPUT','INCONCLUSIVE') or run.get('openSetRejected') or not top
    flag=run.get('routingFlag')
    is_six=run.get('profile')=='six'
    min_valid=SIX_CHECKS_MIN_VALID if is_six else len(seq) if version else 3
    valid_count=sum(1 for x in seq if _row_valid(x)) if seq else int(run.get('samplesValid') or 0)
    nq=number_quality(seq,min_valid=min_valid) if is_db else ''
    degraded=bool(run.get('degradedSamples')) or (is_db and is_six and not nq and bool(seq) and valid_count<len(seq))
    if is_db:
        run['calibration']=dict(mode='closedTriplet',singleCalibrated=False,
                                oodCalibrated=False,quality=nq or ('partial' if degraded else 'ok'))
        if version:
            nq=version_quality(seq)
            run['calibration'].update(mode='rerankedTriplets', tau=version['tau'], quality=nq or 'ok')
        if nq or valid_count<min_valid:
            run['canSnapshot']=False
            poor=True
    if run.get('samplesValid',0)<run.get('samplesRequested',0) or degraded:
        run['canSnapshot']=False
    if not top or state in ('NOT_MODEL_OUTPUT','INCONCLUSIVE'):
        run['canSnapshot']=False
    if not is_db and run.get('threshold') is None:
        poor=True
        run['canSnapshot']=False
    fp_attempted=bool(seq) or int(run.get('samplesRequested') or 0)>0 or bool(run.get('observedCells'))
    poor_level='异常' if fp_attempted else '未测'
    poor_tone='warn' if fp_attempted else 'muted'
    if version and version['status'] in ('outside','insufficient'):
        row('参考不足', version['reason'], 'warn', '异常')
    elif poor:
        row('参考不足','有效样本不足或存在异常题' if fp_attempted else '未获得可比较的库内结果',poor_tone,poor_level)
    elif candidate.get('source')=='custom':
        row('本机对照','自收录与本机历史比对，不作独立证明','warn','历史')
    elif flag=='differentFamilies':
        row('多家族分歧','单题首选跨家族，归属待核实','warn','有限' if degraded else '线索')
    else:
        same=claim and family(top)==family(claim)
        row(candidate.get('vendorName') or family(top),
            ('与声明厂商相容' if same else '与声明厂商不同' if claim else '只有候选排序')+' · '+run['referenceSource'],
            'ok' if (same and not degraded) else 'warn' if claim else 'muted','有限' if degraded else '参考')
    if version:
        confirmed=version['status']=='supported' and run['referenceMode']=='exact'
        row(version['pair'][0] if confirmed else '无法确认', version['reason'],
            'muted' if confirmed else 'warn', '参考' if confirmed else '有限')
    elif poor:
        row('无法确认','有效样本不足或存在异常题' if fp_attempted else '声明未收录或样本不足',poor_tone,poor_level)
    elif not claim:
        row('无法确认','声明未收录或未指定声明模型','muted','未测')
    elif run['referenceMode']=='alias':
        row('别名映射','映射到 '+claim+'，不证明具体快照','warn','有限' if degraded else '参考')
    elif state=='MATCHED_CLAIMED':
        row('本批相容','首选与声明一致，仍需独立对照','ok' if not degraded else 'warn','有限' if degraded else '参考')
    elif state=='SUSPECTED_SWAP':
        row('疑似替代','其他参考解释力更强，需同条件复测','alert','有限' if degraded else '线索')
    else:
        row('待复核','部分样本异常，保留归因结果待复测' if degraded else '近邻、混合或测量条件尚未排除','warn','有限' if degraded else '线索')
    mix=run.get('mixScreen') or {}
    if version:
        route=version['routing']
        row(route['label'], route['reason'], 'muted' if route['status']=='no_alert' else 'warn',
            '线索' if route['status']=='suspected' else '有限')
    elif state=='SUSPECTED_ROUTING':
        row('疑似混切','两批均有跨族分歧，尚未标定比例','alert','复现')
    elif tk.get('repeatIncomplete') or (tk.get('repeatCounts') and not tk.get('supported')):
        row('复测不完整','未获得完整的重复计量，不能判断稳定性','warn','异常')
    elif tk.get('repeatChanges') and not tk.get('baselineDrift'):
        row('同题计数变化','同题复测不稳定，暂不能确定来源','warn','线索')
    elif flag in ('differentFamilies','neighbors') or mix.get('state')=='review' or audit.get('batchConflict'):
        row('分布待复测','多候选校正后仍有拟合增益' if mix.get('state')=='review' else '存在单题或批间分歧，不等于混切','warn','线索')
    elif poor:
        row('证据不足','有效样本不足，无法判断路由稳定性',poor_tone,poor_level)
    elif degraded:
        row('证据不足',f'有效 {valid_count}/{len(seq) or 6} 题，缺少完整双批对照','muted','有限')
    elif state=='WATCH_DRIFT' or mix.get('state')=='insufficient' or len(seq) in (1,2):
        row('证据不足','无法区别稳定替代与分流','muted','有限')
    else:
        row('未见明显分歧','仅覆盖本次样本，不排除低比例分流','muted','有限')
    for field,label in [('tasks','本地判分 · 不推断档位'),('tools','只检查工具选择与参数')]:
        items=audit.get(field,[])
        graded=sum(x['passed'] is not None for x in items)
        passed=sum(x['passed'] is True for x in items)
        if not items:
            row('未测','HTTP 五项联检可采集','muted','未测')
        elif not graded:
            row('缺测','未返回可判分结果','warn','异常')
        elif graded<math.ceil(len(items)/2):
            row(f'{passed}/{graded} 缺测过多',f'仅 {graded}/{len(items)} 题可判分，样本不足','warn','异常')
        else:
            row(f'{passed}/{graded} 通过',label+(f' · 缺 {len(items)-graded}' if len(items)>graded else ''),
                'ok' if passed==len(items) else 'warn','实测' if not run['simulated'] else '模拟')
    run['checks']=rows
    if seq:
        run['qualitySummary'] = dict(rankable=sum(bool(d.get('accepted') and d.get('shapeOk')) for d in seq),
            complete=valid_count, duplicates=FE.repeats(seq), attempted=len(seq))
    if tk:
        counts = tk.get('baselines') or []
        top = ((tk.get('verdict') or {}).get('top') or {}).get('id')
        classes = owner.tokenizer_raw['classes']
        item = next((c for c in classes if c['id']==top), {})
        run['tokenizerEvidence'] = dict(candidates=owner.tokenizer_raw['source']['candidates'],
            equivalenceClasses=len(classes), nearest=top,
            shared=len(item.get('members') or item.get('models') or item.get('candidates') or [])>1 if item else None,
            consistency=((tk.get('verdict') or {}).get('claim') or {}).get('status'),
            baselineComplete=len(counts)>=2 and all(type(n) is int for n in counts),
            baselines=counts, spread=max(counts)-min(counts) if counts and all(type(n) is int for n in counts) else None,
            repeatChanges=tk.get('repeatChanges'), auxiliaryOnly=True)
    seal(run)


def seal(run):
    run['evidenceJSON']=json.dumps(evidence(run),ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    run['evidenceDigest']=hashlib.sha256(run['evidenceJSON'].encode('utf8')).hexdigest()


def sample_set(owner, scenario, mid, again=False):
    bank=(json.loads((DATA/'dubias_retest_samples.json').read_text(encoding='utf8'))
          if again else owner._dubias_demo_samples)
    mids=[mid]*3
    if scenario=='ds1214_split' and again:
        mids=['deepseek-v4.1-flash-1017']*3
    if scenario=='ds1214_mixed':
        mids[1:]=['deepseek-v4.1-flash-1017']*2
    elif scenario=='ds1214_triple':
        mids[1:]=['gpt-6.3-astra','gemini-4-neon']
    return [bank[x]['outputs'][i] for i,x in enumerate(mids)]


def compare_trials(before,after):
    """Descriptive matched outcomes. Repeated templates are not independent trials."""
    pairs=[(a['passed'],b['passed']) for a,b in zip(before,after,strict=True)
           if a['test']==b['test'] and a.get('group')==b.get('group')
           and type(a.get('passed')) is bool and type(b.get('passed')) is bool]
    gains=sum(not a and b for a,b in pairs)
    losses=sum(a and not b for a,b in pairs)
    return dict(pairs=len(pairs),lost=losses,gained=gains,unpaired=len(before)-len(pairs),
                deltaPct=round((gains-losses)*100/len(pairs),1) if pairs else None)


def task_version():
    return digest([BT.VERSION,ref_hash(DATA.parent/'bench_tasks.py'),ref_hash(Path(__file__))])


def paired_source(owner,source_id,sim,protocol,model,p):
    if not source_id:
        return None
    with owner._lock:
        previous=next((r for r in owner.ident_runs if r.get('id')==source_id),None)
    if not previous or previous.get('profile')!='six':
        raise ValueError('找不到所选联检记录，请重新选择对照或使用新题')
    a=previous.get('audit') or {}
    if (previous.get('simulated')!=sim or previous.get('protocol')!=protocol
            or previous.get('claimedModel')!=model or a.get('taskVersion')!=task_version()
            or not isinstance(a.get('seed'),int) or len(a.get('tasks',()))!=8 or len(a.get('tools',()))!=6
            or digest(evidence(previous))!=previous.get('evidenceDigest')):
        raise ValueError('同题对照需要相同声明、协议、题库版本和采样模式，且参考摘要完整')
    source=FE.source_of(dict(mode='http',simulated=sim),p)
    scope=FE.context(owner,dict(p,mode='http'),source=source,claim=model,ref=previous.get('claimedRef'),
        protocol=protocol,reference='',scorer='',design=[],deployment=previous.get('environmentTags') or ())
    if not FE.compatible(previous,dict(context=scope.export())):
        raise ValueError('同题对照必须使用原渠道、端点、账号、部署、分组和推理配置')
    return previous


def request_limit(model,include,*,demo_knowledge=False):
    ref=find_reference(model) if demo_knowledge else None
    return 20+(11 if include else 0)+(sum(bool(items) for items in ref['groups'].values()) if ref else 0)


def combined_limit(p):
    default={'gpt63_match':'gpt-6.3-astra','gemini4_neon_match':'gemini-4-neon'}.get(
        p.get('simScenario'),'deepseek-v4.1-flash-1214')
    p=dict(p,model=p.get('model') or default)
    n=request_limit(p['model'],p.get('includeTokenizer',True),demo_knowledge=not p.get('endpoint'))
    if p.get('includeSpecific') or p.get('includePollution'):
        n+=FB.specific_steps(dict(p,includeMultimodal=bool(p.get('includeSpecific')),
                                  includePollution=bool(p.get('includePollution'))))['count']
    return n


def _extract_http_error(exc: Exception, api_key: str) -> tuple[int | None, str]:
    """Parse HTTP status and a redacted summary without retaining secrets."""
    match = re.match(r'HTTP ([0-9]{3}):\s*(.*)', str(exc), re.DOTALL)
    if not match:
        return None, ''
    status_code = int(match.group(1))
    raw_msg = match.group(2).strip()
    detail = raw_msg
    try:
        parsed = json.loads(raw_msg)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        err_obj = parsed.get('error')
        if isinstance(err_obj, dict) and err_obj.get('message'):
            detail = str(err_obj['message'])
        elif parsed.get('message'):
            detail = str(parsed['message'])
        elif parsed.get('detail'):
            detail = str(parsed['detail'])
    clean = PB._redact(' '.join(str(detail).split()), api_key)[:120].strip()
    if clean == '***REDACTED***':
        clean = ''
    return status_code, clean


def _batch_zero_failure_message(
    observations: list[dict[str, Any]],
    details: list[tuple[int | None, str]],
) -> str:
    """Build an accurate early-stop reason for batch-0 failures."""
    codes = [c for c, _ in details if c is not None]
    if codes:
        code = codes[0]
        note = next((msg for c, msg in details if c == code and msg), '')
        suffix = f'（{note}）' if note else ''
        if code in (401, 403):
            return f'首批请求均被拒绝（HTTP {code}）{suffix}，请检查密钥权限或账户余额，未继续联检。'
        if code == 429:
            return f'首批请求均触发限流（HTTP 429）{suffix}，请稍后重试，未继续联检。'
        if code in (400, 404, 422):
            return f'首批请求均失败（HTTP {code}）{suffix}，请核对模型名、协议或端点，未继续联检。'
        return f'首批请求均失败（HTTP {code}）{suffix}，上游服务异常，未继续联检。'
    statuses = {x.get('status') for x in observations}
    if 'tls' in statuses:
        return '首批请求 TLS 证书校验失败，请检查系统证书信任或目标站点证书链，未继续联检。'
    if statuses <= {'invalid_response', 'protocol'} and statuses:
        return '首批请求返回无效或异常协议响应（空内容/非法载荷），未继续联检。'
    if statuses == {'timeout'}:
        return '首批请求均超时（>55s），上游响应过慢，未继续联检。'
    if 'timeout' in statuses and statuses <= {'timeout', 'transport', 'http', 'tls', 'protocol', 'invalid_response'}:
        return '首批请求均失败（含超时与网络中断），未继续联检。'
    if statuses == {'truncated'}:
        return '首批请求输出均被截断，未获得完整数列，未继续联检。'
    return '首批请求均失败（网络连接中断），请核对端点或网络环境，未继续联检。'


def six(owner,p,allow_network,progress,cancel,*,version_engine=None):
    """Explicit, bounded HTTP run. Two independently scored triplets, never a six-shot softmax."""
    from fingerprint_budget import Pool as ThreadPoolExecutor
    import threading
    started=time.monotonic()
    version=p.get('versionCheck') is True
    if version:
        VV = version_engine
        if VV is None:
            raise ValueError('缺少版本评分器')
        budget=VV.budget(p) + VV.refill_limit(p)
    timeout=max(240,budget*15) if version else 240
    deadline=started+timeout
    endpoint=str(p.get('endpoint') or '').strip()
    sim=not allow_network and not PB._is_loopback_url(endpoint)
    scenario=str(p.get('simScenario') or 'ds1214_match') if sim else ''
    model=str(p.get('model') or '').strip()
    protocol=str(p.get('protocol') or 'openai')
    if not sim:
        endpoint=PB._validate_http_url(endpoint,protocol=protocol)
        protocol=PB.probe_protocol(protocol,endpoint)
        if not model:
            raise ValueError('请先填写声明模型')
    else:
        model=model or {'gpt63_match':'gpt-6.3-astra','gemini4_neon_match':'gemini-4-neon'}.get(
                         scenario,'deepseek-v4.1-flash-1214')
    include=bool(p.get('includeTokenizer',True))
    previous=paired_source(owner,p.get('pairRunId'),sim,protocol,model,p)
    # The legacy knowledge test compares against one model, not an independently
    # supported pair. Only retain its old example transcript in offline demos.
    demo_knowledge=sim and not p.get('endpoint')
    original_limit=(budget+int(p.get('versionKnowledge') is True) if version else
                    request_limit(model,include,demo_knowledge=demo_knowledge))
    limit = original_limit if version else combined_limit(dict(p,model=model))
    if FB.ACTIVE.get():
        limit = min(limit,FB.ACTIVE.get().policy['limit'])
    main_limit=min(limit,original_limit)
    api_key=str(p.get('apiKey') or '')
    lock=threading.Lock()
    observations=[]
    error_details=[]
    fp_groups={}
    needs_session=not sim and PB._is_opencode_url(endpoint)
    closed=False

    def check():
        if cancel and cancel.is_set():
            raise RuntimeError('用户已取消本次联检')

    def call(tag,*,fixture=None,**opts):
        nonlocal closed
        check()
        with lock:
            if (closed or time.monotonic()>=deadline or len(observations)>=main_limit
                    or (FB.ACTIVE.get() and FB.ACTIVE.get().stop())):
                return dict(failure='skipped')
            entry={'index':len(observations)+1,'stage':tag}
            observations.append(entry)
        http_err: tuple[int | None, str] = (None, '')
        try:
            if sim:
                resp=dict(fixture or {},responseModel=model)
            else:
                resp=FB.send(PB._http_call,tag,kind='refill' if tag.startswith('数值 · 补') else 'inference',
                                   protocol=protocol,endpoint=endpoint,model=model,api_key=api_key,
                                   timeout=55,deadline=deadline,single_attempt=True,
                                   session_id=PB._new_opencode_session_id() if needs_session else None,**opts)
        except FB.Stopped as exc:
            with lock:
                observations.remove(entry)
                closed=True
            return dict(failure=exc.reason)
        except TimeoutError:
            resp=dict(failure='timeout',timedOut=True)
        except PB.ProbeTlsError:
            resp=dict(failure='tls')
            closed = True
        except PB.ProbeInvalidResponseError:
            resp=dict(failure='invalid_response')
        except PB.ProbeProtocolError:
            resp=dict(failure='protocol')
        except Exception as exc:
            # Never retain upstream error bodies or credentials in stored observations.
            http_err = _extract_http_error(exc, api_key)
            resp = dict(failure='http' if http_err[0] is not None else 'transport')
            if http_err[0] is not None:
                entry['httpStatus'] = http_err[0]
                if http_err[0] in (401, 403, 429):
                    closed = True
        check()
        with lock:
            if version and resp.get('failure') not in (None, '', 'timeout'):
                closed = True
            entry.update(inputTokens=resp.get('promptTokens'), outputTokens=resp.get('completionTokens'),
                         metering='simulation' if sim else FB.tokens(resp)[2])
            if http_err[0] is not None:
                error_details.append(http_err)
            entry.update(status=resp.get('failure') or ('truncated' if resp.get('truncated') else 'ok'),
                         responseModel=PB._redact(str(resp.get('responseModel') or ''),api_key)[:125],
                         attempts=0 if sim else 1,elapsedMs=resp.get('elapsedMs'))
            if resp.get('systemFingerprint'):
                fp=str(resp['systemFingerprint'])
                entry['fingerprintGroup']=fp_groups.setdefault(fp,len(fp_groups)+1)
            if progress:
                progress(sum('status' in a for a in observations),limit,tag)
        return resp

    mid={'ds1214_stale_1017':'deepseek-v4.1-flash-1017','gemini4_neon_match':'gemini-4-neon',
         'gpt63_match':'gpt-6.3-astra'}.get(scenario,'deepseek-v4.1-flash-1214')
    spare=VV.refill_limit(p) if version and not sim else 0
    def collect(no):
        nonlocal spare
        cases=sample_set(owner,scenario,mid,bool(no)) if sim else DD.generate_dubias_challenges(count=3)
        def number(pair, refill=False):
            i,c=pair
            marker='补' if refill else ''
            resp=call(f'数值 · {marker}{no+1}.{i+1}',prompt=c.get('prompt',''),max_tokens=8192,temperature=1,
                      fixture={'text':c.get('text','')})
            out=dict(text=resp.get('text',''),truncated=bool(resp.get('truncated')),failure=resp.get('failure'),
                     expected_count=c['expected_count'])
            out['_auditMeta']=FE.transport_info(resp,model)
            if spare and (resp.get('truncated') or resp.get('failure')=='timeout'):
                out['replaceable']=True
            return out
        with ThreadPoolExecutor(max_workers=3) as ex:
            outputs=list(ex.map(number,enumerate(cases)))
            # Never resample a valid dissenting reply, range/shape error or
            # duplicate. All attempts, including replaced slots, remain in audit.
            while spare and not closed and time.monotonic()<deadline:
                slots=[i for i,o in enumerate(outputs) if o.pop('replaceable',False)][:spare]
                if not slots:
                    break
                fresh=DD.generate_dubias_challenges(count=len(slots))
                for i,replacement in zip(slots,ex.map(lambda x:number(x,True),zip(slots,fresh))):
                    outputs[i]=replacement
                spare-=len(slots)
        if version and no==0 and observations and all(x.get('status') in
                ('http','transport','tls','protocol','invalid_response','timeout','truncated') for x in observations):
            raise ValueError(_batch_zero_failure_message(observations, error_details))
        return outputs

    if version:
        return VV.run(owner,p,model=model,endpoint=endpoint,protocol=protocol,
                      scenario=scenario,simulated=sim,collect=collect,call=call,check=check,
                      observations=observations,limit=limit,started=started,timeout=timeout)
    batches=[]
    metadata=[]
    for no in (0,1):
        outputs=collect(no)
        metadata.extend(row['_auditMeta'] for row in outputs)
        batches.append(owner.dubias.analyze_outputs(outputs,allow_partial=True))
        if no == 0 and not batches[0]['used_outputs'] and observations and all(
            x.get('status') in ('http', 'transport', 'tls', 'protocol', 'invalid_response', 'timeout', 'truncated') for x in observations
        ):
            raise ValueError(_batch_zero_failure_message(observations, error_details))

    tok=stability(owner,call,model,scenario) if include else dict(supported=False,reason='本轮未启用词表复测')
    seed=previous['audit']['seed'] if previous else (314159 if sim else secrets.randbits(32))
    tasks=[]
    for j in (0,1):
        for key,task in BT.generate(seed+j).items():
            if key not in BT.NAMES:
                continue
            fixture=dict(text=json.dumps(task['expected']))
            if scenario=='ds1214_triple' and key=='plan':
                fixture['text']='{}'
            resp=call('推理 · '+BT.NAMES[key],prompt=task['prompt'],temperature=None,max_tokens=1024,fixture=fixture)
            passed=None if resp.get('failure') or resp.get('truncated') else BT.grade(resp.get('text',''),task['expected'])
            tasks.append(dict(test=BT.NAMES[key],group=j+1,passed=passed))
    tools=tools_test(call,seed)
    kb=knowledge(call,model) if demo_knowledge else None
    check()
    b0_valid=sum(1 for d in batches[0].get('diagnostics',[]) if _row_valid(d))
    b1_valid=sum(1 for d in batches[1].get('diagnostics',[]) if _row_valid(d))
    if batches[0].get('decision')=='scored':
        primary_idx=0
    elif batches[1].get('decision')=='scored':
        primary_idx=1
    else:
        primary_idx=0 if b0_valid>=b1_valid else 1
    run=owner._build_dubias_result(analysis=batches[primary_idx],tok_report=tok,claimed_model=model,mode='http',
        target=endpoint or 'https://relay-demo.invalid/v1/chat/completions',
        response_models=[x['responseModel'] for x in observations if x['responseModel']],
        elapsed_ms=1000*(time.monotonic()-started),simulated=sim,sim_scenario=scenario)
    ev0=challenge_evidence(batches[0],run['claimedRef'])
    ev1=challenge_evidence(batches[1],run['claimedRef'])
    for row in ev1:
        row['index']+=3
    run['challengeEvidence']=ev0+ev1
    more=ev1
    batch_tops=[b.get('prediction','') for b in batches]
    conflict=bool(batch_tops[0] and batch_tops[1] and batch_tops[0]!=batch_tops[1])
    def cross(ds):
        return len({family(x['winner']) for x in ds if _row_valid(x)})>=2
    rows=run['challengeEvidence']
    valid_total=sum(1 for x in rows if _row_valid(x))
    ranked=[dict(decision=b['decision'],top=(b.get('results') or [])[:2],
                 margin=round(b['results'][0]['score']-b['results'][1]['score'],5)
                        if len(b.get('results') or [])>=2 else None) for b in batches]
    winners=[x['winner'] for x in rows if _row_valid(x)]
    run['routingFlag']=('differentFamilies' if cross(rows) else
                         'neighbors' if len(set(winners))>1 else 'single')
    run['cells']=[dict(id='challenge-'+str(x['index']+1),language='num',
           valid=x['parsed_numbers'],requested=x['minimum_numbers'],
           mode='通过' if _row_valid(x) else '异常' if x.get('accepted') else '不足',counts={}) for x in rows]
    run.update(profile='six',profileLabel='五项联检',protocol=protocol,samplesRequested=6,
               sampling=dict(numeric=[3,3],singleAttempt=True,deadlineSec=240,includeTokenizer=include,
                             taskSeed=seed,mockTools=True,
                             source='offline-replay-and-fixtures' if sim else 'http'),
               samplesValid=valid_total,cellsRequested=6,
               audit=dict(seed=seed,version=BT.VERSION,taskVersion=task_version(),tasks=tasks,tools=tools,
                          knowledge=kb,knowledgeDigest=ref_hash(KBF) if kb else None,
                          knowledgeNote='离线示例，不针对服务计分' if kb else '成对知识参考不足，未请求单方知识题',
                          requests=len(observations),limit=limit,observations=public_observations(observations),
                          batches=ranked,batchTops=batch_tops,batchConflict=conflict,
                          identifiers=dict(models=len(run['responseModels']),fingerprints=len(fp_groups)),
                          stopped=closed or time.monotonic()>=deadline))
    run['collectionQuality']=FE.collection_quality(metadata,rows)
    if not sim:
        run['environmentTags']=sorted(digest([m.get('deployment'),m.get('model'),m.get('wire')])
                                      for m in metadata)
    if previous and (previous.get('environmentTags')!=run.get('environmentTags')
                     or (not sim and (FE.collection_issue(run['collectionQuality'])
                         or FE.collection_issue(previous.get('collectionQuality') or {})))):
        run['confounderWarning']='部署、独立性或响应模板有变化，本轮仅保留记录，不作同题对照'
        previous=None
    if previous:
        old=previous['audit']
        run['pairedComparison']=dict(referenceId=previous['id'],referenceDigest=previous['evidenceDigest'],
             sameEndpoint=previous.get('target')==run.get('target'),independentVerified=False,
             tasks=compare_trials(old['tasks'],tasks),tools=compare_trials(old['tools'],tools))
    nq=number_quality(rows,min_valid=SIX_CHECKS_MIN_VALID)
    degraded=(not nq) and (valid_total<len(rows))
    if nq:
        watch(run,nq,'有效数值样本不足 4 题或存在重复数列，无法确认身份。其他项目单独展示。')
        run['canSnapshot']=False
    elif not degraded and cross(rows[:3]) and cross(rows[3:]) and (
            len({family(x['winner']) for x in rows[:3] if _row_valid(x)} & {family(x['winner']) for x in rows[3:] if _row_valid(x)})>=2 and
            (tok.get('repeatChanges',0)>=2 and not tok.get('baselineDrift') or
             len({family(x['winner']) for x in rows if _row_valid(x) and x['margin']>=.35})>=2)):

        run.update(verdict='SUSPECTED_ROUTING',tone='alert',routingFlag='differentFamilies',
                   verdictLabel='疑似混合路由',summary='两批分别出现跨族单题分歧。需排除采样和环境差异，不推算比例。')
    elif degraded:
        run['canSnapshot']=False
        run['degradedSamples']=True
        watch(run,'部分样本异常',f'有效 {valid_total}/6 题，缺少完整双批对照；不判换模，不保存快照。')
    elif any(x.get('raw_out_of_range_count',0) for x in rows):
        # Parsing tolerates stray values, but an exact identity claim must not.
        watch(run,'数值越界','存在范围外数字，保留排名供复核，不确认身份或保存快照。')
        run['canSnapshot']=False
    elif conflict or cross(rows) or any(x['margin'] is not None and x['margin']<.20 for x in ranked):
        watch(run,'批间结果待复核','两批数值结果有分歧。下面展示首批闭集排序，不能确认版本。')
    elif run['verdict']=='MATCHED_CLAIMED' and (sum(x.get('winner')==run.get('claimedRef') for x in more)<2
         or any(x.get('claimGap',0)<-.35 for x in more)
         or (kb and kb['valid']>=10 and kb['match']<kb['valid']*.5)):
        watch(run,'存在反向证据','同题型或知识参考出现偏离，需确认配置和版本。')
    if run.get('verdict')=='MATCHED_CLAIMED' and len(run['responseModels'])>1:
        watch(run,'响应名称变化','同一声明返回多个模型名。需排除别名和多版本部署，不能单独判定混切。')
    if run.get('verdict')=='MATCHED_CLAIMED':
        run['summary']='两批数值首选与声明参考相容。其余测试分别判读，不排除低比例分流。'

    # Optional Model-Specific Multimodal & Context Pollution extension (off by default, preserves 5-check contract)
    inc_specific = bool(p.get('includeSpecific', False))
    inc_pollution = bool(p.get('includePollution', False))
    if (inc_specific or inc_pollution) and not closed:
        import specific_probes as SP
        spec_sim_map = {
            'gpt63_match': 'astra63_native_clean',
            'gemini4_neon_match': 'gemini4_native_clean',
            'ds1214_stale_1017': 'deepseek_v41_vs_v32',
            'ds1214_triple': 'reverse_proxy_polluted',
        }
        spec_payload = {
            'mode': 'http',
            'protocol': protocol,
            'endpoint': endpoint,
            'apiKey': api_key,
            'model': model,
            'seed': seed,
            'includeMultimodal': inc_specific,
            'includePollution': inc_pollution,
            'includeNegativeBoundary': bool(p.get('includeNegativeBoundary', False)),
            'allowFilesApi': bool(p.get('allowFilesApi', False)),
            'simScenario': str(p.get('specificSimScenario') or spec_sim_map.get(scenario, 'astra63_native_clean')) if sim else '',
        }
        spec_payload.update({k:p[k] for k in ('selectedProbes','selectedPollution','retentionDepth',
             'deepCacheCheck','allowAdapt','allowContextRetry','enableAudioComposite',
             '_overridesPath','_endpointMetadata') if k in p})
        offset=len(observations)
        def advance(done,_total,stage):
            if progress:
                progress(offset+done,limit,stage)
        spec_res = SP.run_specific_suite(
            spec_payload,
            allow_network=allow_network, on_progress=advance,
            cancel_event=cancel,
        )
        check()
        extra=spec_res['observations']
        run['audit'].update(mainRequests=offset, mainLimit=original_limit, extraLimit=limit-main_limit)
        run['audit']['observations'].extend(dict(o,index=offset+j+1) for j,o in enumerate(extra))
        run['audit']['requests']=offset+len(extra)
        run['specificAudit'] = spec_res
        extra_checks = []
        if inc_specific:
            extra_checks.append({
                'name': '特定模态能力',
                'value': spec_res.get('capabilityLabel') or '已核验',
                'note': spec_res.get('summary') or '',
                'tone': spec_res.get('capabilityTone') or 'muted',
                'level': '模拟' if sim else '实测',
            })
        if inc_pollution:
            pol = spec_res.get('pollution') or {}
            extra_checks.append({
                'name': '上下文纯净度',
                'value': pol.get('verdictLabel') or '已核验',
                'note': pol.get('summary') or '',
                'tone': pol.get('tone') or 'muted',
                'level': '模拟' if sim else '实测',
            })
        run['extraChecks'] = extra_checks
        if spec_res.get('confounderWarning'):
            run['confounderWarning'] = spec_res['confounderWarning']

    finish(owner,run)
    return run
