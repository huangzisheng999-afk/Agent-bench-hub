"""Local-only inspector for Agent Bench's Copy redacted record envelope."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent/'app'))
import six_checks as S


def expect(condition, message):
    if not condition:
        raise ValueError(message)


def verify_version(r):
    """Replay screening gates, not identity or authenticity of provider responses."""
    import version_verifier as V
    v, a, s = r['versionReview'], r['audit'], r['sampling']
    seq, pair = r['challengeEvidence'], v['pair']
    size, cap = len(seq), s['numericBudget']
    current=v['version']==V.VERSION
    expect((current or v['version']==V.LEGACY_VERSION) and v['method']=='shared-rerank-v2', '精鉴算法不匹配')
    expect(type(cap) is int and cap in V.BUDGETS and 3<=size<=cap and size%3==0 and
           size==s['numericUsed']==r['samplesRequested'], '精鉴数值预算不符')
    expect([d['index'] for d in seq]==list(range(size)), '精鉴题号不连续')
    expect(len(pair) in (0,2) and len(set(pair))==len(pair) and
           [d['model'] for d in v['references']]==pair, '精鉴候选不符')
    expect(len(v['batches'])==len(a['batchTops'])==len(a['batches'])==size//3, '精鉴批数不符')
    expect(r['calibration']['mode']=='rerankedTriplets' and r['calibration']['tau']==v['tau']
           and not v['calibratedOpenSet'], '精鉴校准不符')
    for i,(row, top, entry) in enumerate(zip(v['batches'],a['batchTops'],a['batches'])):
        if row is not None:
            if current:
                import math
                signals=row['signals']
                expect(len(signals)==3 and all(
                    sig['winner']==d['winner'] and sig['margin']==d['margin']
                    and math.isfinite(sig['excess']) and sig['margin']>=0
                    for sig,d in zip(signals,seq[3*i:3*i+3])), '精鉴单题信号不符')
            expect(row['outsiders']==[d['winner'] for d in seq[3*i:3*i+3] if d['winner'] not in pair],
                   '精鉴第三来源证据不符')
            expect(row['top']==top and row['margin']==entry['margin'] and entry['decision']=='scored'
                   and len(row['distances'])==2 and all(x>=0 for x in row['distances'])
                   and set(row['strong'])<=set(pair) and len(row['strong'])<=3, '精鉴批次不符')
        else:
            expect(entry['decision']!='scored', '精鉴批次缺失')
    entries=a['observations']
    spare=s['refillLimit'] if current else 0
    used=s['refillUsed'] if current else 0
    expect(type(spare) is int and spare in (0,V.refill_limit(dict(versionBudget=cap,versionRefill=True)))
           and 0<=used<=spare and (not used or not r['simulated']), '精鉴补采预算不符')
    numbers=[e for e in entries if e['stage'].startswith('数值 · ')]
    slots={}
    for entry in numbers:
        tag=entry['stage'].split(' · ',1)[1]
        slot=tag.removeprefix('补')
        expect(slot in {f'{i//3+1}.{i%3+1}' for i in range(size)},'精鉴题位不符')
        if slot!=tag:
            expect(slots.get(slot) in ('timeout','truncated'), '不允许替换该样本')
        else:
            expect(slot not in slots, '禁止重复初采')
        slots[slot]=entry['status']
    expect(used==len(numbers)-len(slots) and s['numericRequests']==len(numbers)<=size+used
           and len(entries)-s['numericRequests']<=int(s['knowledgeEnabled']), '精鉴采样计数不符')
    expect(a['requests']==len(entries)<=a['limit']==cap+spare+int(s['knowledgeEnabled'])
           and [e['index'] for e in entries]==list(range(1,len(entries)+1)), '精鉴请求不符')
    changed=len({e['modelGroup'] for e in entries if 'modelGroup' in e})>1
    expect(changed==v['nameChanges'], '响应标识计数不符')
    kb=v['knowledge']
    hits=kb.get('matches',[0,0])
    expect(0<=kb['count']<=8 and sum(hits)<=kb['count'] and kb['opposes']==(hits[1]>=hits[0]+2)
           and (not kb['count'] or s['knowledgeEnabled'] and not r['simulated']), '差异题计数不符')
    quality=V.quality_of(seq)
    issue=''
    if r.get('source')=='http' and 'collectionQuality' in r:
        q=r['collectionQuality']
        expect(q['collected']==size and 0<=q['unique']<=q['identified']<=size and
               q['fixture']==sum(S.FE.fixture_match(d) for d in seq) and
               all(type(q[k]) is int and 0<=q[k]<=size for k in ('missingModel','wrongProtocol','unknownTerminal'))
               and type(q['changed']) is bool,'来源计数不符')
        issue=S.FE.collection_issue(q)
        quality=quality or issue
        if issue:
            expect(not r['independentCount'] and not r['canSnapshot']
                   and all(not x['independent'] and not x['canAuditRouting'] for x in r['samples']),
                   '来源不足的诊断样本不能确证')
    incomplete=cap>=30 and size<cap and not r['simulated']
    state,reason=V.decide(v,quality,changed)
    if incomplete:
        state,reason='insufficient','路由审计未完成，禁止确认单一版本'
    expect(v['status']==state and v['reason']==reason, '无法复核版本证据')
    if state=='supported':
        expect(len(slots)==size and pair[0]==r['topMatches'][0]['model'] and
               all(x=='ok' for x in slots.values()), '精鉴首选或采样不符')
    claim=r.get('claimedRef')
    exact=S.FE.exact_claim(r['claimedModel'],claim) if 'context' in r else bool(claim and r['claimedModel'].lower().split('/')[-1]==claim.lower().split('/')[-1])
    if current:
        replay=V.summarize(v,quality,changed,incomplete)
        expect(v['identity']==replay['identity'], '无法复核主要版本')
        expect(v['routing']==replay['routing'], '无法复核混用检测')
        verdict,label,_=V.result_for(v,claim,exact)
        safe=V.allow_snapshot(v,exact) and ('context' not in r or pair[0]==claim)
        if 'versionAudit' in r:
            import audit_sessions as sessions
            doc = r['versionAudit']
            sessions.verify(doc)
            if doc['source']=='live' and 'collectionQuality' in r:
                expect(bool(issue)==bool(doc.get('diagnosticOnly')),'来源与审计资格不符')
            row = doc['rounds'][-1]
            if not quality and v['status'] not in ('outside','insufficient') and pair:
                expect([(x['winner'],x['runner'],x['margin']) for x in row['signals']]==
                       [(d['winner'],d['runnerUp'],d['margin']) for d in seq if d['winner']!=pair[0]],
                       '反向候选与单题排名不符')
            expect(row['identity']==v['identity']['model'] and row['batchStatus']==v['routing']['status']
                   and row['primary']==(pair[0] if pair else None) and row['planned']==cap
                   and row['requested']==len(numbers) and row['refills']==used
                   and row['valid']==r['samplesValid'] and row['attempts']==len(entries)
                   and (not r['simulated'] or doc['source']=='simulation'), '本轮与累计证据不符')
            safe = safe and sessions.snapshot_safe(doc)
    else:
        verdict,label,_=V.verdict_for(state,pair,claim,exact)
        safe=state=='supported' and exact
    expect(r['verdict']==verdict and r['verdictLabel']==label and
           r['canSnapshot']==safe, '精鉴判定或快照状态不符')


def verify(envelope, *, local=None, level=2):
    """Check the supplied record, without starting the desktop or contacting a service."""
    if envelope.get('schema')=='bench-service-1':
        from fingerprint_verify import verify as inspect_service
        return inspect_service(envelope,local=local,level=level)
    if local is not None:
        raise ValueError('旧报告不具备本地重算绑定')
    body=envelope['record']
    key=hashlib.sha256(body.encode('utf-8')).hexdigest()
    expect(envelope['sha256']==key,'记录摘要不匹配')
    r=json.loads(body)
    expect(S.digest(r)==key,'记录未采用规范格式')
    if r.get('version')=='ab-audit-3':
        import audit_sessions
        audit_sessions.verify(r)
        return dict(sha256=key, profile='audit', risk=r['risk']['level'], rounds=len(r['rounds']))
    expect(r['schema']==S.VERSION,'版本不支持')
    expect([x['name'] for x in r['checks']]==list(S.NAMES),'五项清单不完整')
    out=dict(sha256=key,profile=r['profile'],simulated=r['simulated'],verdict=r['verdict'],
             source=r['referenceSource'],checks=[x['value'] for x in r['checks']])
    if r['engine']=='dubias':
        seq=r['challengeEvidence']
        six = r['profile']=='six'
        version = r['profile']=='version'
        valid = sum(S._row_valid(x) for x in seq) if six or version else sum(bool(x['accepted']) for x in seq)
        expect(valid==r['samplesValid'],'数值计数不符')
        reason = S.number_quality(seq, min_valid=S.SIX_CHECKS_MIN_VALID if six else 3)
        partial = six and valid < len(seq)
        expected_quality = reason or ('partial' if partial else 'ok')
        if version:
            from version_verifier import quality_of
            expected_quality = quality_of(seq) or 'ok'
            verify_version(r)
            out['versionStatus']=r['versionReview']['status']
            if 'versionAudit' in r:
                out['auditRisk']=r['versionAudit']['risk']['level']
            if 'routing' in r['versionReview']:
                out['routingStatus']=r['versionReview']['routing']['status']
        expect(r['calibration']['quality']==expected_quality,'数列质量不符')
        if six and (reason or partial or any(x.get('raw_out_of_range_count',0) for x in seq)):
            expect(r['verdict']!='MATCHED_CLAIMED' and not r.get('canSnapshot'), '异常样本不能确认身份或保存快照')
        expect(len(seq)<=r['samplesRequested'],'超出预期题数')
        if len(seq)>=3 and r.get('rankMargin') is not None:
            t=r['topMatches']
            expect(round(t[0]['score']-t[1]['score'],5)==r['rankMargin'],'首批分差不符')
        out['comparableLocalBank']=r['referenceDigest']==S.ref_hash(S.DD.SHARED_DETECTOR_PATH)
        out['validNumbers']=r['samplesValid']
    if r['profile']=='six':
        a=r['audit']
        entries=a['observations']
        extra=(r.get('specificAudit') or {}).get('observations',[])
        more=a.get('extraLimit',0)
        expect(len(entries)==a['requests']<=a['limit']<=37+more,'请求预算或计数不符')
        if extra or more:
            base=a['mainRequests']
            expect(len(extra)<=more and base+len(extra)==len(entries) and base<=a['mainLimit']<=37,
                   '附加检测预算或计数不符')
            expect([(x['stage'],x['status']) for x in entries[base:]]==
                   [(x['stage'],x['status']) for x in extra], '附加检测记录不符')
        expect([x['index'] for x in entries]==list(range(1,len(entries)+1)),'请求流水不连续')
        expect(len(a['batches'])==2 and len(seq)==6,'两批题目不完整')
        for i,b in enumerate(a['batches']):
            scores=b['top']
            expect(a['batchTops'][i]==(scores[0]['model'] if scores else ''),'批次首选不符')
            if len(scores)>=2:
                expect(round(scores[0]['score']-scores[1]['score'],5)==b['margin'],'批次分差不符')
        expect(bool(all(a['batchTops']) and a['batchTops'][0]!=a['batchTops'][1])==a['batchConflict'],'批次比较不符')
        if r['verdict']=='SUSPECTED_ROUTING':
            families=[{S.family(x.get('winner')) for x in batch if x.get('shapeOk')}
                      for batch in (seq[:3],seq[3:])]
            tok=r['tokenizer']
            expect(not S.number_quality(seq) and len(families[0]&families[1])>=2,'缺少重复跨族证据')
            expect((not tok.get('baselineDrift') and tok.get('repeatChanges',0)>=2) or
                   len({S.family(x['winner']) for x in seq if x['margin']>=.35})>=2,'缺少辅助证据')
        if r['verdict']=='MATCHED_CLAIMED':
            expect(not S.number_quality(seq) and a['batchTops']==[r['claimedRef']]*2
                   and min(x['margin'] for x in a['batches'])>=.20,'无法复核两批相容')
        for col,index,expected in [('tasks',3,8),('tools',4,6)]:
            items=a[col]
            expect(len(items)==expected and all(type(x['passed']) in (type(None),bool) for x in items),'判分项不完整')
            graded=[x['passed'] for x in items if x['passed'] is not None]
            label='缺测过多' if len(graded)*2<expected else '通过'
            summary=f'{sum(graded)}/{len(graded)} {label}' if graded else '缺测'
            if len(graded)*2<expected:
                expect(r['checks'][index]['level']=='异常','缺测等级不符')
            expect(summary==r['checks'][index]['value'],'通过数不符')
            out[col]=dict(passed=sum(graded),valid=len(graded),missing=expected-len(graded))
        kb=a.get('knowledge')
        if kb:
            expect(sum(x['match'] or 0 for x in kb['groups'])==kb['match'] and
                   sum(x['total'] for x in kb['groups'] if x['match'] is not None)==kb['valid']
                   and sum(x['total'] for x in kb['groups'])==kb['total'],'知识计数不符')
            out['knowledgeValid']=kb['valid']
        out['requests']=a['requests']
    return out


LEVEL_BOUNDARIES = {
    'L1': '仅核对报告 JSON 结构完整且 SHA-256 摘要未被修改，不重算规则与结论。',
    'L2': '按同版本规则复算计划、预算、计数、分批合并与结论均与摘要一致；合并报告若缺少任一 batchDocs 原批则拒绝通过 L2。',
    'L3': '仅在另行提供合法完整且参考库/评分器版本匹配的本机原始回答时，对明确列出的模块（数值 / HTTP M1–M4 媒体）重评分；未列出模块仍仅 L2。',
    'L4': '本机自测不可用（无第三方独立采集证明，不认证服务商真实身份或模型权重来源）。',
}


def main():
    parser=argparse.ArgumentParser(description='本地复核模型服务审计及兼容旧报告（仅限 L1/L2 及可选 L3，本机自测 L4 不可用，不访问服务商）。')
    parser.add_argument('report',type=Path)
    parser.add_argument('--level',type=int,choices=(1,2),default=2,help='综合报告：L1 仅摘要或 L2 规则与分批复算')
    parser.add_argument('--local-evidence',type=Path,help='可选：提供合法完整的本地数值或 HTTP 媒体回答用于对应模块 L3 重评分')
    args=parser.parse_args()
    try:
        envelope=json.loads(args.report.read_text(encoding='utf-8-sig'))
        local=json.loads(args.local_evidence.read_text(encoding='utf-8-sig')) if args.local_evidence else None
        result=verify(envelope,local=local,level=args.level)
        if result.get('profile')!='service':
            result.update(
                historyTier='pending',
                trusted=False,
                L3=None,
                L4=None,
                scope='历史待核 · 按原版规则核对内部一致性，缺少统一来源字段，不自动升格为可信基线，不提供 L3/L4。',
            )
        result['levelBoundaries']=dict(LEVEL_BOUNDARIES)
    except (KeyError,ValueError,TypeError,IndexError,AttributeError,OSError,RecursionError,ArithmeticError) as exc:
        print('复核未通过',str(exc)[:160],file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
