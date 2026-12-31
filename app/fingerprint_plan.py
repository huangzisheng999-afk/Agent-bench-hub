"""Pure planning: choose a single, versioned sampling design before any transmission."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import math
import re
from urllib.parse import unquote, urlsplit

import audit_risk as AR
import bench_tasks as BT
import dubias_detector as DD
import fingerprint_budget as B
import deepseek_d2 as D2
import fingerprint_evidence as E
import fingerprint_knowledge as registry
import model_profiles as MP
import probe_runner as PB
import six_checks as SC

SCHEMA='bench-service-1'
CONTROL_VERSION=4  # Wall-time boundaries and explicit, non-scoring termination causes.
NUMERIC_TIMEOUT=105
PRESETS={'quick':'快速检测','standard':'标准检测','deep':'深度检测'}
NAMES={'numbers':'身份与版本','distribution':'短回答分布','tokenizer':'输入计量','knowledge':'知识差异',
       'reasoning':'推理能力','tools':'工具调用','context':'上下文完整性','media':'多模态与协议'}
FLAGS=('identity','routing','reasoning','tools','media','context','tokenizer','knowledge','distribution')
MEDIA=('image','audio','video_av_sync','pdf','primitives')
CONTEXT=('c1_overhead','c2_drift','c3_system','c4_ghost_tools','c5_canary','c6_retention')
DEPTHS=('light','16k','64k','128k')
DEMO_MODELS=('deepseek-v4.1-flash-1214','deepseek-v4.1-flash-1017','gpt-6.3-astra','gemini-4-neon')
SCORERS=('deepseek_d2','fingerprint_plan','fingerprint_budget','fingerprint_evidence','fingerprint_desktop',
          'fingerprint_knowledge','fingerprint_registry','fingerprint_report','fingerprint_merge','fingerprint_orchestrator','fingerprint_history',
          'fingerprint_analysis','fingerprint_guide','fingerprint_cli','fingerprint_verify','model_identifier','model_profiles','dubias_detector','bench_tasks',
          'probe_runner','tls_http','six_checks','specific_probes','media_oracles','context_pollution','version_verifier',
          'audit_risk','audit_timeline','audit_sessions','degradation_detector')


@dataclass(frozen=True)
class Prepared:
    public: dict
    context: E.Context
    specs: dict
    knowledge: dict
    detector: object
    salt: bytes
    endpoint_metadata: dict | None = None


def reference_hash(owner):
    return E.digest([SC.ref_hash(owner.dubias.detector_path), E.digest(owner.pamela), E.digest(owner.tokenizer_raw),
                     SC.ref_hash(MP.PROFILES_PATH),SC.ref_hash(SC.KBF),SC.ref_hash(SC.DATA/'media_atoms/atoms.bin')])


def knowledge_unchanged(owner, plan):
    # A subsequently admitted file must not affect a run that did not budget for
    # knowledge. Conversely a used reference cannot be revoked/replaced silently.
    bound=plan.get('knowledgeDigest')
    if not bound:
        return True
    return (bound==plan['design'].get('knowledgeDigest') and
            registry.knowledge(owner,plan['binding']['channelId'],plan['protocol'])[1]==bound)


def scorer_hash():
    sources=[SC.DATA.parent/(name+'.py') for name in SCORERS]
    sources+=sorted((SC.DATA.parent/'dubias_kernel').glob('*.py'))
    return E.digest([SC.ref_hash(f) for f in sources])


def select_list(payload, key, recommended, allowed):
    values=payload.get(key,recommended)
    if not isinstance(values,list) or any(v not in allowed for v in values) or len(values)!=len(set(values)):
        raise ValueError('不支持或重复的检测项：'+key)
    return list(values)


def round_items(slots,section,rnd):
    return [key for group,key in slots[section] if group==rnd]


def select_slots(rounds,flags,media,checks,targets=None):
    """Expand deterministic task IDs. A retest never renumbers the original seeds."""
    sections={'reasoning':list(BT.NAMES),'tools':[str(i) for i in range(1,7)],
              'media':media,'context':checks}
    result={}
    for section,keys in sections.items():
        enabled=bool(flags[section])
        allowed=None if targets is None else targets.get(section,[])
        slots=[]
        for rnd in range(1,rounds+1):
            for key in keys:
                if not enabled:
                    continue
                prerequisite=(section=='context' and key=='c1_overhead' and allowed is not None
                              and [rnd,'c2_drift'] in allowed)
                if allowed is None or [rnd,key] in allowed or prerequisite:
                    slots.append([rnd,key])
        result[section]=slots
    return result


def round_specs(specs,slots,rnd):
    probes=round_items(slots,'media',rnd)
    context=round_items(slots,'context',rnd)
    return dict(specs,includeMultimodal=bool(probes),includePollution=bool(context),
                selectedProbes=probes,selectedPollution=context)


def costs(steps, num, spare, retries, specs, slots, rounds):
    work=[B.specific_steps(round_specs(specs,slots,i)) for i in range(1,rounds+1)]
    return dict(numbers=num+spare,distribution=steps['distribution'],tokenizer=steps['tokenizer'],
        knowledge=steps['knowledge'],reasoning=len(slots['reasoning']),tools=len(slots['tools']),
        context=sum(s['contextSteps']+s['expansion'] for s in work),
        media=sum(len(s['media'])+s['adaptations'] for s in work),
        auxiliary=sum(s['auxiliary'] for s in work),retry=retries)


class RetestBudgetError(ValueError):
    def __init__(self,limit,minimum):
        self.limit=limit
        self.minimum=minimum
        super().__init__(f'本次复测最多 {limit} 次，完成首个检测单元至少 {minimum} 次。请调整本次上限后重新确认。')


def minimum_retest(plan):
    """Minimum useful prefix, not the full forecast. Never combine partial batches.

    Match Run.execute order. Independent tasks can make progress one at a time;
    retries, refills, expansions and follow-ups are optional, not prerequisites.
    """
    if not plan['parentId'] or plan['mode']=='desktop':
        return 0
    d=plan['design']
    if 'd2' in d:
        return d['d2']['maximum']
    for count in (d['numbers'],d['distribution'],plan['parts']['tokenizer']):
        if count:
            return count
    for rnd in range(1,d['rounds']+1):
        slots=d['slots']
        if round_items(slots,'reasoning',rnd) or round_items(slots,'tools',rnd):
            return 1
        checks=round_items(slots,'context',rnd)
        if checks:
            if 'c2_drift' in checks:
                return 4 if plan['options']['deepCacheCheck'] else 2
            first=next((k for k in CONTEXT if k in checks),None)
            if first is None:
                raise ValueError('未知的上下文复测项目')
            return 2 if first in ('c3_system','c5_canary') else 1
        media=round_items(slots,'media',rnd)
        if media:
            first=next((k for k in media if k!='primitives'),'primitives')
            files=plan['protocol']=='responses' and plan['options']['allowFilesApi']
            return 3 if files and first in ('audio','pdf','video_av_sync') else 1
    return 0


def forecast(parts, budget, depth, mode, source, design, options):
    """Planning assumptions, never written into measured usage or treated as an invoice.

    Estimate the full selected design (including optional retries), not just the first
    few calls the hard cap might permit. Long prompts are per round and expansion.
    """
    n=sum(parts.values())
    numbers=parts['numbers']+parts['followup']
    context=[k for _,k in design['slots']['context']]
    cache=context.count('c2_drift') if options['deepCacheCheck'] else 0
    expansion=int(bool(options['allowContextRetry']))
    retention={'light':1200,'16k':18000,'64k':72000,'128k':144000}[depth] if 'c6_retention' in context else 0
    text=n-parts['auxiliary']-parts['media']-parts['retry']
    estimated_in=numbers*200+max(0,text-numbers)*280
    estimated_in+=context.count('c6_retention')*(1+expansion)*retention+4800*cache
    estimated_in+=parts['retry']*(280+max(retention,2400 if cache else 0))
    estimated_out=numbers*2000+parts['reasoning']*400+parts['distribution']*16+parts['tools']*150
    estimated_out+=parts['tokenizer']*8+parts['context']*180+parts['knowledge']*256
    estimated_out+=parts['retry']*(2000 if numbers else 400)
    if 'd2' in design:
        estimated_in = 120*n
        estimated_out = (1250 if design['engine']=='d2grid' else 128)*n
    unmetered=bool(parts['media'] or parts['auxiliary'] or mode!='http')
    local=source in ('simulation','manual','replay')
    # Explicit wall time scenarios: only numeric and word samplers are parallel.
    parallel=min(3,budget['concurrency'])
    sequential=n-numbers-parts['distribution']
    # Numeric groups synchronize at a barrier after every three responses.
    # A two-worker plan needs two waves per triple, not ceil(all_positions/2).
    base_numbers=design['numbers']+parts['followup']
    numeric_waves=base_numbers//3*math.ceil(3/parallel)+design['refill']
    short_waves=sequential+math.ceil(parts['distribution']/budget['concurrency'])
    duration=[min(budget['seconds'],max(1,short_waves*delay+numeric_waves*long_delay))
              for delay,long_delay in ((1,5),(5,design.get('numericTimeout',55)))]
    at_limit=(numbers+parts['retry'])*design['output'] if numbers and mode=='http' else None
    numeric_input=(numbers+parts['retry'])*200
    return dict(inputEstimate=None if unmetered else estimated_in,outputEstimate=None if unmetered else estimated_out,
        textInputEstimate=estimated_in,textOutputEstimate=estimated_out,
        estimatedCost=None if unmetered or local else B.cost(budget,estimated_in,estimated_out),
        secondsEstimate=None if local else duration,localOnly=local,
        numericOutputScenario=at_limit,
        numericCostScenario=None if local or not at_limit else B.cost(budget,numeric_input,at_limit),
        maxTransmissions=0 if local else None if mode=='cli' else budget['limit'],
        basis='按完整方案估算，含可选项。数值每题按输入 200、输出 2,000 Token，单批按 5–'
              +str(design.get('numericTimeout',55))+' 秒；其他按每批 1–5 秒。非实测，不能作为服务端账单上限。'
              if numbers else '按完整方案估算，含可选项。每批按 1–5 秒演算，非实测。媒体、宿主和隐式推理成本未知。')


def prepare(owner,payload,*,live=False,endpoint_metadata=None):
    import model_identifier as MI
    p=dict(payload)
    preset=p.get('preset','standard')
    if preset not in PRESETS:
        raise ValueError('请选择快速、标准或深度检测')
    mode=p.get('mode','http')
    if mode not in ('http','desktop','cli'):
        raise ValueError('不支持的渠道')
    for key in ('allowFilesApi','allowAdapt','allowContextRetry','includeNegativeBoundary','deepCacheCheck',
                'versionRefill','dynamic','enableAudioComposite','allowContrast',*FLAGS):
        if key in p and type(p[key]) is not bool:
            raise ValueError('开关必须为布尔值：'+key)
    key=p.get('apiKey') or ''
    model=E.public_name(p.get('model'),key)
    if not model or model.startswith('-'):
        raise ValueError('请选择实际检测型号，不要填写地址、路径或认证信息')
    provider=p.get('providerId') or p.get('provider') or 'direct'
    client=str(p.get('cliAgent' if mode=='cli' else 'client') or ('codex' if mode=='cli' else 'generic'))
    if not E.public_name(provider,key) or not E.public_name(client,key):
        raise ValueError('无效的服务商或客户端标识')
    p.update(provider=provider,client=client)
    name=provider if mode=='http' else client
    channel=owner.normalize_channel(f'{mode}:{name}')
    if p.get('channel') and owner.normalize_channel(p['channel'])!=channel:
        raise ValueError('渠道与服务商或客户端不符')
    p['channel']=channel
    if p.get('groupId') or p.get('groupModelId'):
        grp,mdl=owner.get_group_model(str(p.get('groupId') or ''),str(p.get('groupModelId') or ''),channel=channel)
        if not grp or not mdl or mdl['name'].casefold()!=model.casefold():
            raise ValueError('分组与渠道或模型不符')
    requested_protocol=protocol=p.get('protocol','openai')
    if protocol not in B.HTTP_PROTOCOLS:
        raise ValueError('不支持的协议')
    endpoint=str(p.get('endpoint') or '')
    local=mode=='http' and PB._is_loopback_url(endpoint)
    if mode=='desktop':
        source='manual'
    elif local:
        source='loopback'
    elif not live:
        source='simulation'
    else:
        source=mode
    if mode=='http':
        if urlsplit(endpoint).query or urlsplit(endpoint).fragment:
            raise ValueError('检测地址不能携带查询或认证参数')
        protocol=PB.probe_protocol(protocol,endpoint)
        if source!='simulation':
            url=PB._validate_http_url(endpoint,protocol=protocol,model=model if protocol=='gemini' else '')
            parsed=urlsplit(url)
            if (not local and parsed.scheme!='https') or parsed.query or parsed.fragment:
                raise ValueError('远程地址必须使用 HTTPS，不含认证参数')
            if protocol=='gemini':
                match=re.search(r'/models/([^/:]+):generateContent$',parsed.path)
                if not match or unquote(match[1])!=model.removeprefix('models/'):
                    raise ValueError('协议路径固定的型号与声明不符')
    elif mode=='cli' and live and client in ('dsh','dsh-tui'):
        raise ValueError('该 CLI 不能锁定请求型号，请改用可指定型号的客户端')
    elif mode=='cli' and live and client not in PB.allowed_cli_agents():
        raise ValueError('请先连接受支持的 CLI 工作端')
    quick=preset=='quick'
    deep=preset=='deep'
    flags={k:p.get(k,k=='identity' or (not quick and k!='distribution') or (deep and k=='distribution')) for k in FLAGS}
    identity=flags['identity'] or flags['routing']
    db=owner.dubias
    ref=DD.resolve_dubias_claim(db.model_ids,model)
    pam=MI.resolve_claimed_reference(list(owner.pamela['models']),model)
    engine=p.get('engine','auto')
    experiment = engine in D2.MODES
    if not experiment and engine not in ('auto','dubias','pamela','both'):
        raise ValueError('不支持的检测引擎')
    notes=[]
    if experiment:
        experiment_spec = D2.design(engine,model,protocol,mode)
        D2.check_bank()
        if p.get('intent','new') not in ('new','repeat'):
            raise ValueError('D2 仅支持完整复测，不拼接不同批次。')
        flags = D2.flags(engine, FLAGS)
        identity = False  # Standalone, no purchases via the default engines.
        ref = pam = None
        p.update(retries=0, dynamic=False, versionRefill=False, reasoningMode='default', rounds=1)
        notes.extend([experiment_spec['note'], '独立实验，其他检测项关闭。'+D2.LIMIT])
    # Omission means "recommend"; an explicit False is never a recommendation.
    # Do not turn a word-only request into an unrequested numeric purchase.
    words_off=p.get('distribution') is False
    if engine=='auto':
        engine='pamela' if pam and not ref else 'both' if deep and pam and not words_off else 'dubias'
    if words_off and engine=='both':
        engine='dubias'
        notes.append('短回答分布已关闭，仅使用数值引擎。')
    if words_off and identity and engine=='pamela':
        raise ValueError('此身份引擎需要短回答分布，请启用该项、选择数值引擎或关闭身份与路由检测')
    if protocol!=requested_protocol:
        notes.append(f'端点路径明确要求 {protocol}，已替代选择的 {requested_protocol}；如非预期，请先更正端点。')
    n=p.get('numericBudget',18 if deep else 3 if quick and not flags['routing'] else 6)
    if type(n) is not int or n not in (3,6,12,18,30,60):
        raise ValueError('每轮数值预算为 3、6、12、18、30 或 60')
    if mode!='http' and n>3:
        n=3
        notes.append('宿主独立性不可验证，仅展示本批候选，不累计正式路由。')
    if not identity or engine=='pamela':
        n=0
    if mode=='cli':
        flags.update(media=False)
        notes.append('CLI 不自动传送本地媒体；使用桌面引导直接附加文件。')
    if source=='simulation' and n>6:
        n=6
        notes.append('演示仅有两组不重复夹具，不循环充样。')
    if source=='simulation' and n and ref not in owner._dubias_demo_samples:
        notes.append('无该型号数值演示样本，不替换为其他型号。')
        n=0
    spare=min(12,math.ceil(.4*n)) if p.get('versionRefill') and mode=='http' and source!='simulation' else 0
    if n and n<6:
        notes.append('只作候选初筛，不证明精确版本或单一来源。')
    use_dist=not words_off and ((identity and engine in ('pamela','both')) or
                                (flags['distribution'] and bool(pam)))
    if use_dist:
        flags['distribution']=True
    cells=4 if quick else 8
    cell_n=B.integer(p.get('samplesPerCell',10 if deep else 5),'每单元采样',1,15)
    dist=cells*cell_n if use_dist else 0
    if use_dist and not pam:
        notes.append('没有对应行为参考，仅供盲排和拒识。')
    if flags['distribution'] and not dist:
        notes.append('缺少同型号短回答参考，不为不可比数据重复付费。')
    if source=='simulation' and not pam:
        dist=0
    if mode=='desktop' and dist and n:
        dist=0
        notes.append('桌面端数值与单字使用不同会话，单字可在引擎中另选。')
    depth=p.get('retentionDepth','16k' if deep else 'light')
    if depth not in DEPTHS:
        raise ValueError('无效的上下文深度')
    rounds=B.integer(p.get('rounds',2 if deep else 1),'复测轮数',1,4)
    if mode=='desktop':
        rounds=1
        flags.update(tokenizer=False,tools=False,reasoning=False)
    if mode=='cli':
        flags.update(tokenizer=False,tools=False)
    if source not in ('http','loopback') or not flags['media']:
        endpoint_metadata=None
    rec=MP.recommend_suite(model,mode=mode,protocol=protocol,include_negative=p.get('includeNegativeBoundary',False),
                           overrides_path=MP.overrides_path_for(owner),endpoint_metadata=endpoint_metadata)
    media=select_list(p,'selectedProbes',rec['multimodalProbes'],MEDIA) if flags['media'] else []
    checks=select_list(p,'selectedPollution',rec['pollutionProbes'],CONTEXT) if flags['context'] else []
    if not rec['profile']['matched']:
        notes.append('未建档型号，仅观察通用能力，不据此确认规格。')
    if protocol not in rec['profile'].get('preferredProtocols',[]) and mode=='http':
        notes.append('当前协议不是画像首选，网关拒收单列为缺测。')
    excluded=set(rec['profile'].get('disabledProbes',[]))
    if 'c1_overhead' in excluded:
        excluded.add('c2_drift')
    if mode!='http':
        media=[k for k in media if k!='primitives']
        checks=[k for k in checks if k=='c5_canary']
        notes.append('宿主工具与分词器计量不适用；不验证原生协议工具事件。')
    if protocol=='anthropic' and mode=='http':
        excluded.update(('audio','video_av_sync'))
    skipped=[k for k in media if k in excluded]
    media=[k for k in media if k not in excluded]
    checks=[k for k in checks if k not in excluded]
    if 'c2_drift' in checks and 'c1_overhead' not in checks:
        checks.insert(0,'c1_overhead')
    specs=dict(mode=mode,model=model,protocol=protocol,selectedProbes=media,selectedPollution=checks,
        includeMultimodal=bool(media),includePollution=bool(checks),retentionDepth=depth,
        **{k:bool(p.get(k,False)) for k in ('allowFilesApi','allowAdapt','allowContextRetry',
                                           'includeNegativeBoundary','deepCacheCheck','enableAudioComposite')})
    slots=select_slots(rounds,flags,media,checks,p.get('_targets'))
    if p.get('intent') in ('routing','version'):
        notes.append('补测结果将合并更新到当前报告，底层独立留存本批次证据；仅有效且独立的样本计入统计。')
    if p.get('intent') in ('anomalies','missing'):
        notes.append('复测保留原题号和种子，完成后自动更新当前报告；原始异常与已有有效证据完整保留。')
    if p.get('allowContrast'):
        if p.get('intent','new') not in ('missing','anomalies','version','routing') or not p.get('parentId'):
            raise ValueError('仅补测操作支持归入当前报告的独立对照批次')
        notes.append('模型、渠道、协议或关键参数与原报告存在差异，将归入当前报告的独立对照批次，不直接混合统计。')
    goal,rate=AR.options(p)
    reasoning=p.get('reasoningMode','default')
    if reasoning not in ('default','low','medium','high'):
        raise ValueError('无效推理配置')
    if n and reasoning!='default':
        notes.append('推理设置只用于能力题，数值采样保持原校准协议。')
    salt=E.salt_for(owner)
    addr=urlsplit(endpoint)
    upstream=bool(dist and protocol=='openai' and source=='http' and addr.scheme=='https'
                  and addr.hostname=='openrouter.ai' and addr.port in (None,443)
                  and addr.path.rstrip('/') in ('/api/v1','/api/v1/chat/completions'))
    calibration=owner.pamela['calibration'].get(f'{cells}x{cell_n}') or {}
    design=dict(numbers=n,template='bilingual-292-332-v1',temperature=1,output=8192,engine=engine,
                numericTimeout=NUMERIC_TIMEOUT if n and mode=='http' else 55,strictScreen=True,
                context='fresh' if mode=='http' else 'host',depth=depth,media=media,contextProbes=checks,
                wordCells=[probe['id'] for probe in MI.PAMELA_PROBES[:cells]] if dist else [],
                wordCutoff=calibration.get('threshold') if upstream else None,
                samplesPerCell=cell_n,distribution=dist,rounds=rounds,taskVersion=SC.task_version(),slots=slots,
                refill=spare,protocol=protocol,protocolOptions=E.digest(specs),profile=E.digest(rec['profile']),
                tokenizerDigest=E.digest(owner.tokenizer_raw) if flags['tokenizer'] else None,
                overheadRange=rec['cleanOverheadRange'],mediaClaims=rec['profile'].get('capabilities',{}),
                concurrency=p.get('concurrency',3))
    if experiment:
        design['d2']=experiment_spec
    scope=dict(source=source,claim=model,ref=ref if n else pam,protocol=protocol if mode=='http' else mode,
               reference=reference_hash(owner),scorer=scorer_hash(),design=design,salt=salt)
    ctx=E.context(owner,dict(p,reasoning=reasoning),**scope)
    refs,bank_digest,reason=registry.knowledge(owner,ctx.channelId,protocol) if n>=6 and flags['knowledge'] else ({},None,'')
    if refs:
        import version_verifier as V
        from itertools import combinations
        common=sorted(set(refs).intersection(db.model_ids))
        if not any(len(V.contrast(pair,refs.get))>=registry.MIN_CONTRAST for pair in combinations(common,2)):
            refs,bank_digest,reason={},None,'已审知识参考未覆盖当前候选，不派发'
    if bank_digest:
        # Keep the long-lived channel ID, but start a different comparable object
        # when even one reviewed question, split or source has changed.
        design['knowledgeDigest']=bank_digest
        ctx=E.context(owner,dict(p,reasoning=reasoning),**scope)
    if reason:
        notes.append(reason)
    steps=dict(distribution=dist,tokenizer=11 if mode=='http' and flags['tokenizer'] else 0,
               knowledge=int(bool(refs) and source!='simulation'))
    retries=B.integer(p.get('retries',0),'重试额度',0,3) if mode=='http' and source!='simulation' else 0
    extra=3 if p.get('dynamic') and mode=='http' and n and n<(6 if source=='simulation' else 60) else 0
    if extra:
        notes.append('仅在分歧时追加一组三题；保留原结果，追加组仅作探索，不并入正式统计。')
    parts=costs(steps,n,spare,retries,specs,slots,rounds)
    parts['followup']=extra
    if experiment:
        parts['d2']=experiment_spec['maximum']
    if not sum(parts.values())-retries:
        raise ValueError('没有可执行的检测项目，请选择其他项目或检查参考覆盖')
    policy=B.options(p,sum(parts.values()) if mode!='desktop' else 0)
    if experiment and policy['limit']<parts['d2']:
        if p.get('parentId'):
            raise RetestBudgetError(policy['limit'],parts['d2'])
        raise ValueError(f"D2 需预留 {parts['d2']} 次请求上限，不会自动提高预算。")
    if mode!='desktop' and policy['limit']==0:
        raise ValueError('请求上限为零，不会发送请求')
    if policy['limit']<sum(parts.values()) and mode!='desktop':
        notes.append('请求上限低于完整方案，超过上限的项目将保留为缺测。')
    if mode=='cli':
        notes.append('预算按 CLI 启动尝试计，实际启动另列；内部模型调用数及账单未知。')
    if any(policy[k] is not None for k in ('maxInputTokens','maxOutputTokens','maxCost')):
        notes.append('文本按本地字节与输出上限预留；CLI、媒体等不可可靠预估的项目停止。非服务端账单限额。')
    if mode=='http' and n>=6 and flags['identity'] and flags['routing']:
        notes.append('身份、版本与混用共用同一批数值回答，按题位去重，不作三份独立证据。')
    forecast_data=forecast(parts,policy,depth,mode,source,design,specs)
    if use_dist and dist and protocol!='openai':
        notes.append('非上游采集协议，仅展示短回答距离。')
    public=dict(schema=SCHEMA,controlVersion=CONTROL_VERSION,preset=preset,label=PRESETS[preset],source=source,objectId=ctx.objectId,
        mode=mode,protocol=protocol if mode=='http' else mode,model=model,engine=engine,flags=flags,
        binding=ctx.export(),pamelaModel=pam if dist else None,
        upstreamDistribution=upstream,
        design=design,profile=rec['profile']['id'],matched=bool(rec['profile']['matched']),
        excluded=skipped,parts=parts,budget=policy,forecast=forecast_data,notes=notes,
        requestCeiling=p.get('maxRequests'),
        options={k:specs[k] for k in ('allowFilesApi','allowAdapt','allowContextRetry','includeNegativeBoundary',
                                          'deepCacheCheck','enableAudioComposite')},
        knowledgeDigest=bank_digest,reference=ctx.reference,scorer=ctx.scorer,alias=ctx.alias,
        target=goal,rate=rate,dynamic=bool(p.get('dynamic',False)),reasoningMode=reasoning,
        sourceClass='simulation' if source=='simulation' else 'host' if mode!='http' else source,
        parentId=str(p.get('parentId') or ''),intent=p.get('intent','new'))
    if p.get('allowContrast'):
        public['contrast']=True
    if public['intent'] not in ('new','repeat','missing','anomalies','version','routing'):
        raise ValueError('复测用途不符')
    if bool(public['parentId']) != (public['intent']!='new'):
        raise ValueError('增量复核必须关联原报告')
    if public['parentId'] and not re.fullmatch('audit-[a-f0-9]{32}',public['parentId']):
        raise ValueError('复核来源无效')
    minimum=minimum_retest(public)
    if policy['limit']<minimum:
        raise RetestBudgetError(policy['limit'],minimum)
    public['planId']=E.digest(public)
    return Prepared(public,ctx,specs,refs,db,salt,rec['profile'].get('endpointMetadata'))
