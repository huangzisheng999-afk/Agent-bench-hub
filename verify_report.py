"""Local-only inspector for Agent Bench's Copy redacted record envelope."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent/'app'))
import cache_experiment as CE
import six_checks as S


def expect(condition, message):
    if not condition:
        raise ValueError(message)


def verify(envelope):
    """Check the supplied record, without starting the desktop or contacting a service."""
    body=envelope['record']
    key=hashlib.sha256(body.encode('utf-8')).hexdigest()
    expect(envelope['sha256']==key,'记录摘要不匹配')
    r=json.loads(body)
    expect(S.digest(r)==key,'记录未采用规范格式')
    expect(r['schema']==S.VERSION,'版本不支持')
    expect([x['name'] for x in r['checks']]==list(S.NAMES),'六项清单不完整')
    out=dict(sha256=key,profile=r['profile'],simulated=r['simulated'],verdict=r['verdict'],
             source=r['referenceSource'],checks=[x['value'] for x in r['checks']])
    if r['engine']=='dubias':
        seq=r['challengeEvidence']
        expect(sum(bool(x['accepted']) for x in seq)==r['samplesValid'],'数值计数不符')
        expect(r['calibration']['quality']==(S.number_quality(seq) or 'ok'),'数列质量不符')
        expect(len(seq)<=r['samplesRequested'],'超出预期题数')
        if len(seq)>=3 and r.get('rankMargin') is not None:
            t=r['topMatches']
            expect(round(t[0]['score']-t[1]['score'],5)==r['rankMargin'],'首批分差不符')
        out['comparableLocalBank']=r['referenceDigest']==S.ref_hash(S.DD.SHARED_DETECTOR_PATH)
        out['validNumbers']=r['samplesValid']
    if r['profile']=='six':
        a=r['audit']
        entries=a['observations']
        expect(len(entries)==a['requests']<=a['limit']<=41,'请求预算或计数不符')
        expect([x['index'] for x in entries]==list(range(1,len(entries)+1)),'请求流水不连续')
        expect(len(a['batches'])==2 and len(seq)==6,'两批题目不完整')
        for i,b in enumerate(a['batches']):
            scores=b['top']
            expect(a['batchTops'][i]==(scores[0]['model'] if scores else ''),'批次首选不符')
            if len(scores)>=2:
                expect(round(scores[0]['score']-scores[1]['score'],5)==b['margin'],'批次分差不符')
        expect((a['batchTops'][0]!=a['batchTops'][1])==a['batchConflict'],'批次比较不符')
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
            summary=f'{sum(graded)}/{len(graded)} 通过' if graded else '缺测'
            expect(summary==r['checks'][index]['value'],'通过数不符')
            out[col]=dict(passed=sum(graded),valid=len(graded),missing=expected-len(graded))
        kb=a.get('knowledge')
        if kb:
            expect(sum(x['match'] or 0 for x in kb['groups'])==kb['match'] and
                   sum(x['total'] for x in kb['groups'] if x['match'] is not None)==kb['valid']
                   and sum(x['total'] for x in kb['groups'])==kb['total'],'知识计数不符')
            out['knowledgeValid']=kb['valid']
        cache=a['cache']
        expect([x['tag'] for x in cache['rows']]==[t for t,_ in CE.STAGES],'缓存对照顺序不符')
        meter=[dict(promptTokens=x['total'],cacheReadTokens=x['read'],failure=x['failure'],
                    cacheWriteTokens=x['write'],timedOut=x['failure']=='timeout') for x in cache['rows']]
        # Response identifiers are not included in the redacted record.
        if cache['state']!='changed':
            check=CE.summarize(meter)
            expect(all(cache[k]==check[k] for k in ('state','totalRead','totalInput','minGain','completed')),
                   '缓存对照不符')
        out['cache']=cache['state']
        out['requests']=a['requests']
    return out


def main():
    parser=argparse.ArgumentParser(description='本地校对六项记录。只复算结构化结果，不访问服务商。')
    parser.add_argument('report',type=Path)
    args=parser.parse_args()
    try:
        envelope=json.loads(args.report.read_text(encoding='utf-8-sig'))
        result=verify(envelope)
    except (KeyError,ValueError,TypeError,IndexError,AttributeError,OSError,RecursionError) as exc:
        print('复核未通过',str(exc)[:160],file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
