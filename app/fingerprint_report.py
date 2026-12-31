"""Deterministic service verdict from redacted facts. All presentation is downstream of this file."""
from __future__ import annotations

from collections import Counter
import statistics

import bench_tasks as BT
import audit_risk as AR
import audit_timeline as T
import fingerprint_analysis as A
import deepseek_d2 as D2
import fingerprint_evidence as E
import fingerprint_plan as P
import six_checks as SC

MEDIA_OK={'native_pass','host_pass','boundary_consistent'}
MEDIA_NO={'pipeline_suspect','capability_fail','unexpected_pass'}
ENV_OK={'clean','system_intact','retention_intact'}
UNAVAILABLE={'unavailable','not_attached','unsupported_by_client','unsupported_by_endpoint','truncated',
             'ungradable','refusal','not_tested','skipped','unknown','duplicate'}
LIMITS=['排名是当前库内相似性，不是身份概率或官方认证。',
        '采样覆盖可计算，实际检出能力尚未校准；未报警不能排除低比例混用。',
        'V2、V3 和版本复核共享数值样本，不能合并成多份独立证据。',
        '能力题仅反映当前链路和本题表现，不能据此推断服务商意图、降代或原生实现。']


def measure(items,total):
    ok=sum(x['passed'] is True for x in items)
    failed=sum(x['passed'] is False for x in items)
    missing=total-ok-failed
    return dict(planned=total,tested=ok+failed,passed=ok,failed=failed,missing=missing,
        status='not_tested' if not total else 'check' if failed else 'incomplete' if missing else 'observed')


def outcomes(raw):
    p=raw['plan']
    design=p['design']
    policy=p['parts']
    rows={}
    attempts={a['attemptId']:a for a in raw['ledger']['entries']}
    duplicate=A.repeated_attempts(raw)
    for section,key in (('reasoning','tasks'),('tools','tools')):
        items=[]
        tests=BT.NAMES if section=='reasoning' else {str(i+1):x for i,x in enumerate(('参数语义','等效选择','缺参澄清')*2)}
        indexed={(x['group'],x['item']):x for x in raw[key]}
        if policy[section]:
            for rnd in range(1,design['rounds']+1):
                for item in P.round_items(design['slots'],section,rnd):
                    label=tests[item]
                    x=dict(indexed.get((rnd,item),dict(group=rnd,item=item,test=label,passed=None)))
                    if x.get('attemptId') in duplicate:
                        x.update(status='duplicate',passed=None)
                    elif x['passed'] is None:
                        a=attempts.get(x.get('attemptId'))
                        x['status']=('ungradable' if a and a['status']=='ok' else a['status'] if a else 'skipped')
                    items.append(x)
        rows[section]=dict(measure(items,policy[section]),items=items)
    for section,which in (('media','media'),('context','contextProbes')):
        items=[]
        indexed={(x['group'],x['id']):x for x in raw[section]}
        for rnd in range(1,design['rounds']+1):
            for name in P.round_items(design['slots'],section,rnd):
                x=indexed.get((rnd,name),dict(group=rnd,id=name,status='not_tested'))
                if section=='context':
                    dup_slots=[a['item'] for aid,a in attempts.items() if aid in duplicate and
                               a['section']==section and a['round']==rnd and a['item'][:2]==name[:2]]
                    if any(not item.startswith('c2_cache_') for item in dup_slots):
                        x=dict(x,status='duplicate')
                    if name=='c2_drift' and any(item.startswith('c2_cache_') for item in dup_slots):
                        x=dict(x,cacheStatus='unavailable')
                elif x.get('attemptId') in duplicate:
                    x=dict(x,status='duplicate')
                s=x['status']
                if s in UNAVAILABLE:
                    passed=None
                elif section=='media':
                    passed=True if s in MEDIA_OK else False if s in MEDIA_NO else None
                else:
                    passed=s in ENV_OK
                items.append(dict(x,passed=passed))
        rows[section]=dict(measure(items,len(items)),items=items)
    rows['context']['cacheMissing']=bool(p['options']['deepCacheCheck'] and 'c2_drift' in design['contextProbes']
                          and any(x['id']=='c2_drift' and x.get('cacheStatus') not in ('hit','miss')
                                  for x in rows['context']['items']))
    rows['media']['notApplicable']=len(p['excluded'])*design['rounds']
    rows['media']['profileMatched']=p['matched']
    rows['media']['hostAssisted']=sum(x['status']=='host_pass' for x in rows['media']['items'])
    rows['media']['native']=sum(x['status']=='native_pass' and x['id']!='primitives' for x in rows['media']['items'])
    rows['media']['boundary']=sum(x['status']=='boundary_consistent' for x in rows['media']['items'])
    return rows


def task_key(raw,ctx):
    d=raw['plan']['design']
    # Numeric wire metadata may not be present on a tasks-only retest. Compare
    # only the shared task protocol/environment, with the original seed and budget.
    env=raw['environment']
    wires=sorted({a.get('wireTag','') for a in raw['ledger']['entries']
                  if a.get('section') in ('tools','reasoning') and a['status'] in ('ok','tool')})
    return E.digest([ctx[k] for k in ('channelId','group','claimedModel','protocol','reasoning',
                                      'scorer','reference','contextMode')]+
                    [raw['seed'],d['taskVersion'],d['rounds'],1024,256,d['concurrency'],
                     raw['plan']['binding']['deploymentId'],env['modelTag'],env['deploymentTag'],wires])


def comparable_tasks(raw,key):
    duplicates=A.repeated_attempts(raw)
    return [x for x in raw[key] if x.get('attemptId') not in duplicates]


def compare(raw,ctx,identity,tok,previous):
    empty=dict(comparable=False,reference=None,label='缺少可比较证据',changes=[],paired={})
    if not previous or previous['channelId']!=ctx['channelId'] or previous['model']!=ctx['claimedModel']:
        return empty
    out=dict(empty,reference=previous['id'])
    changes=[]
    count=0
    pairs={}
    if previous['objectId']==ctx['objectId']:
        if identity['primary'] and previous['primary']:
            count+=1
            if previous['primary']!=identity['primary']:
                changes.append('主要候选变化')
        if tok['stable'] and previous['tokenizer']:
            count+=1
            if tok['nearest']!=previous['tokenizer']:
                changes.append('最接近词表变化')
    if (task_key(raw,ctx)==previous['taskKey'] and not raw['environment']['changed'] and
            not raw['environment']['responseConflict'] and previous.get('taskComparable',True)):
        for key in ('tasks','tools'):
            a,b=previous[key],comparable_tasks(raw,key)
            if a and b:
                old={(x['group'],x['item']):x for x in a}
                paired=[old.get((x['group'],x['item']),dict(test='',passed=None)) for x in b]
                diff=SC.compare_trials(paired,b)
                if diff['pairs']:
                    pairs[key]=diff
                    count+=diff['pairs']
                    if diff['lost'] or diff['gained']:
                        changes.append(('推理' if key=='tasks' else '工具')+'同题表现变化')
    if count:
        out.update(comparable=True,label='、'.join(changes) if changes else '可比项未见变化',
                   comparableItems=count,changes=changes,paired=pairs)
    return out


def describe_history(history,current,at):
    # This layer is descriptive. Cross-environment observations are NEVER passed to risk.decide.
    seq=history+[current]
    transitions=[]
    for before,after in zip(seq,seq[1:]):
        if before['objectId']!=after['objectId']:
            transitions.append(dict(before=before['objectId'],after=after['objectId'],
                                  interval=[before['at'],after['at']],kind='environment'))
    eligible=[dict(x,eligible=bool(x['identity']),warnings=[]) for x in seq]
    trend=T.events(eligible)
    trend['riskPeriodicity']=T.recurring([x['risk'] if x['independent'] else None for x in seq])
    alarms=[x for x in seq if x['alarm']]
    levels=('insufficient','outside','clear','weak','isolated','persistent','watch','alarm')
    peak=max((x['risk'] for x in seq),key=levels.index)
    position=0
    first=None
    for x in seq:
        position+=x['independent']
        if x['alarm'] and first is None:
            first=position
    return dict(count=len(seq),currentAt=at,transitions=transitions,trend=trend,peak=peak,
        ever=bool(alarms),firstAt=alarms[0]['at'] if alarms else None,lastAt=alarms[-1]['at'] if alarms else None,
        firstPosition=first,positions=position,scope='同渠道同声明；跨环境仅观察，不合并统计')


def audit_row(raw,ctx,samples,facts):
    p=raw['plan']
    attempts=[a for a in raw['ledger']['entries'] if a['section']=='numbers']
    n=sum(s['canAuditRouting'] for s in samples)
    eligible=bool(facts['eligible'] and n==p['design']['numbers'] and n>=6 and ctx['source']=='http'
                  and not raw['referenceChanged'])
    warnings=[]
    if raw['environment']['changed']:
        warnings.append('本轮部署或标识变化')
    if n!=p['design']['numbers']:
        warnings.append('独立样本不足')
    if any(a['status']!='ok' for a in attempts):
        warnings.append('数值采样有失败或补采')
    if facts['reason']:
        warnings.append(facts['reason'])
    return dict(facts,id=raw['id'],at=raw['at'],objectId=ctx['objectId'],channelId=ctx['channelId'],
        valid=sum(E.row_valid(x) for x in raw['numeric']['rows']),duplicates=sum(s['duplicate'] for s in samples),
        eligible=eligible,independent=n,planned=p['design']['numbers'],attempts=len(attempts),warnings=warnings)


def auxiliary_samples(raw,ctx):
    """Samples for all other responses, including superseded attempts. Never counted as numeric positions."""
    scored={s['attemptId'] for s in raw['numeric']['rows']}
    dist={r['attemptId']:r for r in (raw.get('distribution') or {}).get('records',[])}
    tasks={r.get('attemptId'):r for k in ('tasks','tools','media') for r in raw[k]}
    extra=[]
    repeated=A.repeated_attempts(raw)
    for a in raw['ledger']['entries']:
        aid=a['attemptId']
        if aid in scored or a['kind'] in ('upload','cleanup'):
            continue
        d=dist.get(aid,{})
        t=tasks.get(aid,{})
        usable=(a['status'] in ('ok','tool') and d.get('usable',True)
                and t.get('passed',True) is not None and t.get('status') not in UNAVAILABLE
                and a['section']!='numbers')
        tag=a.get('requestTag')
        replay=bool(d.get('duplicate') or aid in repeated)
        independent=bool(a['section']!='d2' and usable and tag and a.get('modelTag') and ctx['source']=='http' and
                         not raw['environment']['changed'] and not a.get('nameConflict') and not replay
                         and not a.get('terminalUnreported') and not a.get('protocolMismatch'))
        extra.append(dict(sampleId=E.digest([raw['id'],aid,ctx['objectId']]),runId=raw['id'],attemptId=aid,
            challengeId=a['logicalId'],source=ctx['source'],objectId=ctx['objectId'],session=raw['session'],
            at=a['at'],status=a['status'],expected=None,returned=a.get('returnedChars'),scored=None,
            inputTokens=a['inputTokens'],outputTokens=a['outputTokens'],metering=a['metering'],
            truncated=a['status']=='truncated',rawDigest=a.get('answerDigest'),scoredDigest=d.get('scoredDigest') or t.get('scoredDigest'),
            duplicate=replay,independent=bool(independent),grade='A' if independent else 'B' if usable else 'D',
            reasons=[] if independent else ['duplicate'] if replay else ['来源或独立性受限'] if usable else ['不可评分或已被补采替代'],
            canRank=False,canSupportIdentity=False,canSupportVersion=False,canAuditRouting=False,
            canCompareHistory=bool(independent and a['section'] in ('tools','reasoning','tokenizer')),
            canSaveTrustedBaseline=False))
    if ctx['source']=='manual':
        for slot,x in E.manual_latest(raw).items():
            if slot.startswith('number:'):
                continue
            usable=x['status'] not in UNAVAILABLE
            extra.append(dict(sampleId=E.digest([raw['id'],slot,x['version'],ctx['objectId']]),
                runId=raw['id'],attemptId=None,challengeId=slot,source='manual',objectId=ctx['objectId'],
                session=raw['session'],at=x['at'],answerVersion=x['version'],status=x['status'],
                expected=None,returned=x['returned'],scored=1 if usable else 0,inputTokens=None,
                outputTokens=None,metering='unknown',truncated=False,rawDigest=x['rawDigest'],
                scoredDigest=x['scoredDigest'],duplicate=False,independent=False,grade='B' if usable else 'D',
                reasons=['unverifiedSource'] if usable else ['unscorable'],canRank=False,
                canSupportIdentity=False,canSupportVersion=False,canAuditRouting=False,
                canCompareHistory=False,canSaveTrustedBaseline=False))
    return extra


def derive(raw):
    p=raw['plan']
    ctx=A.observed_context(p,raw['environment'])
    ledger=raw['ledger']
    prior=raw['prior']
    nums=A.samples(raw,ctx,prior['seen'])
    dist=A.distribution_view(raw)
    tok=A.tokenizer_view(raw)
    identity,facts=A.identity(raw,ctx,nums,dist,tok)
    capabilities=outcomes(raw)
    row=audit_row(raw,ctx,nums,facts)
    segment=prior['rounds']+[row]
    audit=T.summarize(segment,p['target'],p['rate'],prior['offset'])
    risk=audit['risk']
    routing=identity['review']['routing']
    v2=bool(p['flags']['routing'] and routing['status']=='suspected')
    v3=bool(risk['alarm'])
    current=dict(id=raw['id'],at=raw['at'],identity=row['identity'] if row['eligible'] else None,
        objectId=ctx['objectId'],channelId=ctx['channelId'],risk=risk['level'],alarm=v3,
        independent=row['independent'] if row['eligible'] else 0)
    history=describe_history(prior['timeline'],current,raw['at'])
    previous=compare(raw,ctx,identity,tok,prior['previous'])
    baseline=compare(raw,ctx,identity,tok,prior['baseline'])
    nr=p['design']['numbers']
    rankable=sum(s['canRank'] for s in nums)
    valid=sum(E.row_valid(x) and not s['duplicate'] for x,s in zip(raw['numeric']['rows'],nums))
    grades=Counter(s['grade'] for s in nums)
    missing=[k for k,x in capabilities.items() if x['missing'] or x.get('cacheMissing')]
    anomalies=[k for k,x in capabilities.items() if x['failed']]
    if nr and valid!=nr:
        missing.append('numbers')
    if nr and (v2 or v3 or routing.get('hits') or identity['compatible'] is False
                  or identity['batchCompatible'] is False
                  or raw['environment']['changed'] or raw['environment']['responseConflict']):
        anomalies.append('numbers')
    if tok['enabled']:
        if not tok['complete']:
            missing.append('tokenizer')
        elif tok['conflict'] or not tok['stable']:
            anomalies.append('tokenizer')
    if dist['enabled']:
        if not dist['complete']:
            missing.append('distribution')
        elif dist['rejected'] or (dist['mixture'] or {}).get('state')=='review':
            anomalies.append('distribution')
    if raw.get('knowledge'):
        if not identity['review']['knowledge'].get('matches'):
            missing.append('knowledge')
        elif identity['review']['knowledge']['opposes']:
            anomalies.append('knowledge')
    if raw['referenceChanged'] and nr and 'numbers' not in missing:
        missing.append('numbers')
    cancelled=ledger['stop']=='cancelled'
    incomplete=bool(missing or ledger['stop'] or raw['errors'] or ledger['failedCleanup'])
    supported=identity['versionSupported']
    source=ctx['source']
    warning=bool(anomalies or risk['level'] in ('isolated','persistent','watch','alarm')
                 or history['trend']['pattern'] in ('replacement','possible_shift','intermittent'))
    status=('cancelled' if cancelled else 'check' if warning else 'partial' if incomplete else
            'supported' if supported else 'observe' if identity['nearest'] or any(c['tested'] for c in capabilities.values())
            else 'insufficient')
    dist['canEnroll']=bool(dist['canEnroll'] and not warning and not incomplete and not history['ever']
                           and not raw.get('followup') and not ledger['refills'])
    extra=auxiliary_samples(raw,ctx)
    trusted=bool(source=='http' and supported and all(s['independent'] for s in extra) and not warning and not incomplete and not history['ever']
                 and row['eligible'] and nr>=6 and all(s['canSaveTrustedBaseline'] for s in nums)
                 and not risk['strong'] and risk['level']=='clear' and routing['status']=='no_alert'
                 and not routing.get('hits') and not raw['environment']['changed']
                 and not raw['environment']['responseConflict'] and not raw.get('followup')
                 and ledger['refills']==ledger['retries']==0 and not previous['changes']
                 and not baseline['changes'] and audit['trend']['pattern'] in ('stable','insufficient'))
    if source=='simulation':
        title='演示已取消 · 保留已完成项目' if cancelled else '演示部分完成 · 不用于正式判定' if incomplete else '演示完成 · 不用于正式判定'
    elif cancelled:
        title='已取消 · 保留已完成项目'
    elif warning:
        title='发现待复核线索'
    elif incomplete:
        title='部分项目缺测'
    elif supported:
        title='主要版本与声明相容'
    elif identity['primary']:
        title='主要候选有支持 · 声明待核'
    elif nr:
        title='仅可观察候选 · 版本证据不足'
    else:
        title='本次观察结果'
    if v3:
        route_label='达到 V3 正式报警门槛（实验性）'
    elif v2:
        route_label='V2 疑似混用 · V3 未报警'
    elif not p['flags']['routing']:
        route_label='未检测'
    elif not row['eligible']:
        route_label='证据不足'
    elif routing.get('hits'):
        route_label='本轮有反向信号 · '+risk['label']
    else:
        route_label=risk['label']+' · 不排除低比例混用'
    counts=measure([x for k,t in capabilities.items() if k!='context' for x in t['items']],
                   sum(t['planned'] for k,t in capabilities.items() if k!='context'))
    env=capabilities['context']
    advice=[]
    if p.get('controlVersion')==4:
        entries=ledger['entries']
        if raw['environment']['responseConflict']:
            advice.append('返回型号与声明不一致。先核对完整型号和部署映射，不把冲突样本当作独立版本证据。')
        if ledger['stop']=='deadline' or any(a['status']=='timeout' for a in entries):
            advice.append('请求超时或预算截止。先检查延迟和并发；在途请求仍可能计费。')
        if any(a['status']=='truncated' for a in entries):
            advice.append('输出被截断，先核对推理占用和输出上限。改变参数须另行确认，不与原批合并。')
        if any(a.get('endCause') in ('reasoning_only','unseparated_reasoning','empty_final') for a in entries):
            advice.append('没有可独立判分的最终回答，请核对推理和正文是否分开返回。')
    actions={
        'authentication':'认证失败，请核对此渠道的密钥。',
        'permission':'权限不足，请核对当前型号或接口权限，不代表整个渠道不可用。',
        'balance':'余额不足或需要付费，请核对账单后再测。',
        'quota':'额度不足，请确认配额重置时间后再测。',
        'rate_limit':'请求被限流，请按服务商要求等待，并降低并发。',
        'model_missing':'型号不可用，请刷新目录或核对完整型号。',
        'path_missing':'接口路径不存在，请核对协议和服务地址。',
        'not_found':'未找到接口或型号，请分别核对路径和模型 ID。',
        'parameter':'网关拒收参数，请核对协议与参数支持。',
        'context_limit':'请求超过上下文限制，请核对上下文深度。',
        'upstream':'上游服务异常，请稍后复测缺失项目。',
        'dns':'域名解析失败，请核对域名与本机网络。'}
    for code,detail in dict.fromkeys((a.get('httpStatus'),a.get('detailCode')) for a in ledger['entries']):
        if detail in actions:
            advice.append((f'HTTP {code} · ' if code else '')+actions[detail])
    if raw['errors']:
        failed_names=dict(P.NAMES,specific='专项检测',tasks='推理与工具')
        labels=dict.fromkeys(failed_names.get(x['section'],'检测') for x in raw['errors'])
        advice.append('、'.join(labels)+'未完整执行，保留已完成项。请核对错误阶段后再尝试。')
    if any(s['duplicate'] for s in extra):
        advice.append('有响应编号重复，重复题位已排除。请确认各次请求均对应新回答。')
    if warning:
        advice.append('复测异常项，先排除协议、部署与计量差异。')
    if missing:
        advice.append('补采未完成项目；失败和截断不计为答错。')
    if capabilities['context']['cacheMissing']:
        advice.append('附加前缀缓存对照缺测，不影响已完成的同题漂移判断。')
    if nr and nr<6:
        advice.append('如需具体版本，另批采集两组完整数值回答。')
    if history['ever']:
        advice.append('曾达到报警门槛，保留原分段并复查变更时间线。')
    if ledger.get('uncertainUploads'):
        advice.append('上传未收到有效文件回执，无法确认服务端状态；不向未知目标发送删除请求，请核对本轮文件。')
    if ledger['failedCleanup']:
        advice.append('临时文件清理未确认，请核查服务端。')
    if not advice:
        advice.append('下次使用相同模板和推理配置做同题对照。')
    report=dict(context=ctx,samples=nums,otherSamples=extra,grades=dict(grades),numericPlanned=nr,valid=valid,
        rankable=rankable,independent=row['independent'],identity=identity,distribution=dist,tokenizer=tok,
        capabilities=capabilities,ability=counts,environment=env,routing=dict(v2=routing,v2Alert=v2,
        v3Alarm=v3,label=route_label,row=row,**audit),history=history,checkpoint=current,
        previous=previous,baseline=baseline,missing=missing,anomalies=anomalies,warning=warning,
        incomplete=incomplete,status=status,title=title,advice=advice,limits=LIMITS,
        canSaveTrustedBaseline=trusted,snapshotTier='demo' if source=='simulation' else 'observation')
    if 'd2' in p['design']:
        d2=D2.evaluate(raw,A.repeated_attempts(raw))
        review=d2['state'] in ('review','replacement') or d2.get('matchesClaim') is False
        report.update(d2=d2,canSaveTrustedBaseline=False,
                      title=('已取消 · ' if cancelled else '')+d2['label']+' · '+d2['summary'],
                      status='cancelled' if cancelled else 'partial' if d2['state']=='insufficient'
                      else 'check' if review else 'observe',
                      warning=review,
                      incomplete=incomplete or d2['state']=='insufficient')
        if d2['state']=='insufficient' and p['engine']=='d2grid':
            report['advice'].insert(0,'数列仅用于质量检查，请先检查原始计量、行列和数字范围。')
        elif d2['state']=='insufficient':
            report['advice'].insert(0,'请检查响应标识、计量和格式；日期复核需关闭思考并返回 top-5 概率。')
        report['advice'].append(D2.LIMIT)
    return report


def readable(raw,r):
    """Plain-language Markdown, with the same denominators and missingness as the UI."""
    p,c=raw['plan'],r['context']
    ledger=raw['ledger']
    identity=r['identity']
    route=r['routing']
    h=r['history']
    sources={'http':'HTTP 采集','loopback':'本机回环','simulation':'演示','cli':'CLI 宿主',
             'manual':'桌面手动作答','replay':'历史回放'}
    trends={'stable':'主要候选未变','possible_shift':'变化待核','replacement':'疑似持续替换',
            'intermittent':'多次变化','recovered':'恢复至较早候选','insufficient':'证据不足'}
    risk_labels=dict(AR.LABELS,watch='重复异常 · 尚未报警',alarm='曾达到实验性门槛')
    aliases={'exact':'精确型号名','alias':'别名或未锁定版本','unlisted':'缺少参考'}
    active=p['flags']['identity'] and bool(p['design']['numbers'] or p['parts']['distribution'])
    consistency=('未检测' if not active else '主要行为相容' if identity['compatible'] is True else
        '与声明不符，待复核' if identity['compatible'] is False else
        '本批初筛相容' if identity['batchCompatible'] is True else
        '本批候选不同，需复核' if identity['batchCompatible'] is False else
        '别名不能确认具体版本' if p['alias']=='alias' else '证据不足')
    version=('未检测' if not active or not p['design']['numbers'] else
             '主要版本获得支持（实验性）' if identity['versionSupported'] else '未确认')
    def count(item):
        if not item['planned']:
            return '未检测'
        return (f"可判 {item['tested']}/{item['planned']}，通过 {item['passed']}，"
                f"未通过或待核 {item['failed']}，缺测 {item['missing']}")
    def val(x):
        return '未知' if x is None else str(x)
    rows=[f"# {r['title']}",
          f"{p['label']} · {sources.get(c['source'],'其他来源')} · {c['channel']} / {c['claimedModel']} / {c['protocol']} · {aliases[c['alias']]}",
          f"报告 `{raw['id']}` ｜ {raw['at']} 至 {raw['finishedAt']}",
          f"复核原报告 `{p['parentId']}`" if p.get('parentId') else '',
          '## 本次结论',
          f"1. 最近候选：{(identity['nearest'] or '没有可靠候选') if active else '未检测'}。家族：{(identity['family'] or '无可用依据') if active else '未检测'}。\n"
          f"2. 声明一致性：{consistency}。\n"
          f"3. 具体版本：{version}。\n"
          f"4. 路由：{route['label']}。同段有效位置 {route['risk']['n']}。\n"
          f"5. 能力表现：{count(r['ability'])}。\n"
          f"6. 上下文：{count(r['environment'])}。"
          +('检测期间部署或响应标识发生变化。' if raw['environment']['changed'] else '')+'\n'
          f"7. 证据：{'部分缺测' if r['incomplete'] else '主要候选有支持' if identity['primary'] else '仅供观察'}；"
          +('满足本机基线保存条件，需手动确认。' if r['canSaveTrustedBaseline'] else '不可保存为可信基线。'),
          '## 依据与缺测']
    if r['numericPlanned']:
        rows.extend([f"数值：格式合格 {r['valid']}/{r['numericPlanned']}，可排名 {r['rankable']}，独立位置 {r['independent']}；质量 {E.canonical(r['grades'])}。",
                     f"受支持的主要候选：{identity['primary'] or '证据不足'}。前两名分差：{val(identity['gap'])}。排名分数不是身份概率。",
                     '；'.join(identity['openSet']['reasons'])])
        if p['source']=='manual':
            modes=[ev.get('collectionMode') for ev in (raw.get('manual') or {}).get('log',[]) if ev.get('kind','').startswith('number:') and ev.get('collectionMode')]
            if 'packed' in modes:
                rows.append('桌面数值采样方式：同会话整包（供候选初筛，不作正式版本认证或混用判定）。')
            elif 'independent' in modes:
                rows.append('桌面数值采样方式：桌面分会话采样（宿主独立性不可由 Bench 自证，不作正式版本认证）。')
    if p['parts']['distribution']:
        dist=r['distribution']
        rows.append(f"短回答：有效 {dist['valid']}/{dist['planned']}，{dist['note']}；单元计数 {E.canonical(dist['cellCounts'])}。")
        if p['source']=='manual' and any(ev.get('kind')=='words' for ev in (raw.get('manual') or {}).get('log',[])):
            rows.append('桌面短回答采样方式：同会话批量采样（显著减少操作次数，但批量独立性受限，仅供候选初筛）。')
    if p['parts']['tokenizer']:
        tok=r['tokenizer']
        rows.append(f"词表：{tok['nearest'] or '缺测'}（候选 {val(tok['models'])} / 词表等价类 {val(tok['classes'])}）；"
                    f"计量{'稳定' if tok['stable'] else '波动' if tok['stable'] is False else '不完整'}。{tok['note']}")
    kb=identity['review'].get('knowledge')
    if kb:
        rows.append(f"知识差异题：{kb['status']}，{kb['count']} 题；{'有反向证据，需复核' if kb['opposes'] else '不据此确证身份'}。")
    elif p['flags']['knowledge']:
        rows.append('无可用的成对知识对照或未到执行条件，不计为通过。')
    for k,item in r['capabilities'].items():
        rows.append(f"{P.NAMES[k]}：{count(item)}。")
    if p['source']=='manual':
        for cx in raw.get('context',[]):
            if cx.get('id')=='c5_canary':
                st=cx.get('status')
                if st=='stateful_session_leak':
                    rows.append('会话隔离（C5）：检出跨会话信息残留（来源待核）；可能来自客户端跨会话记忆、共享上下文、误用同会话或服务端残留。')
                elif st=='clean':
                    rows.append('会话隔离（C5）：本次未检出跨会话残留（写入已确认）。')
                elif st=='unavailable' and cx.get('writeConfirmed') is False:
                    rows.append('会话隔离（C5）：写入未确认，无法判断。')
                elif st=='unavailable':
                    rows.append('会话隔离（C5）：结果不可判定。')
    media=r['capabilities']['media']
    if media['planned'] or media['notApplicable']:
        rows.append(f"原生协议题通过 {media['native']}，宿主辅助 {media['hostAssisted']}，边界相容 {media['boundary']}，不适用 {media['notApplicable']}。")
    rows.extend(['缺测：'+('、'.join(P.NAMES[x] for x in r['missing']) or '无'),
        '需复核：'+('、'.join(P.NAMES[x] for x in r['anomalies']) or '无'),
        '## 历史对照',
        f"上次：{r['previous']['label']}；可信基线：{r['baseline']['label']}；渠道变化：{trends[h['trend']['pattern']]}。",
        f"同渠道 {h['count']} 轮；历史最高：{risk_labels[h['peak']]}。{h['scope']}。"])
    if h['ever']:
        rows.append(f"首次报警 {h['firstAt']}（第 {h['firstPosition']} 个有效位置），最近 {h['lastAt']}。")
    if p['flags']['routing'] and route['risk']['n']:
        cov=route['coverage']
        rows.append(f"假设独立路由且比例 {cov['rate']}%，至少采到一次的理论概率 {cov['captures'][0]['chance']:.2%}，不是检出率。")
    # SQLite and copy/export use canonical JSON (sorted keys). Render in
    # plan order, not whatever mapping order the decoder happened to supply.
    labels=dict(P.NAMES,auxiliary='上传清理',retry='重试',followup='分歧追加')
    if 'd2' in r:
        item=r['d2']
        labels['d2']=item['label']
        rows=[rows[0],f"{item['label']} · {sources.get(c['source'],'其他来源')} · {c['channel']} / {c['claimedModel']} / {c['protocol']}",*rows[2:4]]
        rows.extend(['## DeepSeek 实验观察（与正式算法分开）',item['summary'],
                     f"已尝试 {item['attempted']}/{item['maximum']}，有效 {item['valid']}，弃判 {item['abstained']}。",
                     p['design']['d2']['note'],
                     '第 3 张反向票位置：'+str(item['firstThree']) if item['firstThree'] else '',
                     '参考摘要：'+p['design']['d2']['reference']])
    allocation='、'.join(f"{name} {p['parts'][k]}" for k,name in labels.items() if p['parts'][k])
    operations=('CLI 启动 '+str(ledger['cliLaunches'])+' 次，内部模型调用数未知' if ledger['cliLaunches'] else
        '实际传输尝试 '+str(ledger['attempts'])+' 次，推理 '+str(ledger['inference'])+' 次，辅助 '+str(ledger['auxiliary'])+' 次')
    if p['source']=='cli' and 'controlVersion' in p:
        operations=(f"CLI 尝试 {ledger['attempts']} 次，CLI 启动 {ledger['cliLaunches']} 次，"
                    f"启动前失败 {ledger.get('cliNotStarted',0)} 次，启动状态未知 {ledger.get('cliLaunchUnknown',0)} 次，"
                    f"有效返回 {ledger.get('cliResponses',0)} 次，内部模型调用数未知")
    rows.extend(['## 预算与计量',
        '完整方案（派发上限，含可选项）：'+(allocation or '无'),
        f"本机派发上限 {p['budget']['limit']}；{operations}，演示 {ledger['simulated']} 次。"
        f"重试 {ledger['retries']}，补采 {ledger['refills']}，适配 {ledger['adaptations']}。",
        f"完整计量 {ledger['metered']} 次，已知输入/输出 {val(ledger['inputTokens'])} / {val(ledger['outputTokens'])} Token；"
        f"估计费用 {val(ledger['estimatedCost'])}。缺失部分不按零计。耗时 {raw['elapsedMs']/1000:.2f} 秒。",
        '## 建议与限制',*r['advice'],*r['limits'],'## 离线复核索引',
        f"环境 `{c['objectId']}`",f"参考 `{c['reference']}`",f"评分器 `{c['scorer']}`",
        '结构与判定规则见同编号 JSON。本机校验不认证服务商或权重来源。'])
    return '\n\n'.join(filter(None,rows))


def build(raw):
    result=derive(raw)
    body=dict(schema=P.SCHEMA,evidence=raw,result=result,text=readable(raw,result))
    return dict(body,sha256=E.digest(body))


def index(doc):
    e,r=doc['evidence'],doc['result']
    ctx=r['context']
    ledger=e['ledger']
    return dict(id=e['id'],at=e['at'],channelId=ctx['channelId'],channel=ctx['channel'],provider=ctx['provider'],
        client=ctx['client'],model=ctx['claimedModel'],protocol=ctx['protocol'],objectId=ctx['objectId'],
        group=ctx['group'],preset=e['plan']['preset'],status=r['status'],title=r['title'],source=ctx['source'],
        mode=ctx['mode'],demo=ctx['source']=='simulation',quality=sorted(r['grades']),alarm=r['routing']['v3Alarm'],
        historicalAlarm=r['history']['ever'],v2Alert=r['routing']['v2Alert'],risk=r['routing']['risk']['level'],
        primary=r['identity']['primary'],nearest=r['identity']['nearest'],ability=r['ability'],independent=r['independent'],
        inputTokens=ledger['inputTokens'],outputTokens=ledger['outputTokens'],completeMetering=ledger['complete'],
        requests=ledger['attempts'],elapsedMs=e['elapsedMs'],parentId=e['plan']['parentId'],intent=e['plan']['intent'],
        trusted=r['canSaveTrustedBaseline'],
        medianMs=statistics.median(x['elapsedMs'] for x in ledger['entries'] if not x['simulated']) if ledger['attempts'] else None)
