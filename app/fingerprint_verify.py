"""Offline checks for bench-service-1. Trust stops at the supplied observations."""
from __future__ import annotations

from collections import Counter
import math
import re

import bench_tasks as BT
import json
import audit_risk as AR
import audit_sessions as AS
import dubias_detector as DD
import fingerprint_analysis as A
import fingerprint_budget as B
import deepseek_d2 as D2
import fingerprint_evidence as E
import fingerprint_merge as M
import fingerprint_plan as P
import fingerprint_report as R
import version_verifier as V


def need(ok,message):
    if not ok:
        raise ValueError(message)


def eq(a,b,message):
    need(E.canonical(a)==E.canonical(b),message)


def _plan(p):
    d=p['design']
    ctx=p['binding']
    parts=p['parts']
    policy=p['budget']
    controls=p.get('controlVersion')
    if 'controlVersion' in p:
        need(type(controls) is int and controls in (2,3,P.CONTROL_VERSION),'未知检测策略版本')
    else:
        need(p['scorer']!=P.scorer_hash(),'缺少检测策略版本')
    if p['scorer']==P.scorer_hash():
        need(controls==P.CONTROL_VERSION,'检测策略与评分器不符')
    if controls in (3,4):
        if p['scorer']==P.scorer_hash():
            need(d.get('strictScreen') is True,'缺少初筛质量保护')
        need(d.get('numericTimeout')==(P.NUMERIC_TIMEOUT if d['numbers'] and p['mode']=='http' else 55),
             '数值单题时间上限不符')
    else:
        need('numericTimeout' not in d and p['scorer']!=P.scorer_hash(),'旧策略与评分器不符')
    if 'contrast' in p:
        need(p['contrast'] is True and p['intent'] in M.SUPPLEMENT_INTENTS and bool(p['parentId']),
             '独立对照批次标识无效')
    need(p['planId']==E.digest({k:v for k,v in p.items() if k!='planId'}),'计划摘要不符')
    need(p['schema']==P.SCHEMA and p['preset'] in P.PRESETS and ctx['source'] in E.SOURCES and
        ctx['claimedModel']==p['model'] and p['sourceClass']==('simulation' if p['source']=='simulation' else
        'host' if p['mode']!='http' else p['source']) and ctx['samplingDesign']==E.digest(d),'来源与设计不符')
    need(all(p[k]==ctx[k] for k in ('protocol','source','reference','scorer','alias','objectId','mode')),
         '检测对象字段不一致')
    need(ctx['alias']==('unlisted' if not ctx['model'] else 'exact' if E.exact_claim(p['model'],ctx['model']) else 'alias'),
         '别名不能当作精确版本')
    need(ctx['channel'].lower()==f"{p['mode']}:{ctx['provider'] or ctx['client']}".lower(),'渠道与服务商不一致')
    need(p['source'] in {'http':('http','loopback','simulation'),'desktop':('manual',),
                         'cli':('cli','simulation')}[p['mode']],'来源与通道不符')
    for k in ('channelId','endpointId','accountId','objectId','deploymentId','group','reference','scorer'):
        need(re.fullmatch('[a-f0-9]{64}',ctx[k]),'缺少来源标识')
    need(d['numbers'] in (0,3,6,12,18,30,60) and 1<=d['rounds']<=4 and
         d['temperature']==1 and d['output']==8192 and d['template']=='bilingual-292-332-v1' and
         d['concurrency']==policy['concurrency'] and d['refill'] in (0,min(12,math.ceil(.4*d['numbers'])))
         and (p['mode']=='http' or d['numbers']<=3),'数值设计不符')
    eq(d.get('knowledgeDigest'),p['knowledgeDigest'],'知识参考未绑定采样设计')
    if p['knowledgeDigest'] is not None:
        need(re.fullmatch('[a-f0-9]{64}',p['knowledgeDigest']) and p['flags']['knowledge']
             and d['numbers']>=6 and parts['knowledge']==int(p['source']!='simulation'),'知识参考与计划不符')
    need(parts['retry'] in range(4) and parts['followup'] in (0,3) and
         (not parts['followup'] or p['dynamic'] and d['numbers'] and d['numbers']<60)
         and (not parts['knowledge'] or p['knowledgeDigest'] and p['flags']['knowledge'] and d['numbers']>=6),
         '附加操作未授权')
    expected_slots=P.select_slots(d['rounds'],p['flags'],d['media'],d['contextProbes'],
                 d['slots'] if p['intent'] in ('missing','anomalies','repeat') and p['parentId'] else None)
    eq(d['slots'],expected_slots,'复测题位不符')
    spec=dict(mode=p['mode'],protocol=d['protocol'],model=p['model'],**p['options'])
    expected=P.costs(dict(distribution=d['distribution'],tokenizer=11 if p['mode']=='http' and p['flags']['tokenizer'] else 0,
        knowledge=int(bool(parts['knowledge']))),d['numbers'],d['refill'],parts['retry'],spec,d['slots'],d['rounds'])
    if p['engine'] in D2.MODES:
        expected['d2']=D2.validate_plan(p)
    else:
        need('d2' not in d and p['engine'] in ('dubias','pamela','both'),'未注册的检测引擎')
    eq(parts,dict(expected,followup=parts['followup']),'计划分项预算不符')
    ceiling=0 if p['mode']=='desktop' else sum(parts.values())
    initial=p['requestCeiling'] if p['requestCeiling'] is not None else ceiling
    eq(policy,B.options(dict(policy,maxSeconds=policy['seconds'],maxRequests=initial),ceiling),'预算硬上限不符')
    AR.options(dict(auditTarget=p['target'],auditRate=p['rate']))
    need(d['depth'] in P.DEPTHS and d['engine']==p['engine'] and
         ctx['reasoning']==p['reasoningMode'] and
         (p['mode']!='http' or p['protocol']==d['protocol'] in B.HTTP_PROTOCOLS),'采样配置不一致')
    need(set(p['flags'])==set(P.FLAGS) and all(type(v) is bool for v in p['flags'].values()),'项目开关不符')
    if controls is not None:
        need(not d['distribution'] or p['flags']['distribution'],'执行了已关闭的短回答分布')
        need(policy['limit']>=P.minimum_retest(p),'复测预算不足')
    need((not d['numbers'] or (p['flags']['identity'] or p['flags']['routing']) and p['engine']!='pamela')
         and (not d['media'] or p['flags']['media']) and (not d['contextProbes'] or p['flags']['context']),
         '执行了未经选择的探针')
    need(p['label']==P.PRESETS[p['preset']] and 1<=d['samplesPerCell']<=15 and
         d['distribution'] in (0,(4 if p['preset']=='quick' else 8)*d['samplesPerCell']),'方案或单元样本不符')
    import model_identifier as MI
    size=(4 if p['preset']=='quick' else 8) if d['distribution'] else 0
    eq(d['wordCells'],[x['id'] for x in MI.PAMELA_PROBES[:size]],'短回答单元与探针版本不符')
    need(d['wordCutoff'] is None or p['upstreamDistribution'] and 0<=d['wordCutoff']<=1,'短回答阈值不适用')
    need(not p['upstreamDistribution'] or p['source']=='http' and p['protocol']=='openai' and d['distribution'],
         '不可使用上游分布门槛')
    eq(p['forecast'],P.forecast(parts,policy,d['depth'],p['mode'],p['source'],d,p['options']),
       '费用、时间或 Token 预估不符')


def _replay_reservations(entries,policy,ledger):
    """Replay the actual admission order, not a latency or wall-clock sort.

    Completion may occur out of order. An unfinished or unmetered call keeps
    its reservation. Even after cancellation a pre-reserved cleanup must fit.
    """
    events={}
    for i,x in enumerate(entries):
        begin=x.get('startEvent')
        end=x.get('finishEvent')
        need(type(begin) is int and type(end) is int and 0<begin<end and begin not in events
             and end not in events,'预留事件次序不符')
        need(not i or entries[i-1]['startEvent']<begin,'起始顺序不符')
        events[begin]=(True,x)
        events[end]=(False,x)
    need(sorted(events)==list(range(1,2*len(entries)+1)),'预算事件不连续')
    used_i=used_o=active=held=0
    halted=False
    cause=None
    last=0
    limits=any(policy[k] is not None for k in ('maxInputTokens','maxOutputTokens','maxCost'))
    for i in sorted(events):
        begin,x=events[i]
        cleanup=x['kind']=='cleanup'
        upload=x['kind']=='upload'
        ri,ro=x['reservedInput'],x['reservedOutput']
        if begin:
            active+=1
            need(active<=policy['concurrency'],'并发超过授权')
            need(last<=x['elapsedAtStartMs'],'派发时间无效')
            last=x['elapsedAtStartMs']
            if cleanup:
                need(held>0,'清理未预留')
                held-=1
            else:
                need(not halted,'停止后继续派发')
            if upload:
                held+=1
            need(held+x['index']<=policy['limit'],'预留清理后超限')
            need(type(ri) is int and type(ro) is int,'用量预留必须为整数')
            if upload or cleanup:
                need(ri==ro==0,'辅助操作不能占推理用量')
            else:
                need(ri>=256 and ro>0,'用量预留无效')
                if x['transport']=='http' and x['section'] in ('numbers','followup'):
                    need(ro==8192,'数值采样输出配置不一致')
            if limits:
                need(not upload and not x.get('media') and x['transport']!='cli','计价未知却通过预算')
            used_i+=ri
            used_o+=ro
            need((used_i,used_o)==(x['reservedTotalInput'],x['reservedTotalOutput']),'并发预留合计错误')
        else:
            exceeded=False
            active-=1
            need(active>=0,'尝试完成顺序无效')
            if upload and x['status']!='ok':
                held-=1
            if not (x['simulated'] or cleanup or upload):
                if x['metering']=='measured':
                    used_i+=x['inputTokens']-ri
                    used_o+=x['outputTokens']-ro
                    need(bool(x.get('overOutput'))==(x['outputTokens']>ro),'超出输出预留标记不符')
                if ((policy['maxInputTokens'] is not None and
                     (x['inputTokens'] is None or used_i>policy['maxInputTokens'])) or
                    (policy['maxOutputTokens'] is not None and
                     (x['outputTokens'] is None or used_o>policy['maxOutputTokens'])) or
                    (policy['maxCost'] is not None and
                     (x['metering']!='measured' or B.cost(policy,used_i,used_o)>policy['maxCost']))):
                    exceeded=True
                    need(x.get('stopAfter'),'计量不足或超出限额后未停')
            terminal=B.terminal_cause(x)
            mark=x.get('stopAfter')
            if terminal or halted:
                need(mark,'终止状态未停')
            if mark:
                expect=terminal or ('budget' if exceeded else cause)
                allowed={'cancelled','reference_changed'}
                if expect:
                    allowed.add(expect)
                else:
                    # An unadmitted request or the deadline may halt an in-flight call.
                    allowed.update(('budget','deadline'))
                need(mark in allowed and ledger['stop'],'停止原因顺序不符')
                cause=mark
                halted=True
    if halted:
        need(ledger['stop'] in {cause,'cancelled','reference_changed'},'最终停止标记不符')
    else:
        need(ledger['stop'] in {None,'cancelled','budget','deadline','reference_changed'},'缺少触发终止的尝试')
    need(active==0 and held==0,'有未结算尝试或未释放清理槽')


def _ledger(raw):
    p=raw['plan']
    b=p['budget']
    ledger=raw['ledger']
    entries=ledger['entries']
    need(ledger['policy']==b and len(entries)<=b['limit'],'实际尝试超出限额')
    need(ledger['stop'] in {None,'reference_changed'}|B.TERMINAL|B.HARD_REJECTIONS,'未知停止原因')
    if ledger['stop']=='reference_changed':
        need(raw['referenceChanged'],'无参考版本变化记录')
    need(raw['elapsedMs']>=0 and (ledger['stop']!='deadline' or
         raw['elapsedMs']+1>=b['seconds']*1000 or any(a['status']=='deadline' for a in entries)),
         '报告时长与停止条件不符')
    _replay_reservations(entries,b,ledger)
    legacy='controlVersion' not in p
    total=B.totals(entries,b,legacy_cli=legacy,legacy_usage=p.get('controlVersion',1)<3)
    for k,x in total.items():
        eq(ledger[k],x,'请求、计量或费用合计不符')
    need(total['retries']<=p['parts']['retry'] and total['refills']<=p['design']['refill'],'补采或重试超限')
    previous={}
    sections=Counter()
    cleanup=0
    for i,a in enumerate(entries,1):
        need(a['index']==i and a['attemptId']==f'a{i}' and a['elapsedMs']>=0,'尝试编号或时间不符')
        need(a['elapsedAtStartMs']+a['elapsedMs']<=raw['elapsedMs']+1,'尝试耗时超过整个运行')
        code=a.get('httpStatus')
        if code is not None:
            need(type(code) is int and 100<=code<=599,'HTTP 状态码不符')
            if not 200<=code<300:
                need(a['status']==B.normalize(dict(httpStatus=code)),'HTTP 状态与终态不符')
        need(a['simulated'] is (p['source']=='simulation') and (a['metering']=='simulation')==a['simulated'],
             '演示混入正式尝试')
        need(a['status'] in {'ok','tool'}|B.UNSCORABLE,'请求状态异常')
        need(a['transport']==('cli' if p['mode']=='cli' and not a['simulated'] else 'http'),'传输渠道不一致')
        if a['transport']=='cli' and not legacy:
            need('cliStarted' in a and (type(a['cliStarted']) is bool or a['cliStarted'] is None),
                 '缺少 CLI 进程启动凭据')
            need(a['cliStarted'] is not False or a['status'] in B.UNSCORABLE,'CLI 未启动却取得回答')
        else:
            need('cliStarted' not in a,'不适用的 CLI 进程启动凭据')
        if 'endCause' in a:
            need(p.get('controlVersion')==4 and isinstance(a['endCause'],str) and
                 B.END_STATES.get(a['endCause'])==a['status'],'结束原因与终态不符')
        if 'wireState' in a:
            need(p.get('controlVersion')==4 and not a['simulated'] and a['transport']=='http'
                 and a['wireState'] in ('not_started','connecting','writing','sent'),'传输状态与渠道不符')
        detail=a.get('detailCode')
        if detail is not None:
            need(p.get('controlVersion') in (3,4) and (
                detail=='dns' and code is None and a['status']=='transport' or
                code is not None and (detail==B.http_detail(code)
                or detail in ('quota','balance') and code in (400,403,429)
                or detail=='model_missing' and code in (400,404,410,422)
                or detail=='path_missing' and code==404
                or detail=='context_limit' and code in (400,413,422)
                or detail=='parameter' and code in (400,422))),'错误分类与协议不符')
        for k in ('inputTokens','outputTokens','cacheReadTokens','cacheWriteTokens'):
            need(a.get(k) is None or B.count(a[k]) is not None,'Token 非法')
        if a['metering']=='measured':
            need(None not in (a['inputTokens'],a['outputTokens']),'缺测不得记为零用量')
        need(a['metering'] in ('unknown','measured','simulation','partial','estimated'),'用量口径无效')
        if a['metering']=='unknown':
            need(a['inputTokens'] is a['outputTokens'] is None,'伪造缺测用量')
        if a['metering']=='partial':
            need((a['inputTokens'] is None)!=(a['outputTokens'] is None),'部分用量不匹配')
        section=a['section']
        kind=a['kind']
        prior=previous.get(a['logicalId'])
        need(kind in ('inference','retry','refill','adapt','expand','upload','cleanup'),'未登记请求类型')
        if kind in ('upload','cleanup'):
            need(section=='media' and p['options']['allowFilesApi'] and p['protocol']=='responses' and
                 a['item'] in ('audio','pdf','video_av_sync') and
                 [a['round'],a['item']] in p['design']['slots']['media'] and
                 a['logicalId']==f"file:{a['round']}:{a['item']}",'文件操作超出计划')
        if kind=='cleanup':
            need(prior and prior['kind']=='upload' and prior['status']=='ok'
                 and prior['finishEvent']<a['startEvent'],'清理与上传不对应')
            cleanup-=1
        else:
            need(a['elapsedAtStartMs']<=1000*b['seconds']+1,'超时后派发')
            for key,cap in (('reservedTotalInput','maxInputTokens'),('reservedTotalOutput','maxOutputTokens')):
                need(a[key]>=0 and (b[cap] is None or a[key]<=b[cap]),'超出 Token 预留')
            need(b['maxCost'] is None or B.cost(b,a['reservedTotalInput'],a['reservedTotalOutput'])<=b['maxCost'],
                '超过费用预留')
        if kind=='upload':
            need(prior is None and i+2<=b['limit'],'无推理预算或重复上传')
            if a['status']=='ok':
                cleanup+=1
        need(0<=cleanup<=b['limit']-i,'清理预算未预留')
        if kind in ('retry','refill','adapt','expand'):
            need(prior and prior['section']==section and prior['item']==a['item'],'找不到原始题位')
        if kind=='retry':
            need(prior['kind']=='inference' and prior['status']=='transport','违规重试')
        if kind=='refill':
            need(section=='numbers' and prior['status'] in ('timeout','truncated'),'不允许替换有效题位')
        if kind=='adapt':
            need(section=='media' and p['options']['allowAdapt'] and a['item']=='audio' and
                 prior['kind'] in ('inference','retry') and prior.get('httpStatus')==400 and
                 prior['finishEvent']<a['startEvent'],'未授权适配或缺少原始拒收')
        if kind=='expand':
            need(section=='context' and p['options']['allowContextRetry'] and prior['status']=='truncated',
                 '未授权扩容')
        if kind=='inference':
            need(prior is None,'逻辑题位被重复派发')
        sections['retry' if kind=='retry' else 'auxiliary' if kind in ('cleanup','upload') else section]+=1
        previous[a['logicalId']]=a
    need(not cleanup,'缺少必要清理尝试')
    need(all(v<=p['parts'].get(k,0) for k,v in sections.items()),'分项超限')
    eq(A.environment(ledger),raw['environment'],'环境变更标识不符')
    return {a['attemptId']:a for a in entries}


def _numerics(raw,num,section,attempts):
    p=raw['plan']
    rows=num['rows']
    review=num['review']
    n=p['design']['numbers'] if section=='numbers' else p['parts']['followup']
    need(0<=len(rows)<=n and len(rows)%3==0 and len(rows)==3*len(num['ranks']),'数值题数不符')
    for i,d in enumerate(rows):
        expected=d['expected']
        need(292<=expected<=332 and d['index']==i and d['minimum_numbers']==math.ceil(expected*.55),'题位或目标长度不符')
        a=attempts.get(d.get('attemptId'))
        matching=[x for x in attempts.values() if x['logicalId']==f'{section}:{i+1}']
        if a:
            need(matching and matching[-1]==a and a['section']==section and a['item']==a['logicalId'] and
                (a.get('answerDigest') or E.sha(''))==d['answerDigest'],'样本与计分尝试不符')
            need(a['status']==d['requestStatus'] or a['status']=='tool' and not d['accepted'],'响应终态与样本不符')
        elif p['mode']!='desktop':
            need(not d['accepted'] and not matching,'遗漏数值采样尝试')
        count=d['parsed_numbers']
        need(d['scoredLength']==min(count,expected) and 0<=count and d['raw_total_count']>=0 and
             d['out_of_range_exceeded']==DD.out_of_range_exceeded(d['raw_out_of_range_count'],d['raw_total_count']),
             '计分长度不符')
        need(('short' in d['issues'])==(count<expected) and ('long' in d['issues'])==(count>expected)
             and ('range' in d['issues'])==bool(d['raw_out_of_range_count']),'质量原因不符')
        if d['accepted']:
            need(d['requestStatus']=='ok' and not d['out_of_range_exceeded'] and count>=d['minimum_numbers']
                  and not set(d['issues']).intersection(('negative','decimal','periodic','request','truncated'))
                  and d['fixture']==E.fixture_match(d),'不合格样本进入排名')
        if E.row_valid(d):
            need(d['scoredDigest']==d['sequenceDigest'] and d.get('prefixDigest'),'计分内容不符')
    if review['method']=='unavailable':
        need(not review['pair'] and not num['geometry'],'无可用评分器却有版本判断')
        return
    need(review['version']==V.VERSION and review['method']=='shared-rerank-v2' and review['tau']>0 and
         len(review['batches'])==len(num['ranks']),'评分器/校准条件不符')
    pair=review['pair']
    scores=Counter()
    for i,(r,b) in enumerate(zip(num['ranks'],review['batches'],strict=True)):
        if not b:
            need(r['decision']!='scored','计分批次缺失')
            continue
        top=r['scores']
        scores.update(dict(top))
        need(len(dict(top))==len(top)>=2 and r['decision']=='scored' and
            [x[1] for x in top]==sorted((x[1] for x in top),reverse=True) and b['top']==top[0][0]
            and b['margin']==round(top[0][1]-top[1][1],6),'盲排分差或首选不符')
        seq=rows[3*i:3*i+3]
        eq([(x['winner'],x['margin']) for x in b['signals']],[(x['winner'],x['margin']) for x in seq],
           '单题证据错位')
        strong=[]
        for x,delta in zip(seq,num['deltas'][i],strict=True):
            j=0 if delta>0 else 1
            floor=review['references'][j]['gapFloor']
            if x['winner']==pair[j] and abs(delta)>floor and (abs(delta)>4*floor or x['margin']>=V.MIN_MARGIN):
                strong.append(pair[j])
        eq(b['strong'],strong,'双向强事件不符')
        eq(b['outsiders'],[x['winner'] for x in seq if x['winner'] not in pair],'第三来源遗漏')
    eq(pair,[m for m,_ in scores.most_common(2)],'总排名不符')
    eq(pair,[x['model'] for x in review['references']],'留组参考不符')
    for x in review['references']:
        need(0<=x['looWins']<=x['groups'] and x['radius']>=0 and x['gapFloor']>=0,'参考统计不符')
    g=num.get('geometry')
    if g:
        need(len(pair)==2 and 0<=g['outside']<=len(rows) and g['models']>=2,'开集计数错误')
        eq([s['winner'] for s in g['signals']],[d['winner'] for d in rows if d['winner']!=pair[0]],'反向信号总数错误')
        for signal in g['signals']:
            ref=g['references'][signal['winner']]
            need(abs(signal['excess']-(signal['primaryDistance']-signal['distance']-ref['floor']))<=2e-6,
                 '几何余量不符')
            strong=bool(ref['usable'] and signal['distance']<=signal['radius'] and signal['excess']>0
                    and min(signal['margin'],signal['rankGap'])>=V.MIN_MARGIN)
            need(signal['strong']==strong and signal['extreme']==(strong and
                signal['primaryDistance']-signal['distance']>4*ref['floor']),'强事件或极端事件条件不符')


def _tokenizer(raw,attempts,bank=None):
    """Rebuild the eleven observations, including failed retried slots.

    Only a locally known reference is used; a report never supplies a path.
    A custom bank is usable when the host still has the matching contents.
    """
    import model_identifier as MI
    from types import SimpleNamespace
    plan=raw['plan']
    rows=[a for a in attempts.values() if a['section']=='tokenizer']
    t=raw.get('tokenizer')
    if not plan['parts']['tokenizer']:
        need(not t and not rows,'未启用词表却出现观察')
        return
    if t is None:
        need(not rows or any(x['section']=='tokenizer' for x in raw['errors']),'缺失词表结果')
        return
    digest=plan['design']['tokenizerDigest']
    if not bank or E.digest(bank)!=digest:
        bank=json.loads(MI.TOKENIZER_BANK_PATH.read_text(encoding='utf8'))
    need(E.digest(bank)==digest,'缺少采样时的词表版本，不能复核词表')
    engine=SimpleNamespace(tokenizer_raw=bank,tok_bank=MI._PreparedTokenizerBank(bank))
    slots={}
    for a in rows:
        stage=a['stage']
        if a['kind']=='retry':
            need(stage in slots and slots[stage]['logicalId']==a['logicalId'],'重试错位')
        else:
            need(a['kind']=='inference' and stage=='词表 · '+str(len(slots)+1),'词表题位顺序错误')
        slots[stage]=a
    def observed(stage,**unused):
        a=slots.get(stage)
        if not a:
            return dict(failure='skipped')
        return dict(promptTokens=a['inputTokens'],promptTokensEstimated=a.get('inputEstimated',False),
                    responseStatus=a['status'])
    result=R.SC.stability(engine,observed,plan['model'],plan['model'])
    eq(t,R.SC.tokenizer_metadata(engine,result),'词表基线、重复计量或等价类与原始尝试不符')


def _context_measurements(raw,x,attempts):
    """Replay decisions from redacted per-round facts, not from a pass/fail toggle."""
    p=raw['plan']
    slots={a['item']:a for a in attempts.values() if a['section']=='context' and a['round']==x['group']}
    def successful(k):
        return k in slots and slots[k]['status']=='ok'
    def measured(k):
        item=slots.get(k,{})
        return item.get('inputTokens') if successful(k) and not item.get('inputEstimated') else None
    status=x['status']
    key=x['id']
    if key=='c1_overhead':
        eq(x['expectedRange'],p['design']['overheadRange'],'C1 空载模板不符')
        n=measured(key)
        need(type(n) is int and n>0 and x['measuredPromptTokens']==n,'C1 输入量不符')
        excess=max(0,n-x['expectedRange'][1])
        eq(x['estimatedInjectedTokens'],excess,'C1 额外量不符')
        eq(status,'clean' if excess<40 else 'mild_overhead' if excess<=150 else 'suspected_injection',
           'C1 静态开销判定不符')
    elif key=='c2_drift':
        pair=[measured('c1_overhead'),measured(key)]
        need(all(type(v) is int and v>0 for v in pair),'C2 计量缺测')
        eq(x['promptTokensPair'],pair,'C2 与空载同题计量不符')
        delta=abs(pair[0]-pair[1])
        eq(x['driftDelta'],delta,'C2 差值不符')
        eq(status,'dynamic_drift_detected' if delta else 'clean','C2 计量漂移不符')
        cache='unavailable'
        if p['options']['deepCacheCheck'] and successful('c2_cache_warm') and successful('c2_cache_hit'):
            amount=slots['c2_cache_hit'].get('cacheReadTokens')
            if B.count(amount) is not None:
                cache='hit' if amount else 'miss'
        eq(x['cacheStatus'],cache,'前缀缓存与返回计量不符')
    elif key=='c3_system':
        need(successful('c3_effect') and type(x['effectPassed']) is bool,'缺少 System 生效题')
        if x['effectPassed']:
            need(successful('c3_priority') and type(x['priorityPassed']) is bool,'缺少 System 优先级题')
            eq(status,'system_intact' if x['priorityPassed'] else 'system_downgraded','System 优先级不符')
        else:
            need(x['priorityPassed'] is None and status=='system_stripped','System 生效题结果不符')
    elif key=='c4_ghost_tools':
        need(status in ('ghost_tools_detected','ghost_tools_suspected','clue','clean') and
             (status=='ghost_tools_detected')==bool(x.get('protocolProof')),'文字线索不可作为协议事件')
    elif key=='c5_canary':
        need(successful('c5_canary_read') and successful('c5_canary_write') and
             type(x['canaryLeaked']) is bool,'缺少完整的两轮隔离观察')
        eq(status,'stateful_session_leak' if x['canaryLeaked'] else 'clean','会话隔离结果不符')
    elif key=='c6_retention':
        hits=x['hits']
        need(x['depth']==p['design']['depth'] and set(hits)=={'head','mid','tail'}
             and all(type(v) is bool for v in hits.values()),'长上下文档位或题位不符')
        n=measured(key)
        stalled=bool(x['depth']!='light' and type(n) is int and 0<n<int(x['estimatedTokens']*.4))
        need(x['meteringStagnated'] is stalled and status in
             ('retention_intact','suspected_compaction','silent_truncation')
             and (status=='retention_intact')==(all(hits.values()) and not stalled)
             and (not stalled or status=='silent_truncation'),'长上下文计量或命中不符')


def _challenge(raw,x):
    import specific_probes as SP
    p=raw['plan']
    return SP.service_oracle(x['id'],raw['seed']+x['group']-1,
            extended=p['preset']=='deep' and x['group']>1,composite=p['options']['enableAudioComposite'])


def _media_rule(raw,x,a):
    """Regenerate the original media, but never regenerate a user's answer."""
    p=raw['plan']
    key=x['id']
    if key=='primitives' or p['mode']=='desktop':
        return
    need(key in P.MEDIA and key!='primitives','未知媒体')
    oracle=_challenge(raw,x)
    eq(x['oracleDigest'],oracle['sha256'],'媒体材料摘要不符')
    eq(x['sizeBytes'],oracle['sizeBytes'],'媒体材料长度不符')
    levels=p['design']['mediaClaims']
    cap=levels.get('av_sync' if key=='video_av_sync' else key,'protocol_dependent')
    visual_only=key=='video_av_sync' and cap=='none' and levels.get('video')=='native'
    negative=cap=='none' and not visual_only
    need(x['expectedCapability']==cap and x['isNegativeBoundary'] is negative,'模态声明边界不符')
    if x['status'] in R.UNAVAILABLE:
        need('fieldMatches' not in x,'缺测模态不应判分')
        return
    need(a and a['status']=='ok','媒体响应未完成')
    host=bool(a.get('hostAssisted'))
    need(bool(x.get('hostMediated'))==host,'辅助观察与协议事件不符')
    hits=x.get('fieldMatches') or {}
    need(set(hits)==set(oracle['expected']) and all(type(v) is bool for v in hits.values()),
         '媒体字段匹配项不符')
    passed=all(hits.values())
    if negative:
        verdict='unexpected_pass' if passed else 'boundary_consistent'
    elif visual_only:
        verdict='unexpected_pass' if passed else 'native_pass' if hits['sequence'] else 'capability_fail'
    elif passed:
        verdict='native_pass'
    elif hits.get('sequence') or hits.get('digit') or hits.get('code'):
        verdict='pipeline_suspect'
    else:
        verdict='capability_fail'
    if host and verdict=='native_pass':
        verdict='host_pass'
    eq(x['status'],verdict,'媒体原始字段与最终判分不符')


def _rescore_media(raw,answers,attempts):
    import specific_probes as SP
    rows=[r for r in raw['media'] if r['id']!='primitives' and r['status'] in R.MEDIA_OK|R.MEDIA_NO]
    need(raw['plan']['mode']=='http' and rows and isinstance(answers,list) and len(answers)==len(rows),
         '要求完整的可评分 HTTP 媒体原答（M1–M4）')
    for x,item in zip(rows,answers,strict=True):
        aid=x['attemptId']
        need(item.get('attemptId')==aid and isinstance(item['text'],str) and
             E.sha(item['text'])==attempts[aid]['answerDigest'],'媒体原答与计分尝试不符')
        parsed=SP.MO.extract_json_object(item['text'])
        expected=_challenge(raw,x)['expected']
        need(parsed and set(expected)<=set(parsed),'缺少完整的媒体 JSON 原答')
        eq(x['fieldMatches'],SP.field_matches(x['id'],parsed,expected),'媒体原答与判卷不符')


def _capabilities(raw,attempts):
    p=raw['plan']
    for col,section in (('tasks','reasoning'),('tools','tools'),('media','media'),('context','context')):
        seen=set()
        slots=set()
        for i,x in enumerate(raw[col]):
            need(type(x['group']) is int and 1<=x['group']<=p['design']['rounds'],'复测轮数不符')
            slot=(x['group'],x.get('id') or x.get('item') or x.get('test') or i)
            need(slot not in slots,'重复的题号或模态')
            slots.add(slot)
            need(list(slot) in p['design']['slots'][section],'报告包含本轮未授权的题位')
            if col=='context':
                need(x['id'] in p['design']['contextProbes'],'未计划的上下文项')
                call=[a for a in attempts.values() if a['section']==section and a['round']==x['group']
                      and a['item'][:2]==x['id'][:2]]
                if x['status'] not in R.UNAVAILABLE and p['mode']!='desktop':
                    subject=[a for a in call if not a['item'].startswith('c2_cache_')]
                    if x['id']=='c4_ghost_tools' and x.get('protocolProof'):
                        need(subject and subject[-1]['status']=='tool','缺少真实协议事件')
                    else:
                        need(subject and subject[-1]['status']=='ok','上下文缺测却计分')
                    _context_measurements(raw,x,attempts)
                continue
            a=attempts.get(x.get('attemptId'))
            if a:
                need(a['attemptId'] not in seen and a['section']==section and a['round']==x['group'],
                     '同一尝试重复计分或错位')
                seen.add(a['attemptId'])
            if a and col in ('tasks','tools'):
                need(x['item']==a['item'],'任务与尝试错位')
            if col=='tasks':
                need(x['item'] in BT.NAMES and BT.NAMES[x['item']]==x['test'],'推理题类型不符')
                if p['design']['taskVersion']==R.SC.task_version():
                    expected=BT.generate(raw['seed']+x['group']-1)[x['item']]['expected']
                    eq(x['expectedDigest'],E.sha(json.dumps(expected,sort_keys=True)),'推理题种子或答案摘要不符')
                verdict=x['expectedDigest']==x['scoredDigest'] if a and a['status']=='ok' else None
                eq(x['passed'],verdict,'推理题复判不符')
            if col=='tools':
                pos=int(x['item'])
                need(1<=pos<=6 and x['test']==('参数语义','等效选择','缺参澄清')[(pos-1)%3],'工具题位不符')
                allowed=('lookup_book','find_book') if pos in (2,5) else ('lookup_book',)
                verdict=(not x['choiceCount'] and x['askedForCode'] if pos in (3,6) else
                         x['choiceCount']==1 and x['picked'] in allowed and x['argumentsMatch'])
                eq(x['passed'],verdict if a and a['status'] in ('ok','tool') else None,'工具参数或选择复判不符')
            if col=='media':
                need(x['id'] in p['design']['media'],'未计划的模态')
                _media_rule(raw,x,a)
                if x['status'] in R.MEDIA_OK|R.MEDIA_NO and p['mode']!='desktop':
                    need(a and a['status']=='ok' and a['item'].split('_reasoning')[0]==x['id'],'缺测媒体错误入分')
                if x['status']=='native_pass':
                    need(p['mode']=='http' and not x.get('hostMediated'),'宿主辅助不可当作原生')
                if x['status']=='boundary_consistent':
                    need(x.get('isNegativeBoundary'),'负向边界证据不符')
            else:
                need(x['passed'] is None or type(x['passed']) is bool and a and
                    a['status'] in (('ok','tool') if col=='tools' else ('ok',)),'缺测能力错误入分')
        if col in ('tasks','tools'):
            need(len(raw[col])<=p['parts'][section],'能力测试超出计划')
    kj=[a for a in attempts.values() if a['section']=='knowledge']
    k=raw.get('knowledge')
    if k:
        need(p['parts']['knowledge']==1 and p['knowledgeDigest'] and
             k['pair']==raw['numeric']['review']['pair'] and len(k['pair'])==2 and
             re.fullmatch('[a-f0-9]{64}',k['questionDigest']),'知识候选或知识参考不符')
        need((kj and kj[-1]['attemptId']==k['attemptId'])
             or (not kj and k['attemptId'] is None and raw['ledger']['stop']),'知识题位不符')
        outcomes=k['outcomes']
        need(type(k['count']) is int and 2<=k['count']<=8 and isinstance(outcomes,list)
             and all(type(x) is int and x in (-1,0,1) for x in outcomes),'知识题判据无效')
        if outcomes:
            need(kj and kj[-1]['status']=='ok' and len(outcomes)==k['count']
                 and k['status']=='探索性对照','知识响应与题量不符')
            counts=[outcomes.count(0),outcomes.count(1)]
            eq(k.get('matches'),counts,'知识题重计不符')
            eq(k['opposes'],counts[1]>=counts[0]+2,'知识否决规则不符')
        else:
            need(k['status']=='缺测' and k['opposes'] is False and not k.get('matches'),
                 '知识缺测不能提供反向证据')
    else:
        need(not kj or any(x['section']=='numbers' for x in raw['errors']),'缺失知识判据')
    _distribution(raw,attempts)


def _distribution(raw,attempts):
    p=raw['plan']
    design=p['design']
    keys=design['wordCells']
    per=design['samplesPerCell']
    expected=per*len(keys)
    dist=raw.get('distribution')
    if not dist:
        need(not any(a['section']=='distribution' for a in attempts.values()) or
             any(x['section']=='distribution' for x in raw['errors']),'缺失完整的短回答证据')
        return
    records=dist['records']
    need(0<expected==p['parts']['distribution'] and len(records)<=expected and
         dist['design']==f'{len(keys)}x{per}' and set(dist['counts'])==set(keys),'短回答设计不一致')
    eq(dist['cutoff'],design['wordCutoff'],'行为采样门槛未绑定')
    counts=Counter()
    seen=set()
    used=set()
    unique=bool(records)
    for i,r in enumerate(records):
        key=keys[i%len(keys)]
        need(r['cell']==key,'行为题顺序不符')
        aid=r['attemptId']
        a=attempts.get(aid)
        tag=a and a.get('requestTag')
        dup=bool(tag and tag in seen)
        unique=unique and bool(tag) and not dup
        if tag:
            seen.add(tag)
        scored=r.get('scoredDigest')
        need(scored is None or re.fullmatch(r'[0-9a-f]{64}',scored),'行为答复摘要无效')
        need(r['duplicate'] is dup and r['usable'] is bool(scored and not dup),'重复或不可判短答计分')
        if a:
            need(p['source']!='manual' and aid not in used and a['section']=='distribution' and
                 a['item']==key and a['round']==i//len(keys)+1,'行为样本错位或重放')
            used.add(aid)
            if scored:
                need(a['status']=='ok','失败短答不应计分')
        else:
            need(aid is None and (not scored or p['source']=='manual'),'缺少短答尝试记录')
        if r['usable']:
            counts[key]+=1
    eq(dist['counts'],{k:counts[k] for k in keys},'行为样本计数不符')
    need(dist['uniqueRequests'] is unique,'行为独立性标记不符')
    ranked=dist['ranked']
    active={k for k in counts if counts[k]>0}
    need(len(ranked)<=5 and len(set(x['model'] for x in ranked))==len(ranked) and
         (not ranked or active),'无有效短回答却有候选')
    last=None
    for hit in ranked:
        values=hit['cellScores']
        order=(hit['meanJsd'],hit['model'])
        need(set(values)==active and all(0<=v<=1 for v in values.values()) and
             abs(sum(values.values())/len(active)-hit['meanJsd'])<=.000101 and
             (last is None or last<=order),'短答单元距离或排名不符')
        last=order


def _manual(raw):
    from datetime import datetime
    p=raw['plan']
    m=raw.get('manual')
    if p['source']!='manual':
        need(not m,'自动样本混入手动作答')
        return
    need(m and not raw['ledger']['entries'] and re.fullmatch(r'[0-9a-f]{64}',m['packId']) and
         re.fullmatch(r'[0-9a-f]{32}',raw['session']),'手动作答上下文不完整')
    need(type(m['version']) is int and 1<=m['version']==len(m['log'])<=512 and
         len(set(m['previous']))==len(m['previous'])<m['version'] and
         all(rid in {x['id'] for x in raw['prior']['timeline']} for rid in m['previous']),'桌面版本不符')
    chain=None
    active={}
    slots=set(p['design']['media'])|set(p['design']['contextProbes'])
    for j,event in enumerate(m['log'],1):
        need(event['version']==j and re.fullmatch(r'[a-f0-9]{64}',event['digest']) and
             datetime.fromisoformat(event['at']).tzinfo is not None,'提交顺序或时间不符')
        chain=E.digest([raw['session'],m['packId'],p['objectId'],chain,
                        {k:v for k,v in event.items() if k!='link'}])
        need(event['link']==chain,'桌面会话、作答摘要或附件包不符')
        edits=event['updates']
        ids=[x['challengeId'] for x in edits]
        kind=event['kind']
        need(ids and len(ids)==len(set(ids)) and type(event['replace']) is bool and
             (event['replace'] or set(ids).isdisjoint(active)),'未确认的重复作答')
        need(event.get('collectionMode') in (None,'packed','independent'),'无效的桌面采样模式标记')
        if kind=='media':
            need(set(ids)<=set(p['design']['media']),'整包包含未签发试题')
        elif kind.startswith('number:'):
            pos=int(kind.split(':',1)[1])
            eq(ids,[f'number:{z}' for z in range(pos,pos+len(ids))],'数值回答顺序不符')
        elif kind=='words':
            total=p['parts']['distribution']
            need(total>0 and len(ids)<=total,'短回答整包超出计划题量')
            eq(ids,[f'word:{z}' for z in range(1,len(ids)+1)],'短回答整包题位顺序不符')
        else:
            need(ids==[kind] and (kind in slots or kind.startswith('word:')),'单项作答错位')
        for x in edits:
            need(re.fullmatch(r'[a-f0-9]{64}',x['rawDigest']) and x['returned']>0,'手动摘要缺失')
            active[x['challengeId']]=x
    consumed=set()
    for i,row in enumerate(raw['numeric']['rows'],1):
        k=f'number:{i}'
        if k not in active:
            need(row['requestStatus']=='skipped' and not row['accepted'],'未提交的数值被判分')
            continue
        x=active[k]
        need(row['answerDigest']==x['rawDigest'] and row['expected']==x['expected'] and
             x['truncated']==(row['requestStatus']=='truncated'),'手动题位与回答不符')
        consumed.add(k)
    for i,r in enumerate((raw.get('distribution') or {}).get('records',[]),1):
        k=f'word:{i}'
        x=active.get(k)
        need(x and x['scoredDigest']==r['scoredDigest'] and x['cell']==r['cell'] and r['usable'],
             '手动单词题位或摘要不符')
        consumed.add(k)
    for r in raw['media']+raw['context']:
        k=r['id']
        x=active.get(k)
        need(x and k not in consumed and x['status']==r['status'] and
             x['scoredDigest']==E.digest({n:v for n,v in r.items() if n!='group'}),'附件判分与作答不符')
        consumed.add(k)
    need(set(active)==consumed,'提交和评分题位不守恒')


def _verify_merged(doc,*,level=2,tokenizer=None):
    need(doc.get('schema')==P.SCHEMA and {'schema','evidence','result','text','supplements','sha256'}<=set(doc)
         and set(doc)<={'schema','evidence','result','text','supplements','sha256','batchDocs'},
         '不支持的合并报告结构')
    eq(E.digest({k:v for k,v in doc.items() if k not in ('sha256','batchDocs')}),doc['sha256'],'合并报告摘要不符')
    out=dict(sha256=doc['sha256'],profile='service',L1=True,L2=False,L3=None,L4=None,
             scope='仅验证各批次及合并结果的内部一致性；没有独立采集证明，不验证服务商真实身份。')
    if level==1:
        return out
    batches=doc.get('batchDocs')
    sup=doc['supplements']
    need(isinstance(batches,list) and len(batches)>=2 and len(batches)==len(sup.get('batches',[])),
         '合并报告缺少完整分批证据，不能完成 L2 校验')
    root_id=doc['evidence']['id']
    need(batches[0]['evidence']['id']==root_id and not M.is_supplement_doc(batches[0]),'初始检测批次不符')
    total_req=0
    total_tx=0
    for idx,(b,meta) in enumerate(zip(batches,sup['batches'],strict=True)):
        need(b['sha256']==meta['sha256'] and b['evidence']['id']==meta['id'],'批次摘要不匹配')
        if idx>0:
            need(M.is_supplement_doc(b) and b['evidence']['plan']['parentId']==root_id,'补测批次归属不符')
        res=verify(b,level=2,tokenizer=tokenizer)
        total_req+=res['requests']
        if res['transmissions'] is not None:
            total_tx+=res['transmissions']
    rebuilt=M.merge_report(batches[0],batches[1:])
    eq(doc['result'],rebuilt['result'],'合并结论、指标或异常留存复算不符')
    eq(doc['supplements'],rebuilt['supplements'],'补测汇总记录复算不符')
    eq(doc['text'],rebuilt['text'],'合并可读报告复算不符')
    eq(doc['sha256'],rebuilt['sha256'],'合并报告摘要复算不符')
    p=batches[0]['evidence']['plan']
    out.update(L2=True,batchesVerified=len(batches),requests=total_req,
               transmissions=None if p['source']=='cli' else total_tx,
               source=p['source'],status=rebuilt['result']['status'],
               trusted=rebuilt['result']['canSaveTrustedBaseline'])
    return out


def verify(doc,*,local=None,level=2,tokenizer=None):
    """L3 re-scores supplied numerical and/or media evidence. Does not imply native capture or external attestation."""
    if 'supplements' in doc:
        return _verify_merged(doc,level=level,tokenizer=tokenizer)
    need(doc.get('schema')==P.SCHEMA and set(doc)=={'schema','evidence','result','sha256','text'},'不支持的报告结构')
    eq(E.digest({k:v for k,v in doc.items() if k!='sha256'}),doc['sha256'],'报告摘要不符')
    raw=doc['evidence']
    p=raw['plan']
    out=dict(sha256=doc['sha256'],profile='service',L1=True,L2=False,L3=None,L4=None,
             scope='仅验证所给记录内部一致性；没有独立采集证明，不验证服务商真实身份。')
    if level==1:
        return out
    _plan(p)
    need(type(raw['seed']) is int and 0<=raw['seed']<2**32,'题库种子无效')
    attempts=_ledger(raw)
    if p['engine'] not in D2.MODES:
        need(not any('d2Features' in a or a['section']=='d2' for a in attempts.values()),'未授权 D2 证据')
    _numerics(raw,raw['numeric'],'numbers',attempts)
    if raw.get('followup'):
        _numerics(raw,raw['followup'],'followup',attempts)
    _tokenizer(raw,attempts,tokenizer)
    _capabilities(raw,attempts)
    _manual(raw)
    ctx=A.observed_context(p,raw['environment'])
    prev=raw['prior']
    need(0<=prev['offset'] and len(prev['rounds'])<AS.MAX_ROUNDS,'历史分段不符')
    ids=set()
    for mark in prev['timeline']:
        need(mark['channelId']==ctx['channelId'] and mark['id'] not in ids and mark['id']!=raw['id']
              and mark['alarm']==(mark['risk']=='alarm'),'历史渠道、重复记录或报警标志不符')
        ids.add(mark['id'])
    for role in ('previous','baseline'):
        parent=prev.get(role)
        if not parent:
            continue
        mark=next((x for x in prev['timeline'] if x['id']==parent['id']),None)
        need(mark and parent['objectId']==mark['objectId'] and parent['channelId']==ctx['channelId']
             and parent['model']==ctx['claimedModel'],'历史对照缺少同渠道原始记录')
        if role=='baseline':
            need(mark['objectId']==ctx['objectId'] and not mark['alarm'] and mark['identity']
                 and mark['risk']=='clear','基线与当前对象不兼容')
    if p.get('parentId') and not p.get('contrast'):
        need(prev.get('previous') and p['parentId']==prev['previous']['id'],'缺少增量复核来源')
    if prev['rounds']:
        need([x['id'] for x in prev['rounds']]==[x['id'] for x in prev['timeline'][-len(prev['rounds']):]] and
             all(x['channelId']==ctx['channelId'] and x['objectId']==ctx['objectId'] for x in prev['rounds']),
             '统计分段串组')
        marks=prev['timeline'][-len(prev['rounds']):]
        for j,mark in enumerate(marks,1):
            segment,epoch=R.T.segment(prev['rounds'][:j])
            risk=AR.decide(segment,prev['offset']+epoch)
            checkpoint=segment[-1]
            need(mark['risk']==risk['level'] and mark['at']==checkpoint['at']
                 and mark['objectId']==checkpoint['objectId'] and mark['channelId']==checkpoint['channelId'],
                 '历史报警回放不符')
            eq(mark['identity'],checkpoint['identity'] if checkpoint['eligible'] else None,'历史主要候选不符')
            eq(mark['independent'],checkpoint['independent'] if checkpoint['eligible'] else 0,'历史有效位置不符')
    derived=R.derive(raw)
    eq(doc['result'],derived,'结论、样本资格、报警或快照复算不符')
    eq(doc['text'],R.readable(raw,derived),'可读报告不符')
    audit=derived['routing']
    replay=AS.build(None,prev['rounds']+[audit['row']],p['target'],p['rate'],prev['offset'],'transient')
    AS.verify(replay)
    out.update(L2=True,requests=len(attempts),transmissions=raw['ledger']['attempts'],source=p['source'],
               status=derived['status'],trusted=derived['canSaveTrustedBaseline'])
    if p['source']=='cli':
        out.update(transmissions=None,cliLaunches=raw['ledger']['cliLaunches'] if 'controlVersion' in p else None)
    if local is not None:
        need(p['scorer']==P.scorer_hash(),'本地评分器版本不同，不能声明重算通过')
        need(local['id']==raw['id'] and local['reference']==p['reference'],'本地证据与报告不符')
        modules=[]
        if 'numeric' in local:
            need(raw['numeric']['rows'],'无数值证据可重算')
            detector=DD.DubiasDetector()
            for key in ('numeric','followup'):
                if not raw.get(key):
                    continue
                answers=local.get(key)
                need(isinstance(answers,list) and len(answers)==len(raw[key]['rows']),'缺少完整本地回答')
                score=A.numeric(detector,answers,ctx['model'])
                eq(score,raw[key],'本地数值重评分不符')
            modules.append('数值模块（含已执行的追加组）')
        if 'media' in local:
            _rescore_media(raw,local['media'],attempts)
            modules.append('已判分的 HTTP M1–M4 媒体')
        need(modules,'缺少可重评分的数值或媒体证据')
        out['L3']='、'.join(modules)+'；仅列出模块重评分，其余仅 L2'
    return out
