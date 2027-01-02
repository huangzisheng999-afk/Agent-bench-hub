/* Plan C active page controller. Server remains authoritative for selection, pricing and authorization. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  if (!$('sa-root')) return;
  const V=window.BenchServiceViews;
  const {esc,icon,tag,button,t,pair,detail,message,list}=V;
  const scope='/api/fingerprint/';
  const DEMOS=['deepseek-v4.1-flash-1214','deepseek-v4.1-flash-1017','gpt-6.3-astra','gemini-4-neon'];
  const FLAGS=['identity','routing','reasoning','tools','media','context','tokenizer','knowledge','distribution'];
  const MEDIA=['image','audio','video_av_sync','pdf','primitives'];
  const CONTEXT=['c1_overhead','c2_drift','c3_system','c4_ghost_tools','c5_canary','c6_retention'];
  const D2_CARDS=[
    {id:'d2',name:'DeepSeek 系列与日期',code:'D2.2',lim:'最多 8 次',desc:'先判 V4 或 V4.1，倾向 V4.1 时追加概率检查确认 1017 / 1214'},
    {id:'d2date',name:'日期混用检查',code:'D2.1',lim:'100 次',desc:'固定 100 次采样，检查 1017 与 1214 是否存在混用'},
    {id:'d2cross',name:'跨代混用检查',code:'D2.1',lim:'100 次',desc:'固定 100 次采样，检查 V4 与 V4.1 是否跨代混用'},
    {id:'d2grid',name:'10×10 数列质量',code:'N12',lim:'3 次',desc:'检查数值序列格式与完整度，不作身份认证'},
  ];
  const NUMBERS_SAMPLE=[
    ['rounds','能力每项轮数',1,4],['samplesPerCell','短回答单元样本数',1,15],
  ];
  const NUMBERS_BUDGET=[
    ['maxRequests','请求硬上限',0,10000],['maxSeconds','超时上限（秒）',1,86400],
    ['maxInputTokens','输入 Token 上限',0,1e9],['maxOutputTokens','输出 Token 上限',0,1e9],
    ['inputPrice','输入单价（每百万）',0,1e9],['outputPrice','输出单价（每百万）',0,1e9],
    ['maxCost','费用上限',0,1e9],['concurrency','并发请求上限',1,6],['retries','传输重试额度',0,3],
  ];
  const NUMBERS_AUDIT=[
    ['auditTarget','累计独立采样目标',1,1e5],['auditRate','假设混用比例 (%)',.1,50],
  ];
  const NUMBERS=[...NUMBERS_SAMPLE,...NUMBERS_BUDGET,...NUMBERS_AUDIT];
  const EXTRA={
    versionRefill:'超时 / 截断补采',dynamic:'分歧时追加采样',allowAdapt:'音频协议适配',
    allowFilesApi:'允许临时上传与清理',includeNegativeBoundary:'反向能力边界核验',allowContextRetry:'截断时扩容重测',
    deepCacheCheck:'前缀缓存对照',enableAudioComposite:'复合音频检查',
  };
  const SELECTS_PROTO=[
    ['protocol','接口协议',[['openai','OpenAI Chat'],['responses','OpenAI Responses'],['anthropic','Anthropic Messages'],['gemini','Gemini Native']]],
    ['engine','身份识别引擎',[['auto','自动匹配'],['dubias','仅数值指纹'],['pamela','仅短回答分布'],['both','数值 + 短回答'],
      ['d2','DeepSeek · 系列与日期 (D2.2)'],['d2date','DeepSeek · 日期混用 100 次 (D2.1)'],
      ['d2cross','DeepSeek · 跨代混用 100 次 (D2.1)'],['d2grid','DeepSeek · 数列质量 (N12)']]],
    ['reasoningMode','推理题档位',[['default','跟随接口默认'],['low','低档 (low)'],['medium','中档 (medium)'],['high','高档 (high)']]],
  ];
  const SELECTS_SAMPLE=[
    ['numericBudget','数值采样数',[['','按方案'],3,6,12,18,30,60]],
    ['retentionDepth','长文保持深度',[['','按方案'],['light','轻量 (~2K)'],['16k','16K 长文'],['64k','64K 长文'],['128k','128K 长文']]],
  ];
  const SELECTS=[...SELECTS_PROTO,...SELECTS_SAMPLE];

  const option=(v,label)=>`<option value="${esc(v)}">${esc(label)}</option>`;
  const opts=arr=>arr.map(x=>Array.isArray(x)?option(...x):option(x,x)).join('');
  const input=(key,label,type='text',extra='')=>`<label class="sa-field"><span>${esc(label)}</span><input id="sa-${key}" class="fp-input sa-input" type="${type}" ${extra}></label>`;
  const choose=(key,label,arr)=>`<div class="sa-field"><label for="sa-${key}">${esc(label)}</label><select id="sa-${key}" aria-label="${esc(label)}">${opts(arr)}</select></div>`;
  const chip=(key,label,kind='flag')=>`<label class="fp-spec-check-row"><input type="checkbox" data-${kind}="${key}" id="sa-${key}"><span>${esc(label)}</span></label>`;

  const s={
    data:null,api:null,mode:'http',track:'standard',d2Engine:'d2',preset:'standard',view:'detect',
    custom:false,busy:false,started:false,ticket:null,config:null,modelList:[],modelMeta:{},catalogRequest:null,
    registry:null,registryPromise:null,provider:null,version:0,timer:null,
    report:null,lastReport:null,guide:null,guides:[],history:null,offset:0,filters:{},historyVersion:0,
    modelFocus:0,panel:'',currentDoc:null,pending:null,poll:0,reportConfigs:new Map(),savedChoices:{},
    drafts:{},bhUi:{},wordsExplicit:false,budgetEdit:null,advOpen:false,onlyAbnormal:false,
    compareIds:[],comparePair:null,libTab:'numeric',libQuery:'',modelDrawerTimer:null,bhCollapseTimer:null,
    supplementing:null,changedMetricKeys:new Set(),changedMetricTimer:null,batchReturnDoc:null,batchViewRaw:false,
    dialogOrigin:null,disambig:null,disambigPending:false,disambigInstance:'',referenceOnlyBanner:false,
    lastPlanId:'',lastPlanSnapshot:null,lastPlanDiff:null,lastCostMeta:null,lastCatalogCounter:null,
    localCatalogRequests:0,submittingRun:false,attachedRun:false,cancelling:false,
    recoveryPoll:0,recovering:false,recoveryBannerData:null,receiptData:null,receiptMeta:null,
    staleConfirmCtx:null,diffViewData:null,diffTargetReport:null,
  };
  const SUPPLEMENT_INTENTS=new Set(['missing','anomalies','version','routing']);
  const isSupplementIntent=intent=>SUPPLEMENT_INTENTS.has(intent);
  const fpState=()=>window.BenchFingerprintState||null;

  function newAttemptId(){
    try{
      if(typeof crypto!=='undefined'&&typeof crypto.randomUUID==='function')return crypto.randomUUID();
    }catch{/* fallback */}
    return `att-${Date.now().toString(36)}-${Math.random().toString(16).slice(2,10)}`;
  }

  function summarizePlan(plan){
    if(!plan)return null;
    return {
      planId:plan.planId||'',
      model:plan.model||'',
      channel:plan.binding?.channel||'',
      protocol:plan.protocol||'',
      limit:plan.budget?.limit??null,
      media:[...(plan.design?.media||[])],
      contextProbes:[...(plan.design?.contextProbes||[])],
      reference:plan.reference||'',
    };
  }

  function deriveFallbackPlanDiff(prev,nextPlan){
    if(!prev||!nextPlan||!prev.planId||prev.planId===nextPlan.planId)return null;
    const reasons=[];
    if(prev.channel!==(nextPlan.binding?.channel||'')){
      reasons.push({code:'channel_changed',field:'binding.channel',label:'检测渠道变更',before:prev.channel,after:nextPlan.binding?.channel||''});
    }
    if(prev.model!==(nextPlan.model||'')){
      reasons.push({code:'model_changed',field:'model',label:'目标模型变更',before:prev.model,after:nextPlan.model||''});
    }
    if(prev.protocol!==(nextPlan.protocol||'')){
      reasons.push({code:'protocol_changed',field:'protocol',label:'接口协议变更',before:prev.protocol,after:nextPlan.protocol||''});
    }
    if(prev.limit!==(nextPlan.budget?.limit??null)){
      reasons.push({code:'budget_changed',field:'budget.limit',label:'推理请求硬上限变更',before:prev.limit,after:nextPlan.budget?.limit??null});
    }
    const nextMedia=[...(nextPlan.design?.media||[])];
    if(JSON.stringify(prev.media)!==JSON.stringify(nextMedia)){
      reasons.push({code:'catalog_changed',field:'design.media',label:'多模态探针项已调整',before:prev.media,after:nextMedia});
    }
    const nextCtx=[...(nextPlan.design?.contextProbes||[])];
    if(JSON.stringify(prev.contextProbes)!==JSON.stringify(nextCtx)){
      reasons.push({code:'context_changed',field:'design.contextProbes',label:'上下文探针项已调整',before:prev.contextProbes,after:nextCtx});
    }
    if(prev.reference&&nextPlan.reference&&prev.reference!==nextPlan.reference){
      reasons.push({code:'reference_changed',field:'reference',label:'参考库版本已更新',before:prev.reference.slice(0,8),after:nextPlan.reference.slice(0,8)});
    }
    if(!reasons.length){
      reasons.push({code:'plan_changed',field:'planId',label:'检测参数已更新，需重新核对预算'});
    }
    return {changed:true,previousPlanId:prev.planId,reasons};
  }

  function effectiveEventStatus(activeEvent){
    if(!activeEvent?.eventRef)return null;
    if(fpState()?.isEventExpired?.(activeEvent.eventRef))return 'expired';
    return activeEvent.resolution?.status||'active';
  }

  function renderEventBanner(){
    const el=get('event-banner');
    if(!el)return;
    const S=fpState();
    const activeEvent=S?.getState?.().activeEvent||null;
    const hasReturnAnchor=Boolean(S?.loadReturnAnchor?.());
    const effStatus=activeEvent?effectiveEventStatus(activeEvent):null;
    const html=V.eventBanner(activeEvent,{view:s.view,hasReturnAnchor,effectiveStatus:effStatus,offline:offline()});
    el.hidden=!html;
    el.innerHTML=html||'';
  }

  function renderDisambigBar(){
    const el=get('disambig-bar');
    if(!el)return;
    const show=Boolean(s.disambig&&s.view==='detect'&&(s.disambigPending||s.referenceOnlyBanner));
    if(!show){
      el.hidden=true;
      el.replaceChildren();
      s.api?.setProviderUnlockedVisual?.(false);
      return;
    }
    if(s.disambigPending){
      const strip=get('target-strip');
      if(strip)strip.dataset.narrowCollapsed='false';
      get('target-toggle')?.setAttribute('aria-expanded','true');
      s.api?.setProviderUnlockedVisual?.(s.mode==='http'&&!local());
    }else{
      s.api?.setProviderUnlockedVisual?.(false);
    }
    const exp=fpState()?.getState?.().explicitTarget||{};
    el.hidden=false;
    el.innerHTML=V.disambigBar(s.disambig,{
      confirmed:!s.disambigPending,
      selectedMode:exp.mode||s.mode,
      selectedProviderId:exp.providerId||(local()?'demo':s.provider?.id||''),
      selectedClient:exp.client||(s.mode==='cli'?$('fp-id-cli-select')?.value:$('fp-desk-client')?.value)||'',
      selectedInstance:s.disambigInstance,
      referenceOnly:s.referenceOnlyBanner,
      isLive:live(),
      offline:offline(),
    });
  }

  function renderPlanDiff(){
    const el=get('plan-diff');
    if(!el)return;
    const html=V.planDiffBox(s.lastPlanDiff);
    el.hidden=!html;
    el.innerHTML=html||'';
  }

  function renderRecoveryAndReceipt(){
    const recEl=get('recovery-banner');
    if(recEl){
      const html=V.recoveryBanner(s.recoveryBannerData);
      recEl.hidden=!html;
      recEl.innerHTML=html||'';
    }
    const rcpEl=get('receipt-banner');
    if(rcpEl){
      const html=V.receiptBanner(s.receiptData,s.receiptMeta||{});
      rcpEl.hidden=!html;
      rcpEl.innerHTML=html||'';
    }
  }

  async function resolveActiveEvent(){
    const S=fpState();
    const activeEvent=S?.getState?.().activeEvent;
    if(!activeEvent?.eventRef)return;
    if(S.isEventExpired(activeEvent.eventRef)){
      S.updateEventResolution({...(activeEvent.resolution||{}),status:'expired',eventRef:activeEvent.eventRef});
      renderEventBanner();
      return;
    }
    if(!activeEvent.eventRef.eventId||activeEvent.eventRef.legacy)return;
    try{
      const resolved=await service('event',{
        action:'resolve',
        eventId:activeEvent.eventRef.eventId,
        fallbackEventRef:activeEvent.eventRef,
      });
      if(resolved&&resolved.status){
        S.updateEventResolution(resolved);
        renderEventBanner();
        if(s.view==='passive'&&s.data?.rows)window.BenchFingerprint?.render?.(s.data);
      }
    }catch{/* graceful fallback: keep local/initial resolution */}
  }

  function buildResolutionForRow(agentKey,channelHint){
    const S=fpState();
    const active=S?.getState?.().activeEvent;
    if(active?.resolution&&active.eventRef?.agentKey===agentKey){
      const eff=effectiveEventStatus(active);
      return {...active.resolution,status:eff||active.resolution.status};
    }
    const rows=(s.data?.rows||[]).filter(r=>r&&r.agent===agentKey&&r.installed!==false);
    const matched=channelHint?rows.filter(r=>r.channel===channelHint):rows;
    const instances=(matched.length?matched:rows).map(r=>({
      rowKey:r.rowKey||`${r.agent}:${r.channel||'cli'}`,
      agent:r.agent,
      channel:r.channel||'cli',
      sessionRef:null,
      observedModel:S?.sanitizePublicName?.(r.observedModel)||null,
      riskLevel:r.riskLevel||'insufficient',
      runtimeActive:Boolean(r.runtimeActive),
    }));
    const cliOpt=(s.data?.cliOptions||[]).find(o=>o.key===agentKey&&(!live()||o.installed));
    const deskOpt=(s.data?.desktopHarvest?.clients||[]).find(c=>c.key===agentKey);
    const savedProviders=(s.data?.customProviders?.profiles||[]).map(p=>({id:p.id,name:p.name,revision:p.revision||''}));
    const candidates=[];
    if(cliOpt)candidates.push({mode:'cli',client:cliOpt.key,label:cliOpt.label||`${agentKey} CLI`,supported:!offline(),sameOriginProven:true,reason:'本机 CLI 宿主直接启动（内部请求数未知）'});
    if(deskOpt)candidates.push({mode:'desktop',client:deskOpt.key,label:deskOpt.label||`${agentKey} 桌面端`,supported:!offline(),sameOriginProven:true,reason:'桌面手动回采（Bench 不发请求）'});
    candidates.push({
      mode:'http',providerId:null,label:'自定义 HTTP 服务商（需手动选择）',
      supported:!offline(),sameOriginProven:false,requiresExplicitPick:true,savedProviders,
    });
    return {
      status:instances.length>1&&!channelHint?'ambiguous':(instances.length?'active':'target_missing'),
      instances,
      channelCandidates:candidates,
    };
  }

  function confirmTargetFromPassive(agentKey,channelHint=''){
    if(s.busy)return;
    const S=fpState();
    const active=S?.getState?.().activeEvent;
    const key=String(agentKey||active?.eventRef?.agentKey||'').trim().toLowerCase();
    const rows=s.data?.rows||[];
    const row=rows.find(r=>r.agent===key&&(!channelHint||r.channel===channelHint))||rows.find(r=>r.agent===key)||null;
    const resolution=buildResolutionForRow(key,channelHint);
    const disambig=S
      ? S.requiresChannelDisambiguation(resolution,{intent:'new',parentId:'',isLive:live(),providers:s.data?.customProviders?.profiles||[]})
      : {required:false,blocked:false,instances:[],candidates:[],savedProviders:[]};

    const mName=S?.sanitizePublicName?.(
      active?.eventRef?.observedModel||active?.eventRef?.declaredModel||row?.observedModel||row?.declaredModel
    )||'';

    if(disambig.required){
      s.disambig=disambig;
      s.disambigPending=true;
      s.referenceOnlyBanner=false;
      s.disambigInstance=(key&&channelHint)?`${key}:${channelHint}`:(disambig.instances?.[0]?.rowKey||'');
      if(mName)$('fp-id-model').value=mName;
      s.mode=live()?'http':(channelHint==='desktop'?'desktop':channelHint==='cli'?'cli':'http');
      if(s.mode==='http'&&live())get('demo').checked=false;
      S?.setExplicitTarget?.({mode:null,providerId:null,client:'',model:mName,explicitConfirmed:false,sameOriginProven:null,referenceOnly:false});
      selectView('detect');
      changed();
      renderDisambigBar();
      pulseTargetStrip();
      scrollTop();
      toast('请在目标对象条下方显式确认本次检测渠道后再开始检测。');
      return;
    }

    s.disambig=null;
    s.disambigPending=false;
    s.referenceOnlyBanner=false;
    const uniq=disambig.uniqueCandidate;
    const chosenMode=uniq?.mode||(channelHint==='desktop'?'desktop':'cli');
    const chosenClient=uniq?.client||key;
    const selector=$(chosenMode==='desktop'?'fp-desk-client':'fp-id-cli-select');
    if(chosenMode!=='http'&&selector&&![...selector.options].some(x=>x.value===chosenClient)){
      toast('该客户端暂不支持独立采样，请改选 HTTP 独立对照渠道。');
      return;
    }
    s.mode=chosenMode;
    if(chosenMode!=='http'&&selector){selector.value=chosenClient;refresh(selector);}
    S?.setExplicitTarget?.({mode:chosenMode,providerId:null,client:chosenClient,model:mName,explicitConfirmed:true,sameOriginProven:true,referenceOnly:false});
    selectView('detect');
    changeSource();
    if(mName)$('fp-id-model').value=mName;
    changed();
    renderDisambigBar();
    pulseTargetStrip();
    scrollTop();
    toast(`已带入 ${key||chosenClient}${mName?' · '+mName:''}，已预览预算，确认后才会发起请求。`);
  }

  async function pickDisambigCandidate(el){
    const S=fpState();
    if(el.dataset.disambigInstance){
      s.disambigInstance=el.dataset.disambigInstance;
      S?.setSelectedPassiveRowKey?.(s.disambigInstance);
      const hit=(s.disambig?.instances||[]).find(i=>i.rowKey===s.disambigInstance);
      if(hit?.observedModel)$('fp-id-model').value=hit.observedModel;
      renderDisambigBar();
      return;
    }
    const mode=el.dataset.disambigMode;
    if(!mode)return;
    if(mode==='http'){
      const pid=el.dataset.disambigProvider||'';
      const prevModel=model();
      s.mode='http';
      if(pid==='demo'){
        get('demo').checked=true;
        s.disambigPending=false;
        s.referenceOnlyBanner=false;
        s.api?.setProviderUnlockedVisual?.(false);
        S?.setExplicitTarget?.({mode:'http',providerId:'demo',providerRevision:'',client:'',model:prevModel,explicitConfirmed:true,sameOriginProven:false,referenceOnly:false});
      }else{
        if(live())get('demo').checked=false;
        const found=(s.data?.customProviders?.profiles||[]).find(p=>p.id===pid)||null;
        if(found)s.provider=found;
        s.disambigPending=false;
        s.referenceOnlyBanner=true;
        s.api?.setProviderUnlockedVisual?.(false);
        if(found&&s.api?.activeProvider?.()?.id!==pid&&typeof s.api?.selectProviderById==='function'){
          await s.api.selectProviderById(pid);
        }
        if(prevModel)$('fp-id-model').value=prevModel;
        S?.setExplicitTarget?.({mode:'http',providerId:pid,providerRevision:found?.revision||'',client:'',model:model(),explicitConfirmed:true,sameOriginProven:false,referenceOnly:true});
      }
      renderDisambigBar();
      changed();
      return;
    }
    const cid=el.dataset.disambigClient||'';
    const sel=$(mode==='desktop'?'fp-desk-client':'fp-id-cli-select');
    if(sel&&cid){sel.value=cid;refresh(sel);}
    const prevModel=model();
    s.mode=mode;
    s.disambigPending=false;
    s.referenceOnlyBanner=false;
    s.api?.setProviderUnlockedVisual?.(false);
    S?.setExplicitTarget?.({mode,providerId:null,providerRevision:'',client:cid,model:prevModel,explicitConfirmed:true,sameOriginProven:true,referenceOnly:false});
    renderDisambigBar();
    changeSource();
    if(prevModel)$('fp-id-model').value=prevModel;
    changed();
  }

  function affectedMetricKeys(plan){
    const keys=new Set(['supplements']);
    const parts=plan?.parts||{};
    const intent=plan?.intent||'';
    if(parts.numbers||intent==='version'||intent==='routing'){
      ['nearest','compatible','version','routing','sufficiency','numeric','radar'].forEach(k=>keys.add(k));
    }
    if(parts.reasoning||parts.tools||parts.media){
      ['ability','sufficiency','radar'].forEach(k=>keys.add(k));
    }
    if(parts.context){
      ['environment','sufficiency','radar'].forEach(k=>keys.add(k));
    }
    if(parts.tokenizer||parts.distribution||parts.knowledge){
      ['nearest','compatible','version','sufficiency','radar'].forEach(k=>keys.add(k));
    }
    return keys;
  }

  function captureMetricSnapshot(doc){
    if(!doc?.result)return {};
    const r=doc.result, i=r.identity||{}, w=r.routing||{}, env=r.environment||{}, ab=r.ability||{};
    const sup=doc.supplements;
    return {
      supplements:sup?`${sup.count}|${sup.totalRequests}|${sup.totalSimulated}|${sup.lastUpdatedAt}|${sup.contrastCount}`:'0',
      numeric:`${r.valid}/${r.numericPlanned}|${r.independent}`,
      nearest:`${i.nearest||''}|${i.primary||''}`,
      compatible:`${i.compatible}|${i.batchCompatible}`,
      version:`${i.versionSupported}|${r.numericPlanned}`,
      routing:`${r.routingEnabled}|${w.v2Alert}|${w.v3Alarm}|${w.risk?.n||0}|${w.label||''}`,
      ability:`${ab.passed}/${ab.tested}/${ab.missing}|${ab.resolvedAnomalies||0}`,
      environment:`${env.passed}/${env.tested}/${env.failed}/${env.missing}|${env.historicalFailed||0}|${env.cacheMissing}`,
      sufficiency:`${r.independent}|${r.incomplete}|${r.hasHistoricalAnomaly}|${r.status}`,
      radar:JSON.stringify([
        [r.valid,r.numericPlanned],
        [r.distribution?.valid||0,r.distribution?.planned||0],
        ...Object.entries(r.capabilities||{}).map(([k,x])=>[k,x.tested,x.planned,x.failed]),
      ]),
    };
  }

  function diffMetricSnapshots(before,after){
    const changed=new Set();
    for(const k of Object.keys(after)){
      if(before[k]!==after[k])changed.add(k);
    }
    return changed;
  }
  const get=k=>$('sa-'+k);
  const all=(q,root=$('sa-root'))=>Array.from(root.querySelectorAll(q));
  const service=(op,p={})=>s.api.apiPost(scope+'service/'+op,p);
  const offline=()=>!!s.data?.installed&&!s.data?.useLiveHost;
  const live=()=>s.data?.useLiveHost&&!s.data?.isCapture;
  const local=()=>s.mode!=='desktop'&&(!live() || s.mode==='http'&&get('demo').checked);
  const model=()=>$('fp-id-model').value.trim();
  const client=()=>s.mode==='http'?(local()?'demo':s.provider?.id||''):$(s.mode==='cli'?'fp-id-cli-select':'fp-desk-client').value;
  const channel=()=>s.mode+':'+client().toLowerCase();
  const groups=()=>(s.data?.identification?.groups||[]).filter(g=>g.channel?.toLowerCase()===channel());
  const toast=x=>s.api.onToast(x);
  const showError=x=>{get('issue').textContent=x||'';get('issue').hidden=!x;};
  const scrollTop=()=>$('page-fingerprint').scrollTo({top:0,behavior:'instant'});
  const refresh=el=>window.BenchSelect?.refresh(el);
  const syncSegs=(immediate=false)=>requestAnimationFrame(()=>s.api?.syncSegPills?.(immediate));

  function settings(){
    get('checks').innerHTML=FLAGS.slice(0,6).map(k=>chip(k,t(k))).join('');
    get('d2-cards').innerHTML=D2_CARDS.map(d=>`
      <button type="button" class="sa-d2-card" role="radio" data-d2="${d.id}" aria-checked="${d.id===s.d2Engine}">
        <div class="sa-d2-card-head"><strong>${esc(d.name)}</strong>${tag(d.lim,d.id===s.d2Engine?'accent':'muted')}</div>
        <div class="sa-d2-card-desc"><span class="sa-d2-code">${esc(d.code)}</span> · ${esc(d.desc)}</div>
      </button>`).join('');

    const numField=([key,label,min,max])=>input(key,label,'number',
      `placeholder="${['concurrency','rounds','samplesPerCell','auditTarget','auditRate','maxSeconds','maxRequests'].includes(key)?'按方案':'未设置'}" min="${min}" max="${max}" step="${['inputPrice','outputPrice','maxCost','auditRate'].includes(key)?'any':'1'}"`);

    get('settings-proto').innerHTML=SELECTS_PROTO.map(x=>choose(...x)).join('')+
      input('auditDeployment','环境备注标识','text','placeholder="仅保留摘要（如 节点 B）" maxlength="96"');
    get('settings-sample').innerHTML=SELECTS_SAMPLE.map(x=>choose(...x)).join('')+
      NUMBERS_SAMPLE.map(numField).join('');
    get('settings-budget').innerHTML=NUMBERS_BUDGET.map(numField).join('');
    get('settings-audit').innerHTML=NUMBERS_AUDIT.map(numField).join('');

    get('extra-flags').innerHTML=FLAGS.slice(6).map(k=>chip(k,t(k))).join('')+
      Object.entries(EXTRA).map(([k,v])=>chip(k,v,'extra')).join('');
    for(const [key,name,values] of [['media','多模态',MEDIA],['context','上下文',CONTEXT]]){
      get(key+'-filters').innerHTML=`<div class="sa-line"><b>${name}子项</b>${chip(key+'-auto','自动匹配','auto')}</div>
        <div class="sa-grid-2">${values.map(k=>chip(k,t(k),key)).join('')}</div>`;
    }
    all('select',get('adv-drawer')).forEach(el=>refresh(el));
    get('target-strip').dataset.narrowCollapsed='true';
  }

  function openAdvDrawer(open){
    const wasOpen=s.advOpen;
    s.advOpen=!!open;
    const ov=get('adv-overlay'), dr=get('adv-drawer');
    if(!ov||!dr)return;
    ov.dataset.state=s.advOpen?'open':'closed';
    dr.dataset.state=s.advOpen?'open':'closed';
    dr.inert=!s.advOpen;
    get('adv-trigger')?.setAttribute('aria-expanded',String(s.advOpen));
    if(s.advOpen){
      updateOverrideBadges();
      get('adv-close')?.focus({preventScroll:true});
    }else if(wasOpen){
      get('adv-trigger')?.focus({preventScroll:true});
    }
  }

  function countOverrides(){
    let n=0;
    if(get('protocol').value!=='openai')n++;
    if(!get('engine').value.startsWith('d2')&&get('engine').value!=='auto')n++;
    if(get('reasoningMode').value!=='default')n++;
    if(get('auditDeployment').value.trim())n++;
    if(get('numericBudget').value!=='')n++;
    if(get('retentionDepth').value!=='')n++;
    for(const [k] of NUMBERS){if(get(k).value!=='')n++;}
    for(const k of Object.keys(EXTRA)){if(get(k).checked)n++;}
    if(!get('media-auto').checked)n++;
    if(!get('context-auto').checked)n++;
    return n;
  }

  function updateOverrideBadges(){
    const n=countOverrides();
    const badge=get('adv-count');
    if(badge){badge.hidden=n===0;badge.textContent=`已改 ${n} 项`;}
    const ovNote=get('adv-override');
    if(ovNote)ovNote.textContent=n?`已自定义 ${n} 项参数`:'当前为方案默认配置';
    const bdg=get('adv-budget');
    if(bdg&&s.ticket?.plan)bdg.textContent=V.costText(s.ticket.plan,s.ticket);
  }

  function applyPreset(name,reset=false){
    s.preset=name;s.custom=false;s.wordsExplicit=false;s.track='standard';
    const quick=name==='quick';
    FLAGS.forEach(k=>{get(k).checked=k==='identity'||(k==='distribution'?name==='deep':!quick);});
    for(const k of Object.keys(EXTRA)) get(k).checked=false;
    for(const k of ['media','context']) get(k+'-auto').checked=true;
    for(const k of ['engine','numericBudget','retentionDepth','reasoningMode']) {get(k).selectedIndex=0;refresh(get(k));}
    for(const k of ['rounds','samplesPerCell','retries']) get(k).value='';
    all('[data-preset]').forEach(x=>{
      const on=x.dataset.preset===name;
      x.setAttribute('aria-pressed',String(on));
      x.setAttribute('aria-selected',String(on));
    });
    if(reset) openAdvDrawer(false);
    if(s.data) changed();
    syncSegs(false);
  }

  function setTrack(track){
    if(s.track===track)return;
    s.track=track;
    const eng=get('engine');
    if(track==='d2'){
      eng.value=s.d2Engine;
    }else if(eng.value.startsWith('d2')){
      eng.value='auto';
    }
    refresh(eng);
    changed();
    syncSegs(false);
  }

  function selectD2Card(id){
    s.d2Engine=id;
    s.track='d2';
    get('engine').value=id;
    refresh(get('engine'));
    changed();
  }

  function updateTargetSummary(){
    const chNames={http:'HTTP',cli:'CLI',desktop:'桌面端'};
    get('sum-channel').textContent=chNames[s.mode]||s.mode;
    const prov=s.mode==='http'?(local()?'离线演示':s.provider?.name||'未连接服务商')
      :(s.mode==='cli'?($('fp-id-cli-select')?.selectedOptions?.[0]?.textContent||'CLI')
      :($('fp-desk-client')?.selectedOptions?.[0]?.textContent||'桌面端'));
    get('sum-provider').textContent=prov;
    get('sum-model').textContent=model()||'未选择模型';
  }

  function updateProfileStrip(){
    const box=get('profile-pills');
    if(!box)return;
    const m=model().toLowerCase();
    if(!m){box.innerHTML='<span>能力画像：请选择或输入目标模型</span>';return;}
    const cat=(s.data?.modelProfiles?.catalog||[]).find(r=>
      r.id.toLowerCase()===m || (r.aliases||[]).some(a=>a.toLowerCase()===m));
    const regNum=(s.registry?.records||[]).find(r=>r.model.toLowerCase()===m&&r.source==='Dubias');
    const regBeh=(s.registry?.records||[]).find(r=>r.model.toLowerCase()===m&&r.source!=='Dubias');
    const pills=[];
    if(regNum)pills.push(tag('数值参考已建档','accent'));
    if(regBeh)pills.push(tag('短回答参考已建档','accent'));
    if(cat?.capTag)pills.push(tag(cat.capTag,'muted'));
    else if(cat?.family)pills.push(tag(`家族 · ${cat.family}`,'muted'));
    if(!pills.length)pills.push(tag('未建档 · 通用能力与环境观察','muted'));
    box.innerHTML=`<span>能力画像：</span>${pills.join('')}`;
  }

  function pulseTargetStrip(){
    const el=get('target-strip');
    if(!el)return;
    el.classList.remove('sa-arrival-ring');
    void el.offsetWidth;
    el.classList.add('sa-arrival-ring');
    clearTimeout(pulseTargetStrip._t);
    pulseTargetStrip._t=setTimeout(()=>el.classList.remove('sa-arrival-ring'),1250);
  }

  function showChannel(){
    all('[data-mode]').forEach(x=>{
      const on=x.dataset.mode===s.mode;
      x.setAttribute('aria-pressed',String(on));
      x.setAttribute('aria-selected',String(on));
    });
    for(const k of ['cli','http','desktop']) get(k).hidden=k!==s.mode;
    get('demo-label').hidden=!live();
    get('fetch').hidden=s.mode!=='http'||local();
    get('fetch').disabled=!client()||!!s.catalogRequest;

    const srcEl=get('source');
    srcEl.textContent=offline()?'安装版离线':local()?'离线演示':s.mode==='desktop'?'桌面手动回采':s.mode==='cli'?'本机 CLI 启动':'实测接口';
    srcEl.dataset.tone=local()||s.mode==='desktop'?'accent':'warn';

    if(s.mode==='desktop'&&get('engine').value.startsWith('d2')){
      get('engine').value='auto';
      refresh(get('engine'));
    }
    const engVal=get('engine').value;
    const experiment=s.mode!=='desktop'&&engVal.startsWith('d2');
    s.track=experiment?'d2':'standard';
    if(experiment) s.d2Engine=engVal;

    get('track').hidden=s.mode==='desktop';
    all('[data-track]').forEach(x=>x.setAttribute('aria-selected',String(x.dataset.track===s.track)));
    get('track-standard').hidden=experiment;
    get('track-d2').hidden=!experiment;
    get('d2-channel-warn').hidden=!experiment||s.mode==='http';
    all('[data-d2]').forEach(x=>{
      const on=x.dataset.d2===s.d2Engine;
      x.setAttribute('aria-checked',String(on));
      const b=x.querySelector('.fp-badge');
      if(b)b.dataset.tone=on?'accent':'muted';
    });
    get('d2-note').hidden=!experiment;
    get('d2-note').textContent=experiment?'独立实验仅运行所选引擎，不并入常规可信基线。':'';
    get('extra-flags').hidden=experiment;

    get('protocol').disabled=s.mode!=='http';
    get('reset').hidden=!s.custom&&!experiment;
    const concVal=get('concurrency').value||'3';
    const protoTxt=get('protocol').selectedOptions[0]?.textContent||'OpenAI Chat';
    get('engine-summary').textContent=experiment
      ? (D2_CARDS.find(d=>d.id===s.d2Engine)?.name||'DeepSeek 实验')
      : s.mode==='desktop'?'桌面新会话 · 手动回采'
      : s.mode==='cli'?`临时会话 · 并发 ${concVal}`
      : `${protoTxt} · 并发 ${concVal}`;

    if(s.mode==='http'&&local()){
      $('fp-provider-name').textContent='内置演示';
      $('fp-provider-sub').title='';
      $('fp-provider-sub').textContent='离线样本 · 不连接外部接口';
      $('fp-provider-toggle').setAttribute('aria-label','管理接口，当前使用离线样本');
    }else if(s.mode==='http'){
      s.api.setProviderUnlockedVisual?.(Boolean(s.disambigPending));
      s.api.renderProviderUI();
    }

    for(const k of ['media','context']){
      get(k+'-filters').hidden=experiment || !get(k).checked || (s.mode==='cli' && k==='media');
      for(const check of all('[data-'+k+']')) check.disabled=get(k+'-auto').checked;
    }
    for(const k of ['tools','tokenizer','knowledge','dynamic','allowFilesApi','allowAdapt','deepCacheCheck',
                    'allowContextRetry','enableAudioComposite','reasoning','media','versionRefill']){
      const off=s.mode!=='http' && !(['reasoning'].includes(k)&&s.mode==='cli'||k==='media'&&s.mode==='desktop');
      get(k).disabled=off;
      get(k).closest('label').title=off?'当前渠道不支持此项':'';
    }
    for(const k of ['numericBudget','reasoningMode','retentionDepth','concurrency','rounds','retries','maxRequests',
                    'maxSeconds','maxInputTokens','maxOutputTokens','inputPrice','outputPrice','maxCost']){
      get(k).disabled=s.mode==='desktop' || (s.mode==='cli'&&['numericBudget','retentionDepth','retries'].includes(k));
    }
    for(const k of ['numericBudget','reasoningMode','retentionDepth','rounds','samplesPerCell','retries','auditTarget','auditRate']){
      const el=get(k);
      el.closest('.sa-field').hidden=experiment;
      if(experiment)el.disabled=true;
      else if(['samplesPerCell','auditTarget','auditRate'].includes(k))el.disabled=false;
    }
    if(!get('identity').checked && get('routing').checked) get('identity').closest('label').title='路由混用检测仍需共用数值采样';

    updateGroups();
    updateTargetSummary();
    updateProfileStrip();
    updateOverrideBadges();
    syncSegs(false);
  }

  function updateGroups(){
    const available=groups().flatMap(g=>(g.models||[]).filter(m=>m.name.toLowerCase()===model().toLowerCase())
      .map(m=>[g.id+'|'+m.id,g.name]));
    const group=get('group'),old=group.value;
    const html=opts([['','自动 · 同渠道同型号'],...available]);
    if(group.dataset.markup!==html){
      group.innerHTML=html;group.dataset.markup=html;
      if(available.some(([k])=>k===old))group.value=old;
      refresh(group);
    }
  }

  function config(){
    const cfg={mode:s.mode,preset:s.preset,model:model(),demo:local()};
    if(s.mode==='http'&&!local())Object.assign(cfg,{providerId:client(),providerRevision:s.provider?.revision||''});
    if(s.mode==='cli')cfg.cliAgent=client();
    if(s.mode==='desktop')cfg.client=client();
    const [groupId,groupModelId]=get('group').value.split('|');
    if(groupId)Object.assign(cfg,{groupId,groupModelId});
    for(const [k] of [...SELECTS,...NUMBERS,['auditDeployment']]){
      const el=get(k);
      if(el.value!==''&&!el.disabled)cfg[k]=el.type==='number'||k==='numericBudget'?Number(el.value):el.value;
    }
    if(cfg.engine?.startsWith('d2'))return cfg;
    for(const k of [...FLAGS,...Object.keys(EXTRA)]){
      if(k==='distribution'&&!s.wordsExplicit&&cfg.engine==='auto')continue;
      if(!get(k).disabled) cfg[k]=get(k).checked;
    }
    if(!get('media-auto').checked&&cfg.media)cfg.selectedProbes=MEDIA.filter(k=>get(k).checked);
    if(!get('context-auto').checked&&cfg.context)cfg.selectedPollution=CONTEXT.filter(k=>get(k).checked);
    return cfg;
  }

  function invalidateCatalog(){
    s.catalogRequest?.abort();
    s.catalogRequest=null;
    hideModels();
    s.modelList=[];
    s.modelMeta={};
  }

  function changeSource(){
    invalidateCatalog();
    s.lastReport=null;
    $('fp-id-model').value=s.savedChoices[channel()] || (local()?DEMOS[0]:'');
    if(s.mode==='cli'&&!local()){
      const x=s.data.cliOptions.find(x=>x.key===client());
      if(!model())$('fp-id-model').value=x?.activeModel||x?.configuredModel||'';
    }
    get('group').value='';
    changed();
  }

  function providerChanged(provider,items){
    if(!s.data)return;
    const before=s.provider;
    s.provider=provider;
    s.data.customProviders={activeId:provider?.id||'',profiles:items};
    s.ticket=null;s.pending=null;
    if(s.disambigPending&&provider){
      s.disambigPending=false;
      s.referenceOnlyBanner=Boolean(fpState()?.getState?.().activeEvent);
      s.api?.setProviderUnlockedVisual?.(false);
      fpState()?.setExplicitTarget?.({
        mode:'http',providerId:provider.id,providerRevision:provider.revision||'',client:'',
        model:model(),explicitConfirmed:true,sameOriginProven:false,referenceOnly:s.referenceOnlyBanner,
      });
      renderDisambigBar();
    }
    if(before?.id!==provider?.id&&live()&&provider)get('demo').checked=false;
    if(s.mode==='http'&&!s.busy)changeSource();
  }

  function disabled(canStart){
    get('start').disabled=!canStart||s.busy||offline()||s.disambigPending;
  }

  function rememberConfig(id,cfg){
    if(!id||!cfg)return;
    s.reportConfigs.delete(id);
    s.reportConfigs.set(id,cfg);
    if(s.reportConfigs.size>50)s.reportConfigs.delete(s.reportConfigs.keys().next().value);
  }

  function inputsValid(){
    if(!get('config').checkValidity())return false;
    return !all('input,select',get('adv-drawer')).some(el=>!el.disabled&&!el.checkValidity());
  }

  function changed(initial=false){
    if(s.busy||!s.data)return;
    const n=++s.version;
    s.ticket=null;s.config=null;s.pending=null;
    clearTimeout(s.timer);disabled(false);
    const hadOverlay=!!(s.report||s.guide||s.comparePair||s.diffViewData);
    if(!initial){
      clearTimeout(s.bhCollapseTimer);
      if(s.report)s.lastReport=s.report;
      s.report=null;s.guide=null;s.currentDoc=null;s.comparePair=null;s.diffViewData=null;s.diffTargetReport=null;s.onlyAbnormal=false;guideView();
    }
    showChannel();
    showError('');
    renderDisambigBar();
    get('cost').innerHTML=message(offline()?'离线安装模式不发起检测':s.disambigPending?'请先在上方消歧条显式选择检测渠道，再预览预算。':'正在计算预算…');
    const startSpan=get('start')?.querySelector('span');
    if(startSpan&&s.mode!=='desktop')startSpan.textContent='开始检测';
    if(s.mode==='desktop'&&!s.guide)guideView();
    if(s.disambigPending){
      if(!s.report&&!s.guide&&!s.comparePair)repaint();
      return;
    }
    const p=config();
    const err=offline()?'当前为离线安装模式，仅可查看历史记录。':
      !client()?'请先在上方对象条连接服务商或选择客户端。':
      !p.model?'请在上方对象条选择或输入目标模型 ID。':
      !inputsValid()?'请检查高级设置中的数值范围。':'';
    if(err){
      get('cost').innerHTML=message(err);
      if(!s.report&&!s.guide&&!s.comparePair)repaint();
      return;
    }
    if((hadOverlay || !get('report').innerHTML.trim()) && !s.report && !s.guide && !s.comparePair)repaint();
    s.savedChoices[channel()]=p.model;
    fpState()?.setExplicitTarget?.({
      mode:s.mode,
      providerId:s.mode==='http'&&!local()?client():null,
      providerRevision:s.mode==='http'&&!local()?(s.provider?.revision||''):'',
      client:s.mode==='http'?'':client(),
      model:p.model,
    });
    s.timer=setTimeout(()=>prepare(n,p),120);
  }

  async function prepare(n,p){
    try{
      const planReq={...p};
      if(s.lastPlanId)planReq.previousPlanId=s.lastPlanId;
      const activeEv=fpState()?.getState?.().activeEvent;
      if(activeEv?.eventRef?.eventId&&!activeEv.eventRef.legacy&&effectiveEventStatus(activeEv)!=='expired'){
        planReq.eventId=activeEv.eventRef.eventId;
      }
      const data=await service('plan',planReq);
      if(n!==s.version || s.busy)return;
      s.ticket=data;s.config=p;
      const plan=data.plan;
      const prevSnap=s.lastPlanSnapshot;
      s.lastPlanDiff=data.planDiff||deriveFallbackPlanDiff(prevSnap,plan);
      s.lastPlanId=plan.planId||'';
      s.lastPlanSnapshot=summarizePlan(plan);
      s.lastCostMeta=data.costMeta||V.costMetaOf(plan);
      s.lastCatalogCounter=data.catalogCounter||{
        sessionCatalogRequests:s.localCatalogRequests,
        catalogInferenceRequests:0,
        note:'目录查询不计入本次推理预算上限',
      };
      if(!s.wordsExplicit&&p.engine==='auto')get('distribution').checked=plan.flags.distribution;
      get('cost').innerHTML=V.cost(plan,data,s.localCatalogRequests);
      renderPlanDiff();
      if(plan.source==='loopback')get('source').textContent='本机接口';
      if(s.mode==='http'&&!plan.design.d2&&plan.protocol!==get('protocol').value){
        get('engine-summary').textContent=`按端点自动采用 ${plan.protocol}`;
      }
      for(const [key,allowed] of [['media',MEDIA],['context',CONTEXT]]){
        if(get(key+'-auto').checked)allowed.forEach(k=>get(k).checked=plan.design[key==='media'?'media':'contextProbes'].includes(k));
      }
      updateOverrideBadges();
      disabled(true);
      const startSpan=get('start')?.querySelector('span');
      if(startSpan){
        const deskPack=s.mode==='desktop'&&((plan.design?.media||[]).length||(plan.design?.contextProbes||[]).length);
        startSpan.textContent=s.mode==='desktop'?(deskPack?'生成黑洞测试包':'开始桌面检测'):'开始检测';
      }
      if(!s.guide)guideView();
      if(!s.report&&!s.guide&&!s.comparePair)repaint();
    }catch(error){
      if(n!==s.version)return;
      get('cost').innerHTML=message('当前配置暂无法生成预算，请检查下方提示。');
      showError(error.message);disabled(false);
      if(!s.guide)guideView();
      if(!s.report&&!s.guide&&!s.comparePair)repaint();
    }
  }

  function sparkForReport(doc){
    if(!doc||!s.history?.items?.length)return [];
    const ctx=doc.result.context;
    const same=s.history.items
      .filter(x=>x.channelId===ctx.channelId&&x.model===ctx.claimedModel&&x.ability?.planned>0&&(x.ability?.tested||0)>0)
      .slice(0,6).reverse();
    return same.map(x=>{
      const pct=Math.round((x.ability.passed/Math.max(1,x.ability.tested))*100);
      return {pct:Math.max(0,Math.min(100,pct)),warn:!!(x.alarm||x.v2Alert),tip:`${V.time(x.at)} · 能力通过 ${x.ability.passed}/${x.ability.tested} (${pct}%) · ${x.title}`};
    });
  }

  function repaint(){
    if(!s.data||(s.busy&&!s.supplementing))return;
    const compEl=get('compare'), rptEl=get('report'), headActs=get('report-head-actions');
    if(s.diffViewData||s.comparePair){
      const diffData=s.diffViewData||V.buildFallbackDiffView(s.comparePair[0],s.comparePair[1],'pair');
      const lvl=diffData.comparability?.level||'insufficient_evidence';
      get('phase').textContent=diffData.comparability?.label||'差异解释';
      get('phase').dataset.tone=lvl==='comparable'?'ok':(lvl==='reference_only'?'warn':'muted');
      headActs.innerHTML='';
      compEl.hidden=false;
      compEl.innerHTML=V.diffView(diffData,{offline:offline(),busy:s.busy});
      rptEl.hidden=true;
      return;
    }
    compEl.hidden=true;
    compEl.replaceChildren();
    rptEl.hidden=false;

    const deskStandby=!s.guide&&s.mode==='desktop'&&!s.report&&!offline();
    const resHead=document.querySelector('.sa-results-head .sa-heading span');
    if(resHead)resHead.textContent=(deskStandby||(s.guide&&!s.report))?'黑洞桌面测试':'综合报告';

    const readyPlan=!s.report&&!s.guide&&!deskStandby&&!offline()&&!!s.ticket?.plan;
    get('phase').textContent=s.supplementing?'补测中':s.report?t(s.report.result.status):s.guide?(s.guide.destroyed?'已清理':'进行中'):deskStandby?'待命预览':readyPlan?'就绪':'待检测';
    get('phase').dataset.tone=s.supplementing?'accent':s.report?.result.warning?'warn':(s.report?'ok':s.guide||deskStandby||readyPlan?'accent':'muted');
    headActs.innerHTML=s.report&&!s.supplementing
      ? `${s.mode==='desktop'&&!s.guide?button('bh-new-session','返回黑洞测试'):''}${button('compare-prev','同模型对比')}${button('verify','本地验签')}`
      : '';

    const provName=s.mode==='http'?(local()?'离线演示':s.provider?.name||''):'';
    const isIdle=!s.report&&!s.guide&&!deskStandby&&(offline()||!s.ticket?.plan);
    const idleSig=isIdle?`${offline()?'off':'idle'}:${s.lastReport?1:0}`:'';
    if(isIdle&&rptEl.querySelector('.sa-ready-split')?.dataset.idleSig===idleSig){
      replayIdleDial(0);
      return;
    }
    rptEl.innerHTML=s.report
      ? V.report(s.report,s.api.mode(),true,{
          onlyAbnormal:s.onlyAbnormal,
          sparkSeries:sparkForReport(s.report),
          catalog:s.data?.modelProfiles?.catalog,
          supplementing:s.supplementing,
          pendingKeys:s.supplementing?.affectedKeys,
          updatedKeys:s.changedMetricKeys,
        })
      : (s.guide||deskStandby) ? '' : V.ready(s.ticket?.plan,s.mode,offline(),!!s.lastReport,provName,s.data?.modelProfiles?.catalog);

    requestAnimationFrame(()=>V.paintCoverageRadar(rptEl));
  }

  function paintTheme(){
    V.paintCoverageRadar(get('root'));
  }

  function progress(data){
    if(!data)return;
    if(!data.active){
      if(s.attachedRun)finishAttachedProgress(data);
      return;
    }
    if(data.kind!=='service')return;
    if(!s.busy){
      attachActiveProgress(data);
      return;
    }
    s.cancelling=Boolean(data.cancelling);
    get('progress').hidden=false;
    get('progress').innerHTML=V.progress(data,s.pending?.ticket?.plan||null);
    if(s.cancelling){
      get('cancel').disabled=true;
      get('cancel').textContent='已请求取消，等待在途结束…';
    }
  }

  function stopRecoveryPoll(){
    if(s.recoveryPoll){clearInterval(s.recoveryPoll);s.recoveryPoll=0;}
  }

  async function finishAttachedProgress(prog){
    if(!s.attachedRun)return;
    stopRecoveryPoll();
    s.attachedRun=false;
    s.cancelling=false;
    busy(false);
    await handleCompletedRecovery(prog||{active:false},{wasAttached:true});
    repaint();
    const n=++s.version;
    if(!s.disambigPending)await prepare(n,config());
  }

  function attachActiveProgress(prog){
    if(!prog||!prog.active)return;
    s.attachedRun=true;
    s.cancelling=Boolean(prog.cancelling);
    s.recoveryBannerData=null;
    renderRecoveryAndReceipt();
    if(s.view!=='detect')selectView('detect');
    const inPlace=Boolean(prog.parentId&&s.report?.evidence?.id===prog.parentId);
    busy(true,{inPlace,attachedProg:prog});
    get('progress').hidden=false;
    get('progress').innerHTML=V.progress(prog,s.pending?.ticket?.plan||null);
    if(s.cancelling){
      get('cancel').disabled=true;
      get('cancel').textContent='已请求取消，等待在途结束…';
    }
    stopRecoveryPoll();
    let reading=false;
    s.recoveryPoll=setInterval(async()=>{
      if(reading||!s.attachedRun)return;
      reading=true;
      try{
        const res=await service('progress');
        const next=res?.progress||{active:false};
        if(next.active){
          s.cancelling=Boolean(next.cancelling);
          get('progress').hidden=false;
          get('progress').innerHTML=V.progress(next,s.pending?.ticket?.plan||null);
          if(s.cancelling){
            get('cancel').disabled=true;
            get('cancel').textContent='已请求取消，等待在途结束…';
          }
        }else{
          await finishAttachedProgress(next);
        }
      }catch{/* keep polling until backend responds; never auto-rerun */}
      finally{reading=false;}
    },950);
  }

  async function handleCompletedRecovery(prog,{wasAttached=false}={}){
    const S=fpState();
    const inflight=S?.loadInflightRun?.()||null;
    const lc=prog?.lastCompleted||null;
    const matchedLc=Boolean(
      lc&&(lc.rootId||lc.reportId)&&(
        wasAttached
        ||(inflight&&(!lc.planId||lc.planId===inflight.planId||(inflight.runId&&lc.reportId===inflight.runId)))
      )
    );
    if(matchedLc){
      S?.clearInflightRun?.();
      try{
        const rep=await service('report',{id:lc.rootId||lc.reportId});
        if(rep?.report){
          s.report=rep.report;
          s.lastReport=rep.report;
          s.comparePair=null;
          s.recoveryBannerData=null;
          if(lc.accounting){
            s.receiptData={...lc.accounting,stop:lc.stop||lc.accounting.stop};
            s.receiptMeta={recovered:true,mode:rep.report.evidence?.plan?.mode||'http'};
          }
          renderRecoveryAndReceipt();
          repaint();
          toast('断连期间检测已完成，已自动加载落库结果（未重跑）。');
          return true;
        }
      }catch{/* fall through to history check */}
    }
    if(inflight){
      S?.clearInflightRun?.();
      let items=[];
      try{
        const hist=await service('history',{limit:5});
        items=hist?.items||[];
      }catch{/* ignore */}
      s.recoveryBannerData={
        title:'上次检测在断连期间中断 · 状态待核',
        message:'已停止自动重发任何推理请求，请先核对下方最近历史记录与上游渠道账单，再决定是否手动发起检测。',
        items,
      };
      renderRecoveryAndReceipt();
      toast('断连期间状态待核，已停止自动重发，请先核对最近历史与渠道账单。');
      return true;
    }
    return false;
  }

  async function recoverInflight(trigger='activate'){
    if(s.recovering||(s.busy&&!s.attachedRun)||!s.api)return;
    s.recovering=true;
    try{
      const res=await service('progress');
      const prog=res?.progress||{active:false};
      if(prog.active){
        attachActiveProgress(prog);
      }else if(s.attachedRun){
        await finishAttachedProgress(prog);
      }else{
        await handleCompletedRecovery(prog,{wasAttached:false});
      }
    }catch{/* read-only recovery never triggers a run */}
    finally{s.recovering=false;}
  }

  function dialog(title,content,key,footer='',{preserveOrigin=false}={}){
    const d=get('dialog'), foot=get('dialog-foot');
    if(!d.open&&!preserveOrigin){
      s.dialogOrigin=document.activeElement;
    }
    s.panel=key;
    d.dataset.panel=key||'';
    get('panel-title').textContent=title;
    get('dialog-body').innerHTML=content;
    if(foot){
      foot.innerHTML=footer||'';
      foot.hidden=!footer;
    }
    if(!d.open)d.showModal();
    get('dialog-body').scrollTop=0;
    // Safe default focus: never land on "确认并开始" so accidental Enter cannot spend money.
    const safeFocus=key==='confirm'
      ? (foot.querySelector('[data-act="close"]')||get('panel-title')||get('close'))
      : (get('panel-title')||get('close'));
    safeFocus?.focus?.({preventScroll:true});
    requestAnimationFrame(()=>V.paintCoverageRadar(get('dialog-body')));
  }
  function restoreDialogFocus(){
    const origin=s.dialogOrigin;
    s.dialogOrigin=null;
    if(origin&&origin.isConnected&&typeof origin.focus==='function'){
      origin.focus({preventScroll:true});
    }
  }
  function close({restoreFocus=true}={}){
    const d=get('dialog'), foot=get('dialog-foot');
    if(d.open)d.close();
    d.dataset.panel='';
    if(foot){foot.hidden=true;foot.replaceChildren();}
    s.panel='';s.batchViewRaw=false;s.batchReturnDoc=null;s.staleConfirmCtx=null;
    if(restoreFocus)restoreDialogFocus();
  }
  function dialogError(e){
    if(!get('dialog').open){showError(e.message);toast(e.message);return;}
    get('dialog-body').querySelector('.sa-issue')?.remove();
    const item=document.createElement('div');item.className='sa-issue';item.setAttribute('role','alert');
    item.textContent=e.message;get('dialog-body').prepend(item);get('dialog-body').scrollTop=0;
  }

  function showStaleAuthorizationDialog(err,ctx){
    const {ticket,body,targetDoc}=ctx;
    s.staleConfirmCtx={body,targetDoc,stalePlanId:ticket?.plan?.planId||''};
    const diff=err.planDiff||s.lastPlanDiff;
    const p=ticket.plan;
    const provider=(s.data.customProviders?.profiles||[]).find(x=>x.id===p.binding.provider);
    const noticeHtml=`<div class="sa-issue" role="alert">${esc(err.message||'原授权已失效，0 次推理请求发出，请重新预览预算后确认。')}</div>`;
    const bodyHtml=noticeHtml+V.breakdown(p,{
      providerName:provider?.name||'',
      catalog:s.data?.modelProfiles?.catalog,
      costMeta:ticket.costMeta||s.lastCostMeta,
      catalogCounter:ticket.catalogCounter||s.lastCatalogCounter,
      localCatalogCount:s.localCatalogRequests,
      planDiff:diff,
      diffTitle:'授权已失效 · 计划变更明细（0 推理发出）',
      expandDetails:false,
    });
    const foot=`<div class="sa-dialog-foot-meta">
        <strong>原授权已失效 · 尚未发送推理请求</strong>
        <small>点击「重新预览并确认」获取最新预算与新授权令牌</small>
      </div>
      <div class="sa-buttons sa-confirm">${button('close','返回修改','','soft-btn')}${button('repreview-confirm','重新预览并确认','','soft-btn primary')}</div>`;
    dialog('计划已变更 · 原授权已失效',bodyHtml,'confirm',foot,{preserveOrigin:true});
  }

  function confirmPlan(ticket,body,extra=false,targetDoc=null){
    if(!ticket||s.busy)return;
    const p=ticket.plan;
    const isSup=isSupplementIntent(p.intent);
    const isRepeat=p.intent==='repeat';
    s.pending={ticket,body,version:s.version,targetDoc};
    s.staleConfirmCtx=null;
    if(!extra && (p.source==='simulation'||p.source==='manual'))return execute();
    const provider=(s.data.customProviders?.profiles||[]).find(x=>x.id===p.binding.provider);
    const target=provider?provider.name:p.binding.channel;
    const msg=p.contrast
      ? `检测到模型、渠道、协议或关键参数与原报告不同，本次补测将归入当前报告的「独立对照批次」，不与主统计直接混合；达到上限或点击取消将立即停止。`
      : isSup
      ? `将针对「${target}」的 ${p.model} 执行${p.intent==='routing'?'追加混用采样':t(p.intent)}，完成后自动原地更新当前报告（底层独立分批留存，历史异常与已有有效证据不会被抹除或覆盖）。`
      : isRepeat
      ? `将针对「${target}」的 ${p.model} 独立执行整轮重测并生成新报告，完成后可与原报告并排对比；原报告完整保留。`
      : `本次将访问「${target}」检测 ${p.model}，可能产生渠道费用；达到上限或点击取消将立即停止新请求。`;
    const subFoot=p.contrast
      ? '归入独立对照批次 · 不与主统计直接混合'
      : isSup
      ? '完成后原地更新当前报告 · 底层独立保留本批次证据'
      : isRepeat
      ? '新建独立报告并与原报告对比 · 达到上限或取消立即停止'
      : '达到上限或点击取消将立即停止新请求';
    const title=p.contrast?'确认执行独立对照补测':isSup?`确认${p.intent==='routing'?'追加混用采样':t(p.intent)}`:isRepeat?'确认执行整轮重测':'确认发送真实请求';
    const foot=`<div class="sa-dialog-foot-meta">
        <strong>${esc(V.costText(p,ticket))}</strong>
        <small>${esc(subFoot)}</small>
      </div>
      <div class="sa-buttons sa-confirm">${button('close','返回修改','','soft-btn')}${button('approve','确认并开始','','soft-btn primary')}</div>`;
    dialog(title,
      V.breakdown(p,{
        notice:msg,
        providerName:provider?.name||'',
        catalog:s.data?.modelProfiles?.catalog,
        costMeta:ticket.costMeta||s.lastCostMeta,
        catalogCounter:ticket.catalogCounter||s.lastCatalogCounter,
        localCatalogCount:s.localCatalogRequests,
        planDiff:ticket.planDiff||s.lastPlanDiff,
        expandDetails:false,
      }),
      'confirm',foot);
  }

  async function planRetest(body,stillCurrent,targetDoc=null){
    const planReq={...body,previewBudget:true};
    if(s.lastPlanId)planReq.previousPlanId=s.lastPlanId;
    const ticket=await service('plan',planReq);
    if(s.busy||!stillCurrent())return;
    s.budgetEdit=null;
    if(!ticket.budgetBlocked)return confirmPlan(ticket,body,true,targetDoc);
    s.pending=null;
    s.budgetEdit={body,version:s.version,targetDoc};
    const {limit,minimum}=ticket;
    const foot=`<div class="sa-dialog-foot-meta"><small>其他预算与限价保护保持不变</small></div>
      <div class="sa-buttons sa-confirm">${button('close','取消','','soft-btn')}${button('reprice','重新计算预算','','soft-btn primary')}</div>`;
    dialog('调整增量请求上限',
      message(`当前上限最多 ${limit} 次，但完成首个检测单元至少需要 ${minimum} 次；本次尚未发送任何请求。`)+
      pair('目标模型',body.model)+
      input('retry-limit','本次增量请求上限','number',`required min="${minimum}" max="10000" step="1" value="${limit}"`)+
      message('其他预算与限价保护保持不变，重算后仍需确认，不会改动原报告或主配置。'),
      'budget-edit',foot);
  }

  function busy(value,{inPlace=false,attachedProg=null}={}){
    s.busy=value;
    const det=get('detect');
    if(det)det.dataset.busy=String(Boolean(value));
    get('options').disabled=value;
    get('start').hidden=value;
    get('cancel').hidden=!value;
    get('cancel').disabled=false;
    get('cancel').textContent='取消检测';
    disabled(!!s.ticket);
    all('[data-panel="groups"]').forEach(el=>el.disabled=value);
    if(value){
      openAdvDrawer(false);
      get('phase').textContent=inPlace?'补测中':'检测中';
      get('phase').dataset.tone='accent';
      get('report-head-actions').innerHTML='';
      get('progress').hidden=false;
      const plan=s.pending?.ticket?.plan||null;
      get('progress').innerHTML=V.progress(attachedProg||{},plan);
      if(inPlace){
        repaint();
      }else{
        get('report').innerHTML=V.working(plan||{model:attachedProg?.model||model()||'目标模型'},s.data?.modelProfiles?.catalog);
      }
    }else{
      clearInterval(s.poll);
      s.poll=0;
      stopRecoveryPoll();
      get('progress').hidden=true;
    }
  }

  async function execute(){
    if(s.busy||s.submittingRun||!s.pending)return;
    const {ticket,body,version,targetDoc}=s.pending;
    if(version!==s.version)throw new Error('当前配置与计划已不一致，请刷新预算后再试。');
    s.submittingRun=true;
    const approveBtn=get('dialog-foot')?.querySelector('[data-act="approve"]');
    if(approveBtn){approveBtn.disabled=true;approveBtn.textContent='提交授权中…';}
    const savedOrigin=s.dialogOrigin;
    close({restoreFocus:false});hideModels();s.api.closeProviderDrawer?.();
    s.dialogOrigin=savedOrigin;
    if(s.view!=='detect')selectView('detect');
    const isSup=isSupplementIntent(body.intent)&&Boolean(body.parentId);
    const anchorDoc=isSup?(targetDoc||(s.report?.evidence?.id===body.parentId?s.report:null)):null;
    const inPlace=Boolean(isSup&&anchorDoc);
    const before={report:anchorDoc||s.report,guide:s.guide};
    const beforeSnap=inPlace?captureMetricSnapshot(anchorDoc):null;
    const openDetails=inPlace?all('.sa-evidence .sa-detail',get('report')).map(d=>d.open):[];

    clearTimeout(s.changedMetricTimer);
    s.changedMetricKeys=new Set();
    s.recoveryBannerData=null;
    s.receiptData=null;
    renderRecoveryAndReceipt();
    if(inPlace){
      s.report=anchorDoc;
      s.lastReport=anchorDoc;
      s.comparePair=null;
      s.supplementing={rootId:body.parentId,intent:body.intent,plan:ticket.plan,affectedKeys:affectedMetricKeys(ticket.plan)};
    }else{
      s.report=null;s.lastReport=null;s.guide=null;s.currentDoc=null;s.comparePair=null;s.onlyAbnormal=false;
      s.supplementing=null;
    }
    guideView();showError('');
    const clientAttemptId=newAttemptId();
    const payload={...body,planId:ticket.plan.planId,authorization:ticket.authorization,accept:true,clientAttemptId};
    if(ticket.plan.source!=='manual'){
      fpState()?.saveInflightRun?.({
        planId:ticket.plan.planId,
        parentId:body.parentId||'',
        intent:body.intent||'new',
        model:ticket.plan.model,
        channel:ticket.plan.binding?.channel||channel(),
        clientAttemptId,
        startedAt:Date.now(),
      });
    }
    busy(true,{inPlace});
    get('cost').innerHTML=V.cost(ticket.plan,ticket,s.localCatalogRequests);
    if(ticket.plan.source!=='manual'){
      let reading=false;
      s.poll=setInterval(async()=>{
        if(reading||!s.busy)return;
        reading=true;
        try{progress((await service('progress')).progress);}catch{/* WS authoritative */}
        finally{reading=false;}
      },950);
    }
    if(!inPlace)scrollTop();
    let updatedReport=null;
    let keepStaleDialog=false;
    let attachedOnDuplicate=false;
    let shouldRecoverDisconnect=false;
    try{
      const result=await service('run',payload);
      fpState()?.clearInflightRun?.();
      if(result.receipt){
        s.receiptData=result.receipt;
        s.receiptMeta={recovered:false,mode:ticket.plan.mode};
        renderRecoveryAndReceipt();
      }
      if(result.report){
        updatedReport=result.report;
        s.report=result.report;
        s.lastReport=result.report;
        rememberConfig(result.report.evidence.id,body);
        if(inPlace&&beforeSnap){
          s.changedMetricKeys=diffMetricSnapshots(beforeSnap,captureMetricSnapshot(result.report));
          const latestBatch=result.report.supplements?.batches?.slice(-1)[0];
          if(latestBatch?.role==='contrast'){
            toast('检测到模型、渠道、协议或环境变化，本次结果已归入独立对照批次，未并入主统计。');
          }else{
            const label=body.intent==='routing'?'追加混用采样':t(body.intent);
            toast(`${label}完成，当前报告已自动原地更新。`);
          }
        }else if(body.intent==='repeat'){
          toast('整轮重测完成，已新建独立报告，可点击「同模型对比」对照原报告。');
        }
      }
      if(result.guide){
        clearTimeout(s.bhCollapseTimer);
        s.guide=result.guide;
        refreshPendingGuides();
      }
    }catch(e){
      s.report=before.report;s.guide=before.guide;
      if(e.code==='authorization_invalidated'||e.code==='plan_drifted'){
        fpState()?.clearInflightRun?.();
        if(e.planDiff)s.lastPlanDiff=e.planDiff;
        renderPlanDiff();
        keepStaleDialog=true;
        s.supplementing=null;
        s.ticket=null;s.pending=null;s.submittingRun=false;busy(false);
        showStaleAuthorizationDialog(e,{ticket,body,targetDoc});
        return;
      }
      if(e.code==='duplicate_submit'){
        fpState()?.clearInflightRun?.();
        toast(e.message||'该授权已提交，未重复发送请求。');
        if(e.progress?.active){
          attachedOnDuplicate=true;
          s.supplementing=null;s.ticket=null;s.pending=null;s.submittingRun=false;busy(false);
          attachActiveProgress(e.progress);
          return;
        }
        const dupId=e.rootId||e.reportId;
        if(dupId){
          try{
            const rep=await service('report',{id:dupId});
            if(rep?.report){s.report=rep.report;s.lastReport=rep.report;updatedReport=rep.report;}
          }catch{/* ignore */}
        }
      }else if(!e.status||e.status>=500){
        shouldRecoverDisconnect=true;
        const note='连接中断，已停止自动重发，正在核对运行进度与落库记录…';
        showError(note);toast(note);
      }else{
        fpState()?.clearInflightRun?.();
        const note=e.message+(s.report?'；以下保留原报告。':'');
        showError(note);toast(note);
      }
    }finally{
      s.submittingRun=false;
      if(keepStaleDialog||attachedOnDuplicate)return;
      s.supplementing=null;
      s.ticket=null;s.pending=null;busy(false);
      if(s.guide){
        guideView();
        if(!s.guide.destroyed)window.BenchBlackHole?.respawn?.();
      }
      repaint();
      if(inPlace&&openDetails.length){
        all('.sa-evidence .sa-detail',get('report')).forEach((d,idx)=>{if(openDetails[idx])d.open=true;});
      }
      if(s.changedMetricKeys.size){
        s.changedMetricTimer=setTimeout(()=>{
          s.changedMetricKeys=new Set();
          all('[data-updated="true"]',get('report')).forEach(el=>el.removeAttribute('data-updated'));
        },2500);
      }
      if(shouldRecoverDisconnect){
        await recoverInflight('run_disconnect');
      }else{
        const n=++s.version;
        if(!s.disambigPending)await prepare(n,config());
        if(s.view==='history'||(updatedReport&&s.history))history();
      }
    }
  }

  async function cancel(){
    if(!s.busy)return;
    s.cancelling=true;
    const el=get('cancel');el.disabled=true;el.textContent='已请求取消，等待在途结束…';
    const inlineBtn=get('progress')?.querySelector('[data-act="cancel-run"]');
    if(inlineBtn){inlineBtn.disabled=true;inlineBtn.textContent='等待在途结束…';}
    toast('已请求取消：仅停止未派发请求，在途请求可能已产生渠道计费。');
    try{await s.api.apiPost(scope+'cancel',{});}
    catch(e){
      s.cancelling=false;
      el.disabled=false;el.textContent='重试取消';
      if(inlineBtn){inlineBtn.disabled=false;inlineBtn.textContent='重试取消';}
      showError(e.message);
    }
  }

  function replayIdleDial(delayMs=0){
    const el=get('report')?.querySelector('.sa-emblem[data-state="idle"]');
    if(!el)return;
    el.style.setProperty('--sa-dial-delay',`${Math.max(0,delayMs)}ms`);
    el.classList.remove('sa-emblem-idle');
    void el.offsetWidth;
    el.classList.add('sa-emblem-idle');
  }

  function selectView(key){
    s.view=key;
    all('#sa-view-tabs [data-view]').forEach(x=>x.setAttribute('aria-selected',String(x.dataset.view===key)));
    const map={detect:get('detect'),history:get('history'),passive:get('passive'),library:get('library')};
    Object.entries(map).forEach(([k,el])=>{
      if(!el)return;
      const wasHidden=el.hidden;
      el.hidden=k!==key;
      if(k===key&&wasHidden){
        el.classList.remove('fp-pane-anim');
        void el.offsetWidth;
        el.classList.add('fp-pane-anim');
      }
    });
    if(key==='detect')replayIdleDial();
    if(key==='history')history();
    if(key==='passive')requestAnimationFrame(()=>window.BenchFingerprint.syncPill());
    if(key==='library')renderLibrary();
    renderEventBanner();
    renderDisambigBar();
    syncSegs(false);
    scrollTop();
  }

  function modelOptions(){
    const catalogById=new Map((s.data?.modelProfiles?.catalog||[]).map(row=>[row.id.toLowerCase(),row]));
    const build=(id,note)=>{
      const cat=catalogById.get(id.toLowerCase());
      const aliases=cat?.aliases||[];
      const family=cat?.seriesLabel||cat?.family||'其他型号';
      const extra=[id,note,cat?.displayName,cat?.seriesLabel,cat?.family,...aliases,...(cat?.keywords||[])]
        .filter(Boolean).join(' ').toLowerCase();
      return {id,note,family,aliases,search:extra};
    };
    if(s.modelList.length)return s.modelList.map(x=>{
      const cat=catalogById.get(x.toLowerCase());
      const ep=s.modelMeta?.[x]||s.modelMeta?.[x.toLowerCase()];
      const parts=['服务商返回'];
      if(ep?.contextWindow){
        const ctx=Number(ep.contextWindow);
        parts.push(ctx>=1000000?`${+(ctx/1000000).toFixed(2)}M ctx`:`${Math.round(ctx/1024)}K ctx`);
      }
      if(Array.isArray(ep?.inputModalities)&&ep.inputModalities.length){
        const modMap={text:'文',image:'图',audio:'音',video:'视',pdf:'PDF',file:'文件'};
        parts.push(ep.inputModalities.map(m=>modMap[m]||m).join('/'));
      }else if(cat?.capTag){
        parts.push('参考:'+cat.capTag);
      }
      return build(x,parts.join(' · '));
    });
    const listMap=new Map();
    const put=(id,note)=>{if(id&&!listMap.has(id))listMap.set(id,build(id,note));};
    if(local())DEMOS.forEach(x=>put(x,'离线演示样本'));
    if(s.mode==='cli'&&!local()){
      const opt=s.data.cliOptions.find(x=>x.key===client());
      [opt?.activeModel,opt?.configuredModel,opt?.observedModel].filter(Boolean).forEach(x=>put(x,'客户端已配置'));
    }
    for(const g of groups())for(const item of g.models||[])put(item.name,'本机分组');
    for(const row of s.data.modelProfiles?.catalog||[])put(row.id,row.capTag||row.family);
    for(const row of s.registry?.records||[])put(row.model,row.source==='Dubias'?'数值参考':row.source==='Pamela'?'短回答参考':'参考库');
    return [...listMap.values()];
  }

  function hideModels(){
    const menu=$('fp-spec-model-drawer');
    if(!menu)return;
    menu.dataset.open='false';
    clearTimeout(s.modelDrawerTimer);
    s.modelDrawerTimer=setTimeout(()=>{if(menu.dataset.open!=='true')menu.hidden=true;},180);
    $('fp-id-model').setAttribute('aria-expanded','false');
    $('fp-id-model').removeAttribute('aria-activedescendant');
  }

  function showModels(filter=false){
    const rawTerm=filter?model().toLowerCase():'', menu=$('fp-spec-model-drawer');
    if(!menu)return;
    clearTimeout(s.modelDrawerTimer);
    const tokens=rawTerm.split(/\s+/).filter(Boolean);
    const allOpts=modelOptions();
    let matched=allOpts;
    if(tokens.length){
      matched=allOpts
        .map(item=>{
          if(!tokens.every(tok=>item.search.includes(tok)))return null;
          const low=item.id.toLowerCase();
          const hitAlias=item.aliases.find(a=>a.toLowerCase()===rawTerm||a.toLowerCase().includes(rawTerm));
          const rank=low===rawTerm?0:item.aliases.some(a=>a.toLowerCase()===rawTerm)?1:
            low.startsWith(rawTerm)?2:hitAlias?3:low.includes(rawTerm)?4:5;
          const note=hitAlias&&!low.includes(rawTerm)?`别名 ${hitAlias} · ${item.note}`:item.note;
          return {id:item.id,note,family:item.family,rank};
        })
        .filter(Boolean)
        .sort((a,b)=>a.rank-b.rank);
    }
    const items=matched.slice(0,90);
    const lead=s.modelList.length?'本次目录查询返回 · 请核对版本':local()?'前 4 项含离线演示样本 · 支持别名与系列搜索':'本地参考目录 · 支持别名搜索（不代表该服务商已部署）';
    const more=matched.length>items.length?`（显示前 ${items.length}/${matched.length}）`:'';
    let lastFam='';
    const rowsHtml=items.map(({id,note,family},idx)=>{
      const famHead=!tokens.length&&family&&family!==lastFam
        ? `<div class="fp-spec-model-group-head"><span>${esc(family)}</span></div>` : '';
      lastFam=family;
      return `${famHead}<button type="button" class="fp-spec-model-opt" role="option" tabindex="-1" data-model="${esc(id)}" id="sa-model-${idx}">
        <span class="fp-spec-model-opt-main">
          <span class="fp-spec-model-opt-id">${esc(id)}</span>
          <span class="fp-spec-model-opt-sub">${esc(note)}</span>
        </span>
      </button>`;
    }).join('');
    menu.innerHTML=`<small>${esc(lead+more)}</small>${rowsHtml||message('未命中本地目录，可直接使用当前输入的完整模型 ID。')}`;
    menu.hidden=false;
    void menu.offsetHeight;
    menu.dataset.open='true';
    $('fp-id-model').setAttribute('aria-expanded','true');
    s.modelFocus=Math.max(0,items.findIndex(({id})=>id===model()));
    markModel();
  }

  function markModel(){
    const menu=$('fp-spec-model-drawer'),items=all('[data-model]',menu);
    if(!items.length)return;
    s.modelFocus=(s.modelFocus+items.length)%items.length;
    items.forEach((x,i)=>x.setAttribute('aria-selected',String(i===s.modelFocus)));
    const cur=items[s.modelFocus];
    $('fp-id-model').setAttribute('aria-activedescendant',cur.id);
    if(cur.offsetTop<menu.scrollTop||cur.offsetTop+cur.offsetHeight>menu.scrollTop+menu.offsetHeight)
      menu.scrollTop=Math.max(0,cur.offsetTop-45);
  }

  async function fetchModels(){
    if(!client()||s.busy||local()||s.catalogRequest)return;
    invalidateCatalog();
    showError('');
    const key=channel(),proto=get('protocol').value;
    const request=new AbortController();
    const current=()=>s.catalogRequest===request&&key===channel()&&proto===get('protocol').value&&!s.busy;
    s.catalogRequest=request;get('fetch').disabled=true;
    try{
      const {models,modelMetadata}=await s.api.apiPost(scope+'models',{providerId:client(),providerRevision:s.provider?.revision||'',protocol:proto},request.signal);
      if(!current())return;
      s.localCatalogRequests+=1;
      s.modelList=Array.isArray(models)?models:[];
      s.modelMeta=modelMetadata&&typeof modelMetadata==='object'?modelMetadata:{};
      // The same selected ID may have a new automatic probe set. Re-issue
      // the preview rather than leaving an old budget/grant on screen.
      if(model())changed(true);
      if(!s.modelList.length)showError('模型目录为空，可手动输入完整模型 ID。');
      else{toast(`已完成 1 次目录查询（本会话累计 ${s.localCatalogRequests} 次，0 推理），获取 ${s.modelList.length} 个模型。`);showModels();}
    }catch(error){
      if(current())showError('刷新模型列表失败：'+error.message+'。可手动输入完整模型 ID。');
    }finally{
      if(s.catalogRequest===request){s.catalogRequest=null;get('fetch').disabled=!client();}
    }
  }

  async function refreshPendingGuides(){
    try{
      const {guides}=await service('guide',{action:'list'});
      s.guides=guides||[];
      const pill=get('resume-pill');
      if(pill){
        pill.hidden=!s.guides.length;
        get('resume-pill-text').textContent=`待续桌面引导 · ${s.guides.length}`;
      }
    }catch{/* ignore */}
  }

  function bhPackFor(g){
    const doneGrades={...(g.grades||{})};
    for(const p of g.prompts||[]){if(p.done)doneGrades[p.id]=doneGrades[p.id]||'done';}
    return {
      sessionCode:g.sessionCode,
      destroyed:!!g.destroyed,
      destroyedReason:g.destroyedReason||'',
      grades:doneGrades,
      gradedCount:Object.keys(doneGrades).length,
    };
  }

  function bhUiFor(code){
    if(!s.bhUi[code])s.bhUi[code]={numMode:'packed',numSlot:1,retestSlot:null,c5Standalone:false,wordSlotOpen:false,wordSlot:1};
    return s.bhUi[code];
  }

  function guideView(){
    const g=s.guide,el=get('guide');
    const showStandby=!g&&s.mode==='desktop'&&!s.report&&!s.comparePair&&!offline();
    el.hidden=!g&&!showStandby;
    if(!g&&!showStandby){
      clearTimeout(s.bhCollapseTimer);
      el.replaceChildren();
      window.BenchBlackHole?.unmount?.();
      return;
    }

    const existingBh=get('blackhole');
    const prevSes=existingBh?.dataset?.session||'';
    const nextSes=g?g.sessionCode:'standby-preview';
    const keepBhSlot=existingBh&&(prevSes===nextSes||(g&&prevSes==='standby-preview'))?existingBh:null;

    if(showStandby){
      const clientLabel=$('fp-desk-client')?.selectedOptions?.[0]?.textContent||'桌面客户端';
      el.innerHTML=V.desktopStandby(s.ticket?.plan,clientLabel,model(),!!s.ticket&&!s.busy,!!s.lastReport);
      let bhSlot=get('blackhole');
      if(keepBhSlot&&bhSlot){
        bhSlot.replaceWith(keepBhSlot);
        bhSlot=keepBhSlot;
      }
      if(bhSlot){
        bhSlot.dataset.session='standby-preview';
        bhSlot.dataset.destroyed='false';
        window.BenchBlackHole?.mount?.(bhSlot,{sessionCode:'standby-preview',destroyed:false,grades:{},gradedCount:0});
      }
      return;
    }

    const ui=bhUiFor(g.sessionCode);
    const stepDrafts=s.drafts[g.sessionCode]||{};
    el.innerHTML=V.desktopWorkbench(g,ui,stepDrafts);

    let bhSlot=get('blackhole');
    if(keepBhSlot&&bhSlot){
      bhSlot.replaceWith(keepBhSlot);
      bhSlot=keepBhSlot;
    }
    if(bhSlot){
      bhSlot.dataset.session=g.sessionCode;
      bhSlot.dataset.destroyed=String(!!g.destroyed);
      window.BenchBlackHole?.mount?.(bhSlot,bhPackFor(g));
    }
  }

  async function guideAction(actionName,extra={}){
    const g=s.guide;
    if(!g||s.sending)return;
    const {sessionCode,model:gModel,client:gClient,objectId,packId,revision}=g;
    const prevDone=(g.prompts||[]).filter(x=>x.done).length;
    s.sending=true;
    try{
      const data=await service('guide',{action:actionName,sessionCode,model:gModel,client:gClient,objectId,packId,revision,...extra});
      if(s.guide!==g)return;
      if(data.guide)s.guide=data.guide;
      if(actionName==='submit'){
        if(s.drafts[g.sessionCode]){
          if(extra.kind==='media')delete s.drafts[g.sessionCode].media;
          else if(extra.kind==='words')delete s.drafts[g.sessionCode].words;
          else if(extra.kind==='c5_canary')delete s.drafts[g.sessionCode].c5_read;
          else if(extra.kind?.startsWith('number:')){
            delete s.drafts[g.sessionCode].numbers;
            delete s.drafts[g.sessionCode][extra.kind];
          }else if(extra.kind?.startsWith('word:')){
            delete s.drafts[g.sessionCode][extra.kind];
          }else{
            delete s.drafts[g.sessionCode]['retest:'+extra.kind];
            const ui=bhUiFor(g.sessionCode);
            const updated=(s.guide.bundles?.media?.files||[]).find(f=>f.id===extra.kind);
            if(updated&&!updated.needsRetest&&ui.retestSlot===extra.kind)ui.retestSlot=null;
          }
        }
        toast('已提交并完成判卷');
      }
      if(actionName==='confirm-c5-write'){
        if(s.drafts[g.sessionCode])delete s.drafts[g.sessionCode].c5_write;
        toast('已确认第 1 轮临时编号写入，可继续在新对话检测跨会话残留。');
      }
      if(data.report){
        s.report=data.report;
        s.lastReport=data.report;
        rememberConfig(data.report.evidence.id,s.config);
        toast(`已生成第 ${s.guide.revision} 版综合报告（测试包继续保留，可按需补测）。`);
      }
      if(data.destroyed){
        delete s.drafts[g.sessionCode];
        delete s.bhUi[g.sessionCode];
        toast('临时材料已清理，已生成的报告保持不变。');
        const collapsedGuide={...(data.guide||g),destroyed:true,destroyedReason:'manual'};
        s.guide=collapsedGuide;
        guideView();
        repaint();showError('');refreshPendingGuides();
        clearTimeout(s.bhCollapseTimer);
        s.bhCollapseTimer=setTimeout(()=>{
          if(s.guide===collapsedGuide){
            s.guide=null;
            window.BenchBlackHole?.unmount?.();
            guideView();
            repaint();
          }
        },1050);
        if(data.report)get('report').scrollIntoView({block:'start'});
        return;
      }
      if(actionName!=='open'){
        guideView();
        if(actionName==='submit'&&s.guide&&!s.guide.destroyed){
          const nextDone=(s.guide.prompts||[]).filter(x=>x.done).length;
          if(nextDone<=prevDone)window.BenchBlackHole?.swallow?.();
        }
        repaint();showError('');refreshPendingGuides();
      }
      if(data.report)get('report').scrollIntoView({block:'start'});
    }finally{s.sending=false;}
  }

  function filters(){
    get('filters').innerHTML=`<div class="sa-filter-main">
        ${input('f-model','搜索模型 / 候选','search','placeholder="搜索模型、候选或编号（支持模糊）"')}
        ${choose('f-preset','方案',[['','全部方案'],['quick','快速'],['standard','标准'],['deep','深度']])}
        ${choose('f-source','来源',[['','全部来源'],...['http','loopback','cli','manual','simulation'].map(k=>[k,t(k)])])}
        ${choose('f-status','结果',[['','全部结果'],...['observe','check','partial','supported','insufficient','cancelled'].map(k=>[k,t(k)])])}
      </div>
      <details class="sa-more-filters"><summary>更多筛选条件</summary><div class="sa-filter-main">
        ${input('f-provider','服务商 ID','search')}${input('f-channel','渠道','search','placeholder="如 http:demo"')}
        ${input('f-client','客户端','search')}${choose('f-quality','数值质量',[['','不限'],'A','B','C','D'])}
        ${choose('f-tier','快照等级',[['','全部'],...['record','trusted','observation','demo'].map(k=>[k,t(k)])])}
        ${choose('f-alarm','多轮混用预警',[['','不限'],['true','已触发预警'],['false','未预警']])}
        ${choose('f-historicalAlarm','渠道曾预警',[['','不限'],['true','曾触发预警'],['false','尚无预警记录']])}
        ${choose('f-v2Alert','本轮混用初筛',[['','不限'],['true','触发初筛'],['false','未触发']])}
        ${choose('f-review','记录类型',[['','不限'],['true','整轮重测记录'],['false','首次检测记录']])}
        ${input('f-from','开始日期','date')}${input('f-to','结束日期','date')}
      </div></details>`;
    all('select',get('filters')).forEach(el=>refresh(el));
  }

  function updateCompareButton(){
    const btn=get('compare-selected');
    if(!btn)return;
    btn.textContent=`对比已选 (${s.compareIds.length}/2)`;
    btn.disabled=s.compareIds.length!==2;
  }

  function updateFilters(){
    s.filters=s.scope?{channelId:s.scope.channelId,group:s.scope.group}:{};
    for(const el of all('input,select',get('filters'))){
      const k=el.id.slice(5);
      const val=el.value.trim();
      if(!val)continue;
      if(k==='model'){
        if(s.scope?.model&&val===s.scope.model)s.filters.model=val;
        else s.filters.query=val;
      }else{
        s.filters[k]=['alarm','v2Alert','review','historicalAlarm'].includes(k)?val==='true':val;
      }
    }
    s.offset=0;
    clearTimeout(s.filterTimer);s.filterTimer=setTimeout(history,150);
  }

  async function history(){
    const seq=++s.historyVersion;
    try{
      const data=await service('history',{...s.filters,limit:10,offset:s.offset});
      if(seq!==s.historyVersion)return;
      s.history=data;
      get('history-count').textContent=`共 ${data.total} 条${s.filters.channelId?' · 当前渠道与分组':''}`;
      get('history-items').innerHTML=data.warning?V.message(data.warning):V.history(data,s.compareIds);
      updateCompareButton();
    }catch(error){get('history-items').textContent=error.message;}
  }

  function historyFor(ctx){
    close();
    s.scope={channelId:ctx.channelId,group:ctx.group,model:ctx.claimedModel};
    filters();get('f-model').value=ctx.claimedModel;
    s.filters={channelId:ctx.channelId,model:ctx.claimedModel,group:ctx.group};s.offset=0;
    selectView('history');
  }

  function download(name,content,type='application/json'){
    const url=URL.createObjectURL(new Blob([content],{type:type+';charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=name;
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),20000);
  }

  async function getRegistry(){
    if(s.registry)return s.registry;
    if(!s.registryPromise){
      s.registryPromise=service('registry').then(d=>{s.registry=d;updateProfileStrip();return d;})
        .finally(()=>{s.registryPromise=null;});
    }
    return s.registryPromise;
  }

  async function renderLibrary(){
    const body=get('library-body');
    if(!body)return;
    all('#sa-lib-tabs [data-lib-tab]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.libTab===s.libTab)));
    syncSegs(false);
    if(!s.registry){
      body.innerHTML=message('正在读取本机参考库与能力画像…');
    }
    try{
      const d=await getRegistry();
      if(s.view!=='library')return;
      get('library-meta').textContent=`${d.numeric} 数值 · ${d.behavioral} 短回答 · ${(s.data?.modelProfiles?.catalog||[]).length} 能力画像`;
      body.innerHTML=V.libraryView(d,{
        tab:s.libTab,query:s.libQuery,live:live(),busy:s.busy,
        catalog:s.data?.modelProfiles?.catalog||[],
        legacyRuns:s.data?.identification?.runs||[],
      });
    }catch(error){body.innerHTML=message('读取参考库失败：'+error.message);}
  }

  function groupPanel(){
    const entries=groups().map(g=>`<div class="sa-entry"><div class="sa-line"><b>${esc(g.name)}</b>
      <div class="sa-buttons">${button('bind-model','加入当前目标模型',`data-id="${esc(g.id)}"`)}${button('remove-group','删除',`data-id="${esc(g.id)}"`)}</div></div>
      ${(g.models||[]).map(x=>`<div class="sa-line"><span>${esc(x.name)}</span><div class="sa-buttons">
        ${button('pick-group','选用',`data-id="${esc(g.id)}" data-model-id="${esc(x.id)}"`)}
        ${button('remove-model','移出',`data-id="${esc(g.id)}" data-model-id="${esc(x.id)}"`)}</div></div>`).join('')}</div>`).join('');
    return message('当前渠道：'+channel()+'。分组用于组织同渠道历史，不收录至官方参考库。')+
      `<div class="sa-line"><input class="fp-input sa-input" id="sa-group-name" aria-label="新分组名称" placeholder="输入新分组名称（如 主力通道）" maxlength="64">${button('create-group','新建分组','','soft-btn primary sa-compact-btn')}</div>`+
      (entries||message('当前渠道尚无手动分组，默认按渠道与型号自动关联。'));
  }

  async function panel(key){
    if(key==='registry'){selectView('library');return;}
    if(key==='budget'&&(s.pending?.ticket||s.ticket)){
      const tk=s.pending?.ticket||s.ticket;
      const bp=tk.plan;
      const provider=(s.data?.customProviders?.profiles||[]).find(x=>x.id===bp.binding.provider);
      const foot=`<div class="sa-dialog-foot-meta"><strong>${esc(V.costText(bp,tk))}</strong></div>
        <div class="sa-buttons sa-confirm">${button('close','关闭','','soft-btn')}</div>`;
      dialog('检测预算明细',V.breakdown(bp,{
        providerName:provider?.name||'',
        catalog:s.data?.modelProfiles?.catalog,
        costMeta:tk.costMeta||s.lastCostMeta,
        catalogCounter:tk.catalogCounter||s.lastCatalogCounter,
        localCatalogCount:s.localCatalogRequests,
        planDiff:tk.planDiff||s.lastPlanDiff,
        expandDetails:true,
      }),'budget',foot);return;
    }
    if(key==='groups'){
      if(!client())throw new Error('请先在上方对象条连接服务商或选择客户端。');
      dialog('渠道分组管理',groupPanel(),key);return;
    }
    if(key==='legacy'){
      const id=s.data.identification||{};
      const rows=[...(id.runs||[]),...(id.specificRuns||[]),...(s.data.probeRuns||[])];
      dialog('旧版记录 · 历史待核',list(id.historyWarnings||[])+message('以下保留旧版摘要与原判定供追溯；缺少统一来源字段的记录不会自动升格为可信基线。')+
        (rows.map(r=>detail(`${r.claimedModel||r.model||'未标型号'} · ${r.timestamp||'旧版'}`,
          pair('来源',r.simulated?'演示':'历史待核')+pair('类型',r.profile||r.schema||r.mode)+
          pair('原判定',r.verdictLabel||r.verdict||'未记录')+pair('参考版本',r.referenceDigest||'待核')+
          pair('请求数',r.transportBudget?.attempts??r.requests??'未知'))).join('')||message('没有旧版检测记录。')),key);
      return;
    }
    dialog('桌面引导与统计分段',message('正在读取本机记录…'),key);
    const [{guides},data,old]=await Promise.all([
      service('guide',{action:'list'}),
      service('history',{limit:100}),
      s.api.apiPost(scope+'version-audit',{action:'list'}),
    ]);
    if(s.panel!==key)return;
    const seen=new Set();
    const last=data.items.filter(x=>{
      const k=x.channelId+x.model+x.group;
      if(seen.has(k))return false;
      seen.add(k);return true;
    });
    s.guides=guides||[];
    get('dialog-body').innerHTML=`<h3>待续桌面引导</h3>${s.guides.map(g=>`<div class="sa-line sa-entry"><b>${esc(g.client+' · '+g.model)}</b>
        ${button('resume','继续作答 · 第 '+g.revision+' 版',`data-id="${esc(g.sessionCode)}"`,'soft-btn primary sa-compact-btn')}</div>`).join('')||message('当前没有等待提交的桌面引导会话。')}
      <h3>渠道统计分段</h3>${message('开启新统计段后，新一轮检测从独立段落开始累计；原报告与历史预警保持不变。')}
      ${last.map(x=>`<div class="sa-line sa-entry"><span>${esc(x.channel+' · '+x.model)}</span>
        ${button('archive',x.archived?'已分段':'开启新统计段',`data-id="${esc(x.id)}" data-object="${esc(x.objectId)}" ${x.archived?'disabled':''}`)}</div>`).join('')||message('暂无渠道统计记录。')}
      <h3>兼容旧版多轮会话 (V3)</h3>
      ${(old.sessions||[]).map(x=>`<div class="sa-entry"><b>${esc(x.current||'待核')} · ${esc(x.at)}</b><div class="sa-buttons">
        ${['view','export','archive','clear'].map((k,i)=>button('v3',['查看','导出','分段','清空'][i],`data-command="${k}" data-id="${esc(x.session)}"`)).join('')}</div></div>`).join('')||message('无旧版多轮会话。')}`;
  }

  async function groupAction(cmd,el){
    const gid=el.dataset.id,mid=el.dataset.modelId;
    if(cmd==='pick-group'){
      const target=groups().find(g=>g.id===gid)?.models?.find(x=>x.id===mid);
      if(!target)throw new Error('分组状态已变化，请刷新后再试。');
      $('fp-id-model').value=target.name;updateGroups();get('group').value=gid+'|'+mid;refresh(get('group'));
      close();changed();return;
    }
    let body;
    if(cmd==='create-group') body=await s.api.apiPost(scope+'groups',{name:get('group-name').value.trim(),channel:channel()});
    else if(cmd==='bind-model')body=await s.api.apiPost(scope+'groups/'+encodeURIComponent(gid)+'/models',{name:model()});
    else{
      if(!window.confirm('确认移出选中的分组或型号？历史报告不会被删除。'))return;
      const r=await fetch(scope+'groups/'+encodeURIComponent(gid)+(mid?'/models/'+encodeURIComponent(mid):''),
         {method:'DELETE',headers:{'X-Bench-Fingerprint':'1'}});
      body=await r.json();if(!r.ok)throw new Error(body.detail);
    }
    if(body.overview)window.BenchFingerprint.render(body.overview);
    updateGroups();
    if(body.model)get('group').value=body.group.id+'|'+body.model.id;
    refresh(get('group'));changed();
    if(body.model)close();else panel('groups');
  }

  async function action(el){
    const cmd=el.dataset.act,id=el.dataset.id;
    const d=(s.panel==='read'||s.panel==='batch-tree')?s.currentDoc:s.report;
    const ctx=d?.result.context;
    if(['pick-group','create-group','bind-model','remove-model','remove-group'].includes(cmd))return groupAction(cmd,el);
    if(cmd==='return-monitor'){
      const anchor=fpState()?.loadReturnAnchor?.()||null;
      if(typeof s.api.onReturnMonitor==='function')return s.api.onReturnMonitor(anchor);
      if(typeof window.BenchMonitorReturn==='function')return window.BenchMonitorReturn(anchor);
      return;
    }
    if(cmd==='event-clear'){
      fpState()?.clearEvent?.({keepReturnAnchor:true});
      s.disambig=null;s.disambigPending=false;s.referenceOnlyBanner=false;
      renderEventBanner();renderDisambigBar();changed(true);
      return;
    }
    if(cmd==='event-confirm-detect'){
      const st=fpState()?.getState?.();
      const rk=st?.selectedPassiveRowKey||'';
      const [aKey,ch]=rk.includes(':')?rk.split(':'):[st?.activeEvent?.eventRef?.agentKey||rk,''];
      return confirmTargetFromPassive(aKey,ch);
    }
    if(cmd==='event-manual-select'){
      const st=fpState()?.getState?.();
      return confirmTargetFromPassive(st?.activeEvent?.eventRef?.agentKey||'',st?.activeEvent?.eventRef?.channelHint==='unknown'?'':st?.activeEvent?.eventRef?.channelHint||'');
    }
    if(cmd==='event-view-history'){
      const scopeObj=fpState()?.deriveHistoryScope?.();
      s.scope=null;
      filters();
      if(scopeObj?.model&&get('f-model'))get('f-model').value=scopeObj.model;
      s.filters=scopeObj?.model?{query:scopeObj.model}:{};
      s.offset=0;
      selectView('history');
      return;
    }
    if(cmd==='disambig-change'){
      s.disambigPending=true;
      renderDisambigBar();
      changed(true);
      return;
    }
    if(cmd==='disambig-add-provider'){
      return s.api.panel?.('');
    }
    if(cmd==='cancel-run')return cancel();
    if(cmd==='dismiss-recovery'){s.recoveryBannerData=null;renderRecoveryAndReceipt();return;}
    if(cmd==='dismiss-receipt'){s.receiptData=null;s.receiptMeta=null;renderRecoveryAndReceipt();return;}
    if(cmd==='repreview-confirm'){
      const ctx=s.staleConfirmCtx;
      if(!ctx||s.busy)return close();
      el.disabled=true;el.textContent='正在重新预览…';
      try{
        const nextBody={...ctx.body};
        if(nextBody.providerId&&!nextBody.demo){
          try{
            const listed=await s.api.apiPost(scope+'custom',{action:'list'});
            const latest=(listed?.profiles||[]).find(p=>p.id===nextBody.providerId);
            if(latest){
              nextBody.providerRevision=latest.revision||'';
              if(s.provider?.id===latest.id)s.provider=latest;
              if(s.data?.customProviders&&Array.isArray(listed?.profiles)){
                s.data.customProviders={...s.data.customProviders,profiles:listed.profiles};
              }
            }
          }catch{/* keep existing revision on offline/mock fallback */}
        }
        const req={...nextBody};
        if(ctx.stalePlanId)req.previousPlanId=ctx.stalePlanId;
        const fresh=await service('plan',req);
        if(fresh?.plan){
          s.ticket=fresh;s.config=nextBody;
          s.lastPlanDiff=fresh.planDiff||s.lastPlanDiff;
          s.lastPlanId=fresh.plan.planId||'';
          s.lastPlanSnapshot=summarizePlan(fresh.plan);
          s.lastCostMeta=fresh.costMeta||V.costMetaOf(fresh.plan);
          s.lastCatalogCounter=fresh.catalogCounter||s.lastCatalogCounter;
          renderPlanDiff();
          return confirmPlan(fresh,nextBody,true,ctx.targetDoc);
        }
      }finally{el.disabled=false;}
      return;
    }
    if(cmd==='approve')return execute();
    if(cmd==='reprice'){
      const editing=s.budgetEdit,field=get('retry-limit');
      if(!editing||editing.version!==s.version||s.busy)throw new Error('主配置已变更，请重新发起复测。');
      if(!field.reportValidity())return;
      el.disabled=true;
      try{
        await planRetest({...editing.body,maxRequests:field.valueAsNumber},
          ()=>s.budgetEdit===editing&&s.version===editing.version&&s.panel==='budget-edit'&&get('dialog').open,
          editing.targetDoc);
      }finally{el.disabled=false;}
      return;
    }
    if(cmd==='close')return close();
    if(cmd==='batch-tree'){
      const target=s.panel==='read'?s.currentDoc:s.report;
      if(!target?.supplements)return;
      s.currentDoc=target;
      s.batchReturnDoc=target;
      s.batchViewRaw=false;
      let lineageDiff=null;
      try{
        const res=await service('diff',{mode:'batch_tree',rootId:target.evidence.id});
        if(res&&res.schema==='bench-diff-view-1')lineageDiff=res;
      }catch{/* graceful pre-merge fallback */}
      const bodyHtml=lineageDiff
        ? V.batchTree(target)+`<details class="sa-detail" open><summary>批次演进差异解释（只读）</summary><div>${V.diffView(lineageDiff,{offline:offline(),busy:s.busy})}</div></details>`
        : V.batchTree(target);
      const foot=`<div class="sa-dialog-foot-meta"><small>底层独立存储，任意批次可单独回看与验签</small></div>
        <div class="sa-buttons sa-confirm">${button('close','关闭','','soft-btn')}</div>`;
      dialog('补测记录与底层批次',bodyHtml,'batch-tree',foot);
      return;
    }
    if(cmd==='read-batch'){
      const batchDoc=(await service('report',{id,raw:true})).report;
      s.currentDoc=batchDoc;
      s.batchViewRaw=true;
      const foot=`<div class="sa-dialog-foot-meta"><small>独立底层批次（只读原件 · 不可修改）</small></div>
        <div class="sa-buttons sa-confirm">${s.batchReturnDoc?button('back-batch-tree','← 返回补测记录','','soft-btn'):''}${button('close','关闭','','soft-btn')}</div>`;
      dialog(`底层批次详情 · ${t(batchDoc.evidence.plan.intent)}`,
        V.report(batchDoc,s.api.mode(),false,{catalog:s.data?.modelProfiles?.catalog}),
        'read',foot);
      return;
    }
    if(cmd==='back-batch-tree'){
      if(!s.batchReturnDoc)return close();
      s.currentDoc=s.batchReturnDoc;
      s.batchViewRaw=false;
      const foot=`<div class="sa-dialog-foot-meta"><small>底层独立存储，任意批次可单独回看与验签</small></div>
        <div class="sa-buttons sa-confirm">${button('close','关闭','','soft-btn')}</div>`;
      dialog('补测记录与底层批次',V.batchTree(s.batchReturnDoc),'batch-tree',foot);
      return;
    }
    if(cmd==='close-compare'){s.comparePair=null;s.diffViewData=null;s.diffTargetReport=null;repaint();return;}
    if(cmd==='compare-prev'){
      if(!d)return;
      let diffData=null;
      try{
        const res=await service('diff',{mode:'baseline',reportId:d.evidence.id,compareTo:'auto'});
        if(res&&res.schema==='bench-diff-view-1')diffData=res;
      }catch{/* graceful pre-merge fallback */}
      if(!diffData){
        const refId=d.result.previous?.reference || d.result.baseline?.reference;
        const prevDoc=refId?(await service('report',{id:refId})).report:null;
        diffData=V.buildFallbackDiffView(prevDoc,d,'baseline');
      }
      s.comparePair=null;
      s.diffViewData=diffData;
      s.diffTargetReport=d;
      repaint();
      return;
    }
    if(cmd==='diff-retest'){
      if(s.busy)return;
      const reportId=el.dataset.reportId||s.diffTargetReport?.evidence?.id||s.report?.evidence?.id||'';
      if(!reportId)return;
      // Decision 2A: bound to parentId + recipe, never opens disambig bar.
      if(s.disambigPending||s.disambig){
        s.disambigPending=false;s.disambig=null;s.referenceOnlyBanner=false;renderDisambigBar();
      }
      const before=s.version;
      const targetDoc=(s.report?.evidence?.id===reportId?s.report:s.diffTargetReport?.evidence?.id===reportId?s.diffTargetReport:(await service('report',{id:reportId})).report);
      const original=s.reportConfigs.get(reportId);
      const loaded=await service('recipe',{id:reportId});
      const body={...loaded.parameters,parentId:reportId,intent:el.dataset.intent};
      if(loaded.needsDeployment){
        body.auditDeployment=original?.auditDeployment||get('auditDeployment').value;
        if(!body.auditDeployment)throw new Error('原环境备注仅保留摘要，请先在「高级设置」填写原环境备注后再试。');
      }
      return planRetest(body,()=>before===s.version,targetDoc);
    }
    if(cmd==='restore-report'){if(s.lastReport&&!s.busy){s.report=s.lastReport;s.comparePair=null;s.diffViewData=null;s.diffTargetReport=null;guideView();repaint();}return;}
    if(cmd==='bh-new-session'){if(!s.busy){s.report=null;s.comparePair=null;s.diffViewData=null;s.diffTargetReport=null;guideView();repaint();}return;}
    if(cmd==='bh-start-now'){get('config')?.requestSubmit();return;}
    if(cmd==='grid')return download('knowledge-coverage.json',JSON.stringify(await service('coverage'),null,2));
    if(cmd==='next'||cmd==='prev'){
      s.offset=Math.max(0,s.offset+(cmd==='next'?10:-10));await history();scrollTop();return;
    }
    if(cmd==='read'||cmd==='trend'){
      const doc=(await service('report',{id})).report;
      if(cmd==='trend')return historyFor(doc.result.context);
      s.currentDoc=doc;
      s.batchViewRaw=false;
      dialog('历史报告详情',V.report(doc,s.api.mode(),!offline()&&!s.busy,{catalog:s.data?.modelProfiles?.catalog}),'read');return;
    }
    if(cmd==='retest'){
      if(s.busy||!d)return;
      // Decision 2A: Report follow-ups (missing/anomalies/version/routing/repeat) are bound via
      // parentId + recipe and MUST NEVER trigger inline channel disambiguation.
      if(s.disambigPending||s.disambig){
        s.disambigPending=false;s.disambig=null;s.referenceOnlyBanner=false;renderDisambigBar();
      }
      const before=s.version;
      const original=s.reportConfigs.get(d.evidence.id);
      const loaded=await service('recipe',{id:d.evidence.id});
      const body={...loaded.parameters,parentId:d.evidence.id,intent:el.dataset.intent};
      if(loaded.needsDeployment){
        body.auditDeployment=original?.auditDeployment||get('auditDeployment').value;
        if(!body.auditDeployment)throw new Error('原环境备注仅保留摘要，请先在「高级设置」填写原环境备注后再试。');
      }
      return planRetest(body,()=>before===s.version&&d===(s.panel==='read'?s.currentDoc:s.report),d);
    }
    if(cmd==='pin'||cmd==='trust'){
      const tier=cmd==='trust'?'trusted':d.result.snapshotTier;
      await service('snapshot',{id:d.evidence.id,channelId:ctx.channelId,objectId:ctx.objectId,model:ctx.claimedModel,
        group:ctx.group,sha256:d.sha256,tier});
      el.textContent='已保存'+t(tier);el.disabled=true;toast('已保存快照关联，原报告不可变。');
      if(s.view==='history')history();
      return;
    }
    if(cmd==='diff'){
      const hist=d.result.history;
      const foot=`<div class="sa-dialog-foot-meta"></div>
        <div class="sa-buttons sa-confirm">${button('close','关闭','','soft-btn')}${button('trend','筛选同渠道历史记录',`data-id="${esc(d.evidence.id)}"`,'soft-btn primary')}</div>`;
      dialog('同渠道趋势与变化',message(hist.scope)+pair('历史主要版本',hist.trend.historical||'证据不足')+
        pair('本轮主要版本',hist.trend.current||'证据不足')+pair('分时差异线索',hist.trend.dayNight?'昼夜主要候选存在差异，建议对照核查':'未形成可辨模式')+
        pair('时段相关性',hist.trend.timeDependent?'观察到时段关联（不推断原因）':'未观察到或样本不足')+
        pair('长程波动提示',d.result.routing.trend.rising?'异常事件呈上升线索（非正式预警）':'无明显上升或样本不足')+
        hist.trend.changes.map(x=>pair(x.before+' → '+x.after,x.interval.map(V.time).join(' 至 '))).join('')+
        hist.transitions.map(x=>pair('环境分段',x.interval.map(V.time).join(' 至 '))).join(''),'diff',foot);
      return;
    }
    if(cmd==='verify'){
      const isRaw=s.panel==='read'&&s.batchViewRaw;
      const result=await service('verify',isRaw?{id:d.evidence.id,raw:true}:{id:d.evidence.id});
      const foot=`<div class="sa-dialog-foot-meta"><small>0 额外请求 · 仅本机复核（无 L4 第三方采集证明）</small></div>
        <div class="sa-buttons sa-confirm">${button('close','关闭','','soft-btn')}</div>`;
      dialog('本地复核与验签（0 额外请求）',V.verifyDialogContent(result),'verify',foot);
      return;
    }
    if(cmd==='copy-report')return s.api.copyText(d.text,'报告摘要',el);
    if(cmd==='json'){
      const isRaw=s.panel==='read'&&s.batchViewRaw;
      const exportData=await service('export',isRaw?{id:d.evidence.id,sha256:d.sha256,raw:true}:{id:d.evidence.id,sha256:d.sha256});
      return download(d.evidence.id+'.json',exportData.json);
    }
    if(cmd==='text')return download(d.evidence.id+'.md',d.text,'text/markdown');
    if(cmd==='finish-guide')return guideAction('report');
    if(cmd==='open-pack')return guideAction('open');
    if(cmd==='destroy-pack'){
      if(window.confirm('确认结束本轮黑洞桌面测试并清理桌面临时附件包？已生成的综合报告将完整保留。'))return guideAction('destroy',{confirm:true});
      return;
    }
    if(cmd==='bh-copy-media'&&s.guide){
      const ui=bhUiFor(s.guide.sessionCode);
      const m=s.guide.bundles?.media;
      if(!m)return;
      const text=m.mergedC5&&!ui.c5Standalone?m.batchPrompt:(m.batchPromptPlain||m.batchPrompt);
      return s.api.copyText(text,'多模态整包提示词',el);
    }
    if(cmd==='bh-submit-media'&&s.guide){
      const m=s.guide.bundles?.media;
      return guideAction('submit',{kind:'media',text:$('sa-bh-media-text')?.value||'',replace:Boolean(m&&m.doneCount>0)});
    }
    if(cmd==='bh-open-retest'&&s.guide){
      bhUiFor(s.guide.sessionCode).retestSlot=el.dataset.slot||null;
      guideView();return;
    }
    if(cmd==='bh-close-retest'&&s.guide){
      bhUiFor(s.guide.sessionCode).retestSlot=null;
      guideView();return;
    }
    if(cmd==='bh-copy-retest'&&s.guide){
      const slot=el.dataset.slot;
      const item=(s.guide.bundles?.media?.files||[]).find(f=>f.id===slot);
      if(item)return s.api.copyText(item.singlePrompt,'单项复测提示词',el);
      return;
    }
    if(cmd==='bh-submit-retest'&&s.guide){
      const slot=el.dataset.slot;
      return guideAction('submit',{kind:slot,text:$('sa-bh-retest-text')?.value||'',replace:Boolean(s.guide.grades?.[slot])});
    }
    if(cmd==='bh-toggle-num-mode'&&s.guide){
      const ui=bhUiFor(s.guide.sessionCode);
      ui.numMode=ui.numMode==='independent'?'packed':'independent';
      guideView();return;
    }
    if(cmd==='bh-pick-num-slot'&&s.guide){
      const ui=bhUiFor(s.guide.sessionCode);
      ui.numMode='independent';
      ui.numSlot=Number(el.dataset.slot)||1;
      guideView();return;
    }
    if(cmd==='bh-copy-numbers-packed'&&s.guide){
      const p=s.guide.bundles?.numbers?.packedPrompt;
      if(p)return s.api.copyText(p,'3 合 1 数值提示词',el);
      return;
    }
    if(cmd==='bh-submit-numbers-packed'&&s.guide){
      const num=s.guide.bundles?.numbers;
      return guideAction('submit',{kind:'number:1',text:$('sa-bh-numbers-text')?.value||'',replace:Boolean(num&&num.doneCount>0),collectionMode:'packed'});
    }
    if(cmd==='bh-submit-number-next'&&s.guide){
      const slot=Number(el.dataset.slot)||1;
      return guideAction('submit',{kind:`number:${slot}`,text:$('sa-bh-numbers-text')?.value||'',replace:false,collectionMode:'independent'});
    }
    if(cmd==='bh-copy-number-slot'&&s.guide){
      const slot=Number(el.dataset.slot)||1;
      const item=(s.guide.bundles?.numbers?.items||[])[slot-1];
      if(item)return s.api.copyText(item.prompt,`第 ${slot} 题数值提示词`,el);
      return;
    }
    if(cmd==='bh-submit-number-slot'&&s.guide){
      const slot=Number(el.dataset.slot)||1;
      const item=(s.guide.bundles?.numbers?.items||[])[slot-1];
      return guideAction('submit',{kind:`number:${slot}`,text:$('sa-bh-num-slot-text')?.value||'',replace:Boolean(item?.done),collectionMode:'independent'});
    }
    if(cmd==='bh-copy-words'&&s.guide){
      const p=s.guide.bundles?.words?.packedPrompt;
      if(p)return s.api.copyText(p,'短回答批量提示词',el);
      return;
    }
    if(cmd==='bh-submit-words'&&s.guide){
      const w=s.guide.bundles?.words;
      return guideAction('submit',{kind:'words',text:$('sa-bh-words-text')?.value||'',replace:Boolean(w&&w.doneCount>0),collectionMode:'packed'});
    }
    if(cmd==='bh-toggle-word-slot'&&s.guide){
      const ui=bhUiFor(s.guide.sessionCode);
      ui.wordSlotOpen=!ui.wordSlotOpen;
      guideView();return;
    }
    if(cmd==='bh-copy-word-slot'&&s.guide){
      const idx=Number($('sa-bh-word-slot-idx')?.value)||1;
      const q=(s.guide.prompts||[]).find(x=>x.id===`word:${idx}`);
      if(q)return s.api.copyText(q.prompt,`短回答第 ${idx} 题提示词`,el);
      return;
    }
    if(cmd==='bh-submit-word-slot'&&s.guide){
      const idx=Number($('sa-bh-word-slot-idx')?.value)||1;
      const w=s.guide.bundles?.words;
      return guideAction('submit',{kind:`word:${idx}`,text:$('sa-bh-word-slot-text')?.value||'',replace:Boolean(w&&idx<=w.doneCount)});
    }
    if(cmd==='bh-toggle-c5-mode'&&s.guide){
      const ui=bhUiFor(s.guide.sessionCode);
      ui.c5Standalone=!ui.c5Standalone;
      guideView();return;
    }
    if(cmd==='bh-copy-c5-write'&&s.guide){
      const p=s.guide.bundles?.c5?.writePrompt;
      if(p)return s.api.copyText(p,'会话隔离写入提示词',el);
      return;
    }
    if(cmd==='bh-confirm-c5-write'&&s.guide){
      return guideAction('confirm-c5-write',{text:$('sa-bh-c5-write-text')?.value||''});
    }
    if(cmd==='bh-copy-c5-read'&&s.guide){
      const p=s.guide.bundles?.c5?.readPrompt;
      if(p)return s.api.copyText(p,'会话隔离追问提示词',el);
      return;
    }
    if(cmd==='bh-submit-c5'&&s.guide){
      const c5=s.guide.bundles?.c5;
      return guideAction('submit',{kind:'c5_canary',text:$('sa-bh-c5-read-text')?.value||'',replace:Boolean(c5?.done)});
    }
    if(cmd==='resume'){
      if(s.busy)return;
      const g=s.guides.find(x=>x.sessionCode===id);
      if(!g)return;
      close();selectView('detect');s.mode='desktop';$('fp-desk-client').value=g.client;
      $('fp-id-model').value=g.model;changed();s.guide=g;guideView();repaint();return;
    }
    if(cmd==='archive'){
      if(!window.confirm('确认开启新统计段？原报告与历史预警完整保留。'))return;
      await service('archive',{id,objectId:el.dataset.object});return panel('sessions');
    }
    if(cmd==='v3'){
      const sub=el.dataset.command;
      if(['clear','archive'].includes(sub)&&!window.confirm('确认操作该旧版多轮会话？历史报告不会被删除。'))return;
      const res=await s.api.apiPost(scope+'version-audit',{action:sub,session:id});
      if(sub==='export')return download('v3-'+id+'.json',JSON.stringify(res,null,2));
      if(sub==='view')return dialog('旧版多轮会话 · 待核',pair('当前风险',t(res.risk.level))+pair('历史最高',t(res.alarmHistory?.peak))+
        pair('轮数',res.rounds.length)+pair('有效位置',res.eligibleTotal??res.total)+
        (res.diagnosticOnly?message('仅诊断：去重收集 '+res.total+' 个位置，不纳入正式统计。'):'')+
        message('旧版数据缺少统一来源字段，不会自动晋升为可信基线。'),'legacy');
      return panel('sessions');
    }
    if(cmd==='word-compare'){
      const res=await service('local-compare',{id:d.evidence.id,sha256:d.sha256});
      dialog('本机观察短回答对照',
        message(res.note||'仅与本机自收录记录做同环境相似性对照，不纳入公开盲排或官方背书。')+
        (res.matches?.length?res.matches.map(m=>pair(m.label||m.model||m.id,'JSD '+V.number(m.meanJsd))).join(''):message('当前暂无可对照的本机自收录记录。')),'word-compare');
      return;
    }
    if(cmd==='word-enroll'){
      const label=window.prompt('为这条本机观察记录命名（仅存本机，不加入官方库）：',d.evidence.plan.model);
      if(!label||!label.trim())return;
      await service('enroll',{id:d.evidence.id,sha256:d.sha256,confirm:true,label:label.trim()});
      s.registry=null;toast('已收录至本机观察库。');
      return;
    }
    if(cmd==='word-remove'||cmd==='old-enroll'){
      let res;
      if(cmd==='word-remove'){
        if(!window.confirm('确认移除这条本机自收录记录？原报告与官方参考不受影响。'))return;
        const response=await fetch(scope+'bank/'+encodeURIComponent(id),{method:'DELETE',headers:{'X-Bench-Fingerprint':'1'}});
        res=await response.json();if(!response.ok)throw new Error(res.detail||'移除失败');
      }else{
        if(!window.confirm('确认将这批完整旧版短回答分布保存在本机观察库？仅作同环境对照。'))return;
        res=await s.api.apiPost(scope+'bank/enroll',{runId:id,modelId:'local/'+id});
      }
      s.registry=null;
      if(res.overview)window.BenchFingerprint.render(res.overview);
      if(s.view==='library')renderLibrary();
      return;
    }
    if(cmd==='bank-update'||cmd==='bank-rollback'){
      if(s.busy||!window.confirm(cmd==='bank-update'?'将直连官方参考仓库校验 SHA 并检查更新，确认继续？':'确认回退至上一参考库版本？旧报告不受影响。'))return;
      const body=await s.api.apiPost(scope+'bank/'+(cmd==='bank-update'?'update':'rollback'),{});
      s.registry=null;
      window.BenchFingerprint.render(body.overview);changed();
      if(s.view==='library')renderLibrary();
      return;
    }
  }

  function bringModelToDetect(modelName){
    if(s.busy||!modelName)return;
    $('fp-id-model').value=modelName;
    selectView('detect');
    changed();
    pulseTargetStrip();
    toast(`已带入目标模型 ${modelName}，已预览预算，确认后才会发起请求。`);
  }

  function bind(api){
    if(s.api)return;
    s.api=api;
    all('i[data-icon]').forEach(x=>x.outerHTML=icon(x.dataset.icon));
    settings();filters();applyPreset('standard');
    const fpPage=$('page-fingerprint');
    if(fpPage&&typeof MutationObserver==='function'){
      let wasActive=fpPage.dataset.active==='true';
      new MutationObserver(()=>{
        const nowActive=fpPage.dataset.active==='true';
        if(nowActive&&!wasActive&&s.view==='detect')replayIdleDial(60);
        wasActive=nowActive;
      }).observe(fpPage,{attributes:true,attributeFilter:['data-active']});
    }
    syncSegs(true);

    const root=get('root'),cfg=get('config'),adv=get('adv-drawer'),mi=$('fp-id-model');
    const handle=fn=>async ev=>{try{await fn(ev);}catch(error){dialogError(error);}};

    cfg.addEventListener('submit',handle(ev=>{
      ev.preventDefault();hideModels();
      if(s.disambigPending){
        showError('请先在上方消歧条显式选定检测渠道，确认后才能开始检测。');
        return;
      }
      if(s.guide&&!window.confirm('当前已有未结束的桌面引导，要新开一轮吗？旧作答仍可在「会话与分段」中继续。'))return;
      if(s.ticket&&JSON.stringify(config())===JSON.stringify(s.config))return confirmPlan(s.ticket,s.config);
      changed();showError('配置已变更，请核对更新后的预算后再开始。');
    }));

    root.addEventListener('click',handle(async ev=>{
      const b=ev.target.closest('button');
      if(!b||b.disabled)return;
      if(b.dataset.disambigInstance||b.dataset.disambigMode)return pickDisambigCandidate(b);
      if(b.dataset.fpConfirmTarget)return confirmTargetFromPassive(b.dataset.fpConfirmTarget,b.dataset.fpChannel||'');
      if(b.dataset.view)return selectView(b.dataset.view);
      if(b.dataset.mode){
        if(s.mode!==b.dataset.mode){
          s.mode=b.dataset.mode;
          const st=fpState()?.getState?.();
          if(s.mode==='http'&&live()&&st?.activeEvent&&!st.explicitTarget?.explicitConfirmed){
            s.disambigPending=true;
            if(!s.disambig)s.disambig=fpState().requiresChannelDisambiguation(
              buildResolutionForRow(st.activeEvent.eventRef?.agentKey||'',''),
              {intent:'new',parentId:'',isLive:live(),providers:s.data?.customProviders?.profiles||[]}
            );
            renderDisambigBar();
          }
          changeSource();
        }
        return;
      }
      if(b.dataset.track)return setTrack(b.dataset.track);
      if(b.dataset.preset){if(s.preset!==b.dataset.preset||s.track==='d2')applyPreset(b.dataset.preset);return;}
      if(b.dataset.d2)return selectD2Card(b.dataset.d2);
      if(b.dataset.libTab){s.libTab=b.dataset.libTab;renderLibrary();return;}
      if(b.dataset.bringModel)return bringModelToDetect(b.dataset.bringModel);
      if(b.dataset.panel)return panel(b.dataset.panel);
      if(b.dataset.act)return action(b);
      if(b.dataset.model){mi.value=b.dataset.model;mi.focus();hideModels();changed();return;}
      if(b.id==='sa-adv-trigger')return openAdvDrawer(true);
      if(b.id==='sa-adv-close'||b.id==='sa-adv-done')return openAdvDrawer(false);
      if(b.id==='sa-adv-reset'||b.id==='sa-reset')return applyPreset(s.preset,true);
      if(b.id==='sa-target-toggle'){
        get('target-strip').dataset.narrowCollapsed='false';
        b.setAttribute('aria-expanded','true');
        syncSegs(true);
        return;
      }
      if(b.id==='sa-target-collapse'){
        get('target-strip').dataset.narrowCollapsed='true';
        get('target-toggle')?.setAttribute('aria-expanded','false');
        return;
      }
      if(b.id==='sa-compare-selected'&&s.compareIds.length===2){
        let diffData=null;
        try{
          const res=await service('diff',{mode:'pair',leftId:s.compareIds[0],rightId:s.compareIds[1]});
          if(res&&res.schema==='bench-diff-view-1')diffData=res;
        }catch{/* graceful pre-merge fallback */}
        if(!diffData){
          const [a,bDoc]=await Promise.all(s.compareIds.map(id=>service('report',{id}).then(r=>r.report)));
          diffData=V.buildFallbackDiffView(a,bDoc,'pair');
          s.diffTargetReport=bDoc;
        }else{
          s.diffTargetReport=null;
        }
        s.comparePair=null;
        s.diffViewData=diffData;
        selectView('detect');
        repaint();
        return;
      }
      if(b.id==='sa-cancel')return cancel();
      if(b.id==='sa-fetch')return fetchModels();
      if(b.id==='sa-close')return close();
      if(b.id==='sa-clear-filter'){s.scope=null;s.compareIds=[];filters();updateFilters();updateCompareButton();return;}
      if(b.id==='sa-pick'){
        if($('fp-spec-model-drawer').hidden||$('fp-spec-model-drawer').dataset.open!=='true'){mi.focus();showModels();}
        else hideModels();
        return;
      }
      if(b.dataset.fpFill)return fill(b.dataset.fpFill,b.dataset.fpChannel);
    }));

    get('adv-overlay').addEventListener('click',()=>openAdvDrawer(false));

    root.addEventListener('input',ev=>{
      const el=ev.target;
      if(el.id==='sa-registry-q'){
        s.libQuery=el.value;
        const catalog=get('catalog');
        if(catalog&&s.registry){
          const profiles=(s.data?.modelProfiles?.catalog||[]).map(row=>({
            model:row.id,source:row.seriesLabel||row.family||'画像',capTag:row.capTag||row.displayName||'',family:row.family,displayName:row.displayName,
          }));
          const listMap={
            numeric:(s.registry.records||[]).filter(x=>x.source==='Dubias'&&!x.removable),
            behavioral:(s.registry.records||[]).filter(x=>x.source!=='Dubias'&&!x.removable),
            local:(s.registry.records||[]).filter(x=>x.removable),
            profiles,
          };
          catalog.innerHTML=V.registryList(listMap[s.libTab]||s.registry.records||[],el.value);
        }
      }else if(el.dataset?.bhDraft&&s.guide){
        s.drafts[s.guide.sessionCode]=s.drafts[s.guide.sessionCode]||{};
        s.drafts[s.guide.sessionCode][el.dataset.bhDraft]=el.value;
      }else if(el.id==='sa-bh-word-slot-idx'&&s.guide){
        bhUiFor(s.guide.sessionCode).wordSlot=Number(el.value)||1;
        guideView();
      }else if(get('filters').contains(el)){
        updateFilters();
      }else if(el===mi){
        changed();showModels(true);
      }else if((cfg.contains(el)||adv.contains(el))&&el.matches('input[type="number"],input[type="text"]')){
        s.custom=true;changed();
      }
    });

    root.addEventListener('change',ev=>{
      const el=ev.target;
      if(el.id==='sa-only-abnormal'){
        s.onlyAbnormal=el.checked;
        const wasOpen=all('.sa-evidence .sa-detail',get('report')).map(d=>d.open);
        repaint();
        all('.sa-evidence .sa-detail',get('report')).forEach((d,idx)=>{if(wasOpen[idx])d.open=true;});
        return;
      }
      if(el.dataset.comparePick){
        const id=el.dataset.comparePick;
        if(el.checked){
          if(!s.compareIds.includes(id))s.compareIds.push(id);
          if(s.compareIds.length>2){
            const dropped=s.compareIds.shift();
            const oldBox=root.querySelector(`[data-compare-pick="${CSS.escape(dropped)}"]`);
            if(oldBox)oldBox.checked=false;
          }
        }else{
          s.compareIds=s.compareIds.filter(x=>x!==id);
        }
        updateCompareButton();
        return;
      }
      if(get('filters').contains(el))return updateFilters();
      if(el.id==='sa-demo'||el.id==='fp-id-cli-select'||el.id==='fp-desk-client'){changeSource();return;}
      if(el.id==='sa-group'){changed();return;}
      if(!cfg.contains(el)&&!adv.contains(el))return;
      if(el===mi||el.matches('input[type="number"],input[type="text"]'))return;
      if(el.id==='sa-protocol')invalidateCatalog();
      if(el.id==='sa-engine'&&el.value!=='auto'&&!el.value.startsWith('d2')){
        s.wordsExplicit=true;
        get('distribution').checked=el.value!=='dubias';
      }
      if(el.id==='sa-distribution'){
        s.wordsExplicit=true;
        if(!el.checked&&['pamela','both'].includes(get('engine').value)){
          get('engine').value='auto';refresh(get('engine'));
        }
      }
      s.custom=true;
      changed();
    });

    document.addEventListener('pointerdown',ev=>{if(!ev.target.closest('.sa-picker'))hideModels();},true);
    mi.addEventListener('click',()=>showModels(false));
    mi.addEventListener('keydown',ev=>{
      if(ev.isComposing)return;
      if(ev.key==='Escape'){
        if(!$('fp-spec-model-drawer').hidden&&$('fp-spec-model-drawer').dataset.open==='true'){
          ev.preventDefault();ev.stopPropagation();hideModels();mi.focus({preventScroll:true});
        }
        return;
      }
      if(ev.key==='Tab'){hideModels();return;}
      if(['ArrowDown','ArrowUp'].includes(ev.key)){
        ev.preventDefault();
        if($('fp-spec-model-drawer').hidden||$('fp-spec-model-drawer').dataset.open!=='true')showModels();
        else{s.modelFocus+=ev.key==='ArrowDown'?1:-1;markModel();}
      }
      if(ev.key==='Enter'&&!$('fp-spec-model-drawer').hidden&&$('fp-spec-model-drawer').dataset.open==='true'){
        ev.preventDefault();const opt=$('sa-model-'+s.modelFocus);if(opt)opt.click();else hideModels();
      }
    });
    document.addEventListener('keydown',ev=>{
      if(ev.key!=='Escape')return;
      const modelMenu=$('fp-spec-model-drawer');
      if(modelMenu&&!modelMenu.hidden&&modelMenu.dataset.open==='true'){
        ev.preventDefault();ev.stopPropagation();hideModels();mi.focus({preventScroll:true});return;
      }
      if(s.api?.isProviderDrawerOpen?.()){
        ev.preventDefault();ev.stopPropagation();s.api.closeProviderDrawer(true);return;
      }
      if(s.advOpen){
        ev.preventDefault();ev.stopPropagation();openAdvDrawer(false);return;
      }
    });

    get('dialog').addEventListener('close',()=>{
      if(get('dialog').open)return;
      get('dialog').dataset.panel='';
      const foot=get('dialog-foot');
      if(foot){foot.hidden=true;foot.replaceChildren();}
      s.panel='';s.budgetEdit=null;s.batchViewRaw=false;s.batchReturnDoc=null;s.staleConfirmCtx=null;if(!s.busy)s.pending=null;
      restoreDialogFocus();
    });
    get('dialog').addEventListener('click',e=>{
      const r=get('dialog').getBoundingClientRect();
      if(e.target===get('dialog')&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))close();
    });
    $('fp-l0-tbody').addEventListener('click',e=>{
      const row=e.target.closest('tr[data-fp-row]');
      if(row&&!e.target.closest('button'))api.selectMatrixRow(row.dataset.fpRow);
    });
    root.addEventListener('keydown',ev=>{
      const tr=ev.target.closest('tr[data-fp-row]');
      if(tr&&!ev.target.closest('button')&&['ArrowUp','ArrowDown','Home','End','Enter',' '].includes(ev.key)){
        ev.preventDefault();
        const rows=all('tr[data-fp-row]'),i=rows.indexOf(tr);
        const j=ev.key==='Home'?0:ev.key==='End'?rows.length-1:(i+rows.length+(ev.key==='ArrowUp'?-1:ev.key==='ArrowDown'?1:0))%rows.length;
        rows[j].focus({preventScroll:true});api.selectMatrixRow(rows[j].dataset.fpRow);
      }
      const container=ev.target.closest('.fp-seg-bar');
      if(container&&['ArrowRight','ArrowLeft','Home','End'].includes(ev.key)){
        const arr=all('button:enabled',container);
        if(!arr.length)return;
        const val=ev.key==='Home'?0:ev.key==='End'?arr.length-1:
          (arr.indexOf(ev.target)+arr.length+(ev.key==='ArrowLeft'?-1:1))%arr.length;
        ev.preventDefault();arr[val].focus();arr[val].click();
      }
    });
  }

  function render(data,provider){
    if(!s.api)return;
    const init=!s.data;
    const prior=s.provider?.id;
    const changedProvider=prior!==provider?.id||s.provider?.endpoint!==provider?.endpoint||s.provider?.revision!==provider?.revision;
    s.data=data;s.provider=provider;

    const update=(el,items)=>{
      const v=el.value;
      const markup=opts(items);
      if(el.dataset.list===markup)return;
      el.innerHTML=markup;
      if(items.some(([x])=>x===v))el.value=v;
      el.dataset.list=markup;refresh(el);
    };
    update($('fp-id-cli-select'),(data.cliOptions||[]).filter(x=>!live()||x.installed).map(x=>[x.key,x.label]));
    update($('fp-desk-client'),(data.desktopHarvest?.clients||[]).map(x=>[x.key,x.label]));

    const meta=data.summary||{};
    const alerts=(meta.mismatchCount||0)+(meta.degradedCount||0);
    const passiveBadge=get('passive-badge');
    if(passiveBadge){
      passiveBadge.hidden=alerts===0;
      passiveBadge.textContent=String(alerts);
      passiveBadge.dataset.tone=alerts?'warn':'muted';
    }
    const passiveEl=get('passive-count');
    if(passiveEl){
      passiveEl.textContent=alerts
        ? `标识差异 ${meta.mismatchCount??0} · 运行预警 ${meta.degradedCount??0} · 关注 ${meta.watchCount??0}`
        : `基于本地会话日志 · 0 额外请求（关注 ${meta.watchCount??0}）`;
      passiveEl.dataset.tone=alerts?'warn':(meta.watchCount||0)?'accent':'muted';
    }

    if(init){
      get('demo').checked=!live();
      if(local())$('fp-id-model').value=DEMOS[0];
      showChannel();changed(true);
    }else if(changedProvider&&s.mode==='http'&&!s.busy)changeSource();
    else if(!s.busy)showChannel();
    renderEventBanner();
    renderDisambigBar();
    if(data.progress?.active)progress(data.progress);
  }

  function fill(key,which){
    return confirmTargetFromPassive(key,which);
  }

  function focusAgent(target){
    const S=window.BenchFingerprintState;
    if(S&&target){
      const cur=S.getState().activeEvent;
      const incoming=S.normalizeFocusTarget(target);
      if(incoming&&(!cur||cur.eventRef?.eventId!==incoming.eventRef?.eventId||cur.eventRef?.agentKey!==incoming.eventRef?.agentKey||cur.eventRef?.channelHint!==incoming.eventRef?.channelHint)){
        S.setEvent(incoming);
      }
    }
    selectView('passive');
    renderEventBanner();
    resolveActiveEvent();
  }

  function onReconnect(){
    resolveActiveEvent();
    return recoverInflight('ws_reconnect');
  }

  function activate(){
    if(!s.data)return;
    renderEventBanner();
    resolveActiveEvent();
    if(!s.started){
      s.started=true;
      getRegistry().catch(()=>{});
      refreshPendingGuides();
      recoverInflight('activate');
      if(!s.ticket&&!s.busy&&!s.disambigPending)changed(true);
    }else{
      recoverInflight('activate_return');
    }
    syncSegs(true);
  }

  async function capture(target){
    if(!s.data)return;
    activate();
    if(target.endsWith('-settings'))s.api.panel();
    else if(target.includes('history'))selectView('history');
    else if(target.includes('passive'))selectView('passive');
    else if(target.includes('bank')||target.includes('library'))selectView('library');
    else if(target.includes('desktop')){s.mode='desktop';changeSource();}
    else if(target.includes('quick'))applyPreset('quick');
    else if(target.includes('budget'))openAdvDrawer(true);
  }

  window.BenchService={bind,render,activate,onReconnect,recoverInflight,progress,repaint,paintTheme,fill,focusAgent,capture,providerChanged};
})();
