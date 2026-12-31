"""One thread-safe admission gate for model, retry, adaptation and file operations."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext

import tls_http as TLS
from contextvars import ContextVar, copy_context
from datetime import datetime
from functools import wraps
import math
import re
import threading
import time

from fingerprint_evidence import canonical, sha, public_name

TRACK = ContextVar('bench_probe',default=('',0,''))

@contextmanager
def track(section,round_no=1,slot=''):
    token=TRACK.set((section,round_no,slot))
    try:
        yield
    finally:
        TRACK.reset(token)

ACTIVE = ContextVar('bench_meter', default=None)
HTTP_PROTOCOLS = ('openai','responses','anthropic','gemini')
TERMINAL = {'authentication','rate_limit','tls','server_error','cancelled','budget','deadline'}
HARD_REJECTIONS = {'balance','quota','model_missing','path_missing'}
UNSCORABLE = TERMINAL | HARD_REJECTIONS | {'empty','refusal','truncated','tool_pending','invalid_response','transport',
    'protocol','timeout','unsupported_by_client','not_attached','http','skipped','ungradable','cancelled'}


END_STATES = {
    'reasoning_limit': 'truncated', 'output_limit': 'truncated', 'context_window': 'truncated',
    'incomplete_unknown': 'truncated', 'reasoning_only': 'empty', 'empty_final': 'empty',
    'filtered': 'refusal', 'unseparated_reasoning': 'ungradable', 'client_deadline': 'timeout',
    'connection_interrupted': 'transport', 'unsupported_response': 'protocol',
}


class Stopped(RuntimeError):
    def __init__(self,reason):
        self.reason=reason
        super().__init__('用户已取消' if reason=='cancelled' else '采样已停止：'+reason)


class Pool(ThreadPoolExecutor):
    """Propagate only the caller's context; never share a mutable global active run."""
    def submit(self, fn, /, *args, **kwargs):
        return super().submit(copy_context().run, fn, *args, **kwargs)


@contextmanager
def using(meter):
    token=ACTIVE.set(meter)
    try:
        yield meter
    finally:
        ACTIVE.reset(token)


def integer(value, label, lo, hi):
    if type(value) is not int or not lo<=value<=hi:
        raise ValueError(f'{label} 需要 {lo}–{hi} 之间的整数')
    return value


def price(value, name):
    if value is None or value=='':
        return None
    if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=1e9:
        raise ValueError(name+' 必须是非负有限数')
    return float(value)


def options(payload, ceiling):
    """Plan bounds are ceilings, never expanded by client-supplied limits."""
    n=integer(payload.get('maxRequests',ceiling),'请求上限',0,10000)
    out=dict(limit=min(n,ceiling), maximum=ceiling,
             seconds=integer(payload.get('maxSeconds',max(240,ceiling*30)),'时间上限',1,86400),
             concurrency=integer(payload.get('concurrency',3),'并发',1,6))
    for k in ('maxInputTokens','maxOutputTokens'):
        out[k]=None if payload.get(k) is None else integer(payload[k],k,0,10**9)
    for k in ('inputPrice','outputPrice','maxCost'):
        out[k]=price(payload.get(k),k)
    if out['maxCost'] is not None and (out['inputPrice'] is None or out['outputPrice'] is None):
        raise ValueError('费用上限需要输入与输出单价（每百万 Token）')
    return out


def cost(opt, inp, out):
    if None in (inp,out,opt.get('inputPrice'),opt.get('outputPrice')):
        return None
    return (inp*opt['inputPrice']+out*opt['outputPrice'])/1e6


def count(value):
    return value if type(value) is int and 0<=value<2**53 else None


def tokens(response):
    i=count(response.get('promptTokens'))
    o=count(response.get('reportedOutput',response.get('completionTokens')))
    estimated=bool(response.get('promptTokensEstimated') and i is not None or
                   response.get('completionTokensEstimated') and o is not None)
    if estimated:
        return i,o,'estimated'
    return i,o,('measured' if i is not None and o is not None else 'partial' if i is not None or o is not None else 'unknown')


def normalize(response):
    """Normalize once, before any grader; never turn missing bytes into wrong answers."""
    r=response
    status=r.get('httpStatus')
    if status is not None and (type(status) is not int or not 100<=status<=599):
        return 'invalid_response'
    if status in (401,403):
        return 'authentication'
    if status==429:
        return 'rate_limit'
    if isinstance(status,int) and status>=500:
        return 'server_error'
    if status==408:
        return 'timeout'
    if status in (400,404,415,422):
        return 'protocol'
    if status is not None and not 200<=status<300:
        return 'http'
    if r.get('failure'):
        reason=r['failure']
        if not isinstance(reason,str):
            return 'invalid_response'
        return reason if reason in UNSCORABLE else 'transport'
    if r.get('truncated'):
        return 'truncated'
    if r.get('refusal'):
        return 'refusal'
    if r.get('not_attached'):
        return 'not_attached'
    if r.get('unsupported_by_client'):
        return 'unsupported_by_client'
    if r.get('toolPending'):
        return 'tool_pending'
    if r.get('toolCalls') or r.get('unrequestedToolCalls'):
        return 'tool'
    if not isinstance(r.get('text',''),str):
        return 'invalid_response'
    return 'ok' if r.get('text','').strip() else 'empty'


def http_detail(code, message=''):
    """Closed vocabulary. Never persist upstream error text or account identifiers."""
    text = str(message)[:4096].casefold().replace('_',' ').replace('-',' ')
    if code == 401:
        return 'authentication'
    if code == 402 or code in (400,403,429) and any(t in text for t in
            ('insufficient balance','insufficient funds','balance is insufficient','credit balance','余额不足','欠费')):
        return 'balance'
    if code in (400,403,429) and any(t in text for t in
            ('insufficient quota','quota exhausted','billing hard limit','quota depleted','配额耗尽','额度用尽')):
        return 'quota'
    if code == 403:
        return 'permission'
    if code == 429:
        return 'rate_limit'
    if code in (400,404,410,422) and any(t in text for t in
            ('model not found','model does not exist','unknown model','invalid model id','模型不存在','模型已下线')):
        return 'model_missing'
    if code == 404:
        return 'path_missing' if any(t in text for t in ('route not found','path not found','unknown endpoint')) else 'not_found'
    if code in (400,413,422) and any(t in text for t in
            ('context length','context window','too many tokens','input too long','上下文超限','上下文长度')):
        return 'context_limit'
    if code in (400,422) and any(t in text for t in
            ('unsupported parameter','invalid parameter','unsupported value','not supported','不支持','参数')):
        return 'parameter'
    if code and 500 <= code <= 599:
        return 'upstream'
    return None


def terminal_cause(entry):
    if entry['kind'] == 'cleanup':
        return None
    if entry.get('detailCode') in HARD_REJECTIONS:
        return entry['detailCode']
    return entry['status'] if entry['status'] in TERMINAL else None


def exception_status(exc):
    if isinstance(exc,Stopped):
        return exc.reason,None
    if isinstance(exc,TimeoutError):
        return 'timeout',None
    code=getattr(exc,'status_code',None)
    if not code and (m:=re.search(r'\bHTTP\s+(\d{3})\b',str(exc))):
        code=int(m[1])
    if code and not 200<=code<300:
        return normalize(dict(httpStatus=code,failure='http')),code
    return {'ProbeTlsError':'tls','TlsCertificateError':'tls','ProbeProtocolError':'protocol',
            'ProbeInvalidResponseError':'invalid_response','ProbeEmptyResponse':'empty',
            'ProbeCancelled':'cancelled'}.get(type(exc).__name__,'transport'),code


def reserve_size(opts):
    """Conservative local reservation, NOT a provider-side token or invoice guarantee."""
    proto=opts.get('protocol')
    n=opts.get('max_tokens',64)
    if proto=='anthropic' and opts.get('reasoning_effort')=='high':
        n=max(n,2048)
    if proto in ('responses','gemini'):
        n=max(16,n)
    raw={k:opts[k] for k in ('prompt','system','messages','tools','extra_tools') if k in opts}
    size=256+len(canonical(raw).encode('utf-8'))
    # Media and hosted CLI context are not reliably tokenizable client-side.
    uncertain=bool(opts.get('content_parts') or opts.get('cli_agent'))
    return size,n,uncertain


def totals(entries,policy,*,legacy_cli=False,legacy_usage=False):
    inferences=[x for x in entries if x['kind'] not in ('upload','cleanup')]
    sent=[x for x in entries if not x['simulated']]
    known=[x for x in inferences if x['metering']=='measured' and not x['simulated']]
    def subtotal(key):
        values=[x[key] for x in inferences if x[key] is not None and not x['simulated'] and
                (x['metering']=='measured' or not legacy_usage and x['metering']=='partial')]
        return sum(values) if values else None
    measured_in=subtotal('inputTokens')
    measured_out=subtotal('outputTokens')
    complete=bool(known) and len(known)==len(inferences)
    cli=[x for x in sent if x.get('transport')=='cli']
    billable=not cli and complete and not any(x.get('media') for x in entries)
    receipts={}
    if cli and not legacy_cli:
        receipts=dict(cliNotStarted=sum(x.get('cliStarted') is False for x in cli),
                      cliLaunchUnknown=sum(x.get('cliStarted') is None for x in cli),
                      cliResponses=sum(x.get('cliStarted') is True and x['status'] in ('ok','tool') for x in cli))
    return dict(logical=len({x['logicalId'] for x in inferences}), inference=sum(x['kind'] not in ('upload','cleanup') for x in sent),
        attempts=len(sent), auxiliary=sum(x['kind'] in ('upload','cleanup') for x in sent),
        cliLaunches=len(cli) if legacy_cli else sum(x.get('cliStarted') is True for x in cli),
        providerRequestsKnown=not cli,**receipts,
        simulated=sum(x['simulated'] for x in entries), retries=sum(x['kind']=='retry' for x in entries),
        refills=sum(x['kind']=='refill' for x in entries), adaptations=sum(x['kind']=='adapt' for x in entries),
        inputTokens=measured_in,outputTokens=measured_out,
        metered=len(known),complete=complete,estimatedCost=cost(policy,measured_in,measured_out) if billable else None,
        uncertainUploads=sum(x['kind']=='upload' and x['status']!='ok' and
            (x.get('httpStatus') is None or x['status'] in ('timeout','server_error')
             or x.get('wireState')=='sent' and 200<=x['httpStatus']<300) for x in entries),
        failedCleanup=sum(x['kind']=='cleanup' and x['status']!='ok' for x in entries))


class Meter:
    """Reserve before sending. A file upload always holds back one deletion slot."""
    def __init__(self,policy,cancel=None,progress=None,*,retries=0,observe=None):
        self.policy=dict(policy)
        self.cancel=cancel or threading.Event()
        self.progress=progress
        self.observe=observe
        self.lock=threading.RLock()
        self.started=time.monotonic()
        self.deadline=self.started+policy['seconds']
        self.entries=[]
        self.halt=None
        self._cleanup=0
        self._input=self._output=0
        self._permits=threading.BoundedSemaphore(policy['concurrency'])
        self.retries=retries
        self._retry_used=0
        self._event=0
        self.validate_target=None

    def snapshot(self):
        with self.lock:
            entries=[dict(x) for x in self.entries]
            return dict(policy=self.policy, entries=entries, stop=self.halt, **totals(entries,self.policy))

    def stop(self):
        if self.cancel.is_set():
            self.halt='cancelled'
        elif not self.halt and time.monotonic()>=self.deadline:
            self.halt='deadline'
        return self.halt

    def require_room(self,count):
        """For a serial multi-step probe: avoid uploading when no inference can fit."""
        with self.lock:
            if self.stop():
                raise Stopped(self.halt)
            if len(self.entries)+self._cleanup+count>self.policy['limit']:
                self.halt='budget'
                raise Stopped('budget')


    def _begin(self,stage,kind,opts,simulated,logical):
        with self.lock:
            if kind=='cleanup':
                if self._cleanup<1:
                    raise Stopped('budget')
                self._cleanup-=1
            else:
                if not self.stop() and self.validate_target and not self.validate_target():
                    self.cancel.set()
                if self.stop():
                    raise Stopped(self.halt)
                if len(self.entries)+self._cleanup+int(kind=='upload')>=self.policy['limit']:
                    self.halt='budget'
                    raise Stopped('budget')
            inp,out,uncertain=(0,0,False) if kind in ('upload','cleanup') else reserve_size(opts)
            i,o=self._input+inp,self._output+out
            p=self.policy
            constrained=any(p.get(k) is not None for k in ('maxInputTokens','maxOutputTokens','maxCost'))
            if constrained and kind!='cleanup' and (
                    uncertain or kind=='upload' or p['maxInputTokens'] is not None and i>p['maxInputTokens']
                    or p['maxOutputTokens'] is not None and o>p['maxOutputTokens']
                    or p['maxCost'] is not None and cost(p,i,o)>p['maxCost']):
                self.halt='budget'
                raise Stopped('budget')
            if kind=='upload':
                self._cleanup+=1
            self._input,self._output=i,o
            pos=len(self.entries)+1
            entry=dict(index=pos,attemptId=f'a{pos}',logicalId=logical or f'q{pos}',stage=stage,kind=kind,
                transport='cli' if opts.get('cli_agent') else 'http',media=uncertain and not opts.get('cli_agent'),
                simulated=simulated,status='in_flight',at=datetime.now().astimezone().isoformat(timespec='milliseconds'),
                inputTokens=None,outputTokens=None,metering='unknown',reservedInput=inp,reservedOutput=out)
            if entry['transport']=='cli':
                entry['cliStarted']=False  # Lookup / validation can fail before spawning.
            sec,rnd,item=TRACK.get()
            if sec:
                entry.update(section=sec,round=rnd,item=item,
                    reservedTotalInput=i,reservedTotalOutput=o,
                    elapsedAtStartMs=round((time.monotonic()-self.started)*1000,3))
            self._event+=1
            entry['startEvent']=self._event
            self.entries.append(entry)
            return entry

    def _finish(self,entry,answer,status,code,started,detail=None):
        with self.lock:
            i,o,m=tokens(answer)
            if entry['simulated']:
                m='simulation'
            dt=round((time.monotonic()-started)*1000,2)
            self._event+=1
            entry.update(status=status,httpStatus=code,inputTokens=i,outputTokens=o,metering=m,elapsedMs=dt,
                         finishEvent=self._event)
            if detail or http_detail(code):
                entry['detailCode']=detail or http_detail(code)
            cause = answer.get('endCause')
            if isinstance(cause,str) and END_STATES.get(cause)==status:
                entry['endCause']=cause
            if self.observe:
                self.observe(entry,answer)
            if answer.get('text'):
                entry['answerDigest']=sha(str(answer['text']))
            if not entry['simulated'] and entry['kind'] not in ('cleanup','upload'):
                # Unknown usage is never credited back to the budget.
                self._input+=(i-entry['reservedInput']) if m=='measured' else 0
                self._output+=(o-entry['reservedOutput']) if m=='measured' else 0
                if m=='measured' and o>entry['reservedOutput']:
                    entry['overOutput']=True
                p=self.policy
                if ((p['maxInputTokens'] is not None and (i is None or self._input>p['maxInputTokens']))
                      or (p['maxOutputTokens'] is not None and (o is None or self._output>p['maxOutputTokens']))
                      or (p['maxCost'] is not None and (m!='measured' or cost(p,self._input,self._output)>p['maxCost']))):
                    self.halt='budget'
            if cause:=terminal_cause(entry):
                self.halt=cause
            if entry['kind']=='upload' and status!='ok':
                self._cleanup-=1
            self.stop()
            if self.halt:
                entry['stopAfter']=self.halt
            if self.progress:
                try:
                    self.progress(sum(x['status']!='in_flight' for x in self.entries),self.policy['limit'],entry['stage'])
                except Exception:
                    # An observer failure must not retry a charge or lose a reserved cleanup.
                    entry['progressUnavailable']=True

    @contextmanager
    def _permit(self, kind):
        while not self._permits.acquire(timeout=.04):
            if kind!='cleanup' and self.stop():
                raise Stopped(self.halt)
        try:
            yield
        finally:
            self._permits.release()

    def call(self,fn,stage,*,kind='inference',logical=None,simulated=False,**opts):
        """One function invocation == one admitted attempt (never pass automatic HTTP retries)."""
        with self._permit(kind):
            while True:
                entry=self._begin(stage,kind,opts,simulated,logical)
                started=time.monotonic()
                kw=dict(opts)
                if kind not in ('cleanup','upload') and not simulated:
                    kw['timeout']=max(.01,min(kw.get('timeout',55),self.deadline-started))
                    if 'cli_agent' in kw:
                        kw['cancel_event']=self.cancel
                        # This is a local runner receipt, never data parsed from a reply.
                        def launched(value):
                            with self.lock:
                                entry['cliStarted']=value
                        kw['on_launch']=launched
                    else:
                        kw.update(single_attempt=True,replay_transient=False,
                                  deadline=min(kw.get('deadline') or self.deadline,self.deadline,
                                               started+kw['timeout']))
                if kind in ('upload','cleanup'):
                    default=15 if kind=='cleanup' else 25
                    kw['timeout']=max(.01,min(kw.get('timeout',default),self.deadline-started))
                boundary=nullcontext()
                if not simulated and 'cli_agent' not in kw:
                    end=min(self.deadline,started+kw['timeout'],kw.get('deadline') or self.deadline)
                    # Finish receiving any already-started upload's file ID so
                    # cancellation can still clean it up, within the wall budget.
                    boundary=TLS.attempt_boundary(end,None if kind in ('cleanup','upload') else self.cancel)
                guard=None
                try:
                    with boundary as guard:
                        if guard and kind=='cleanup' and time.monotonic()>=self.deadline:
                            entry['wireState']='not_started'
                            raise TimeoutError('已截止，未派发清理请求')
                        try:
                            answer=fn(**kw)
                        finally:
                            if guard and guard.wire!='not_started':
                                entry['wireState']=guard.wire
                    if kind in ('cleanup','upload'):
                        self._finish(entry,{},'ok' if answer else 'transport',None,started)
                        return answer
                    if not isinstance(answer,dict):
                        answer=dict(failure='invalid_response')
                except Exception as exc:
                    status,code=exception_status(exc)
                    detail=http_detail(code,str(exc)) if code else None
                    if status=='transport' and getattr(exc,'detail_code',None)=='dns':
                        detail='dns'
                    metrics={}
                    if type(exc).__name__=='ProbeEmptyResponse':
                        metrics.update(getattr(exc,'metrics',{}))
                        metrics['endCause']=getattr(exc,'end_cause',None)
                    elif not code:
                        if status=='timeout':
                            metrics['endCause']='client_deadline'
                        elif status=='transport' and guard and guard.wire in ('writing','sent'):
                            metrics['endCause']='connection_interrupted'
                        elif status=='protocol':
                            metrics['endCause']='unsupported_response'
                    if code is None and guard and guard.status and 200<=guard.status<300:
                        code=guard.status
                    self._finish(entry,metrics,status,code,started,detail)
                    with self.lock:
                        if (kind=='inference' and self._retry_used<self.retries and status=='transport'
                                and not self.stop()):
                            self._retry_used+=1
                            kind,logical='retry',entry['logicalId']
                            continue
                    raise
                status=normalize(answer)
                # Legacy six-check collection already quarantines wire provenance
                # and preserves diagnostic rows. Only reject before workbench grading.
                if entry.get('section') and answer.get('protocolMismatch') and status in ('ok','tool','empty'):
                    status='protocol'
                # Malformed values must never reach downstream JSON, regex or
                # tool graders, even if an adapter supplied a partial result.
                fields=('toolCalls','unrequestedToolCalls')
                bad_calls=any(not isinstance(answer.get(name,[]),list) or
                    any(not isinstance(x,dict) or not isinstance(x.get('name'),str) or not x['name'].strip()
                        for x in answer.get(name,[])) for name in fields)
                if bad_calls or not isinstance(answer.get('text',''),str):
                    answer=dict(answer,text='',toolCalls=[],unrequestedToolCalls=[])
                    if status in ('ok','empty','tool'):
                        status='invalid_response'
                if status=='tool' and not opts.get('tools'):
                    if opts.get('capture_unrequested_tools'):
                        answer=dict(answer,unrequestedToolCalls=answer.get('unrequestedToolCalls') or answer.get('toolCalls'))
                    else:
                        status='tool_pending'
                code=answer.get('httpStatus')
                self._finish(entry,answer,status,code if type(code) is int and 100<=code<=599 else None,started)
                answer=dict(answer,attemptId=entry['attemptId'],logicalId=entry['logicalId'],responseStatus=status)
                if status=='truncated':
                    answer['truncated']=True
                if status in UNSCORABLE and status!='truncated':
                    answer['failure']=status
                return answer


def send(fn,stage,*,kind='inference',logical=None,**kwargs):
    current=ACTIVE.get()
    if current is None:
        return fn(**kwargs)
    return current.call(fn,stage,kind=kind,logical=logical,**kwargs)


def specific_steps(p):
    import model_profiles as profiles
    mode=p.get('mode','http')
    protocol=p.get('protocol','openai')
    model=p.get('model','')
    use_media=p.get('includeMultimodal',p.get('includeSpecific',True))
    use_context=p.get('includePollution',True)
    rec=profiles.recommend_suite(model,mode=mode,protocol=protocol,
        include_negative=p.get('includeNegativeBoundary',False),
        include_multimodal=use_media,include_pollution=use_context,
        overrides_path=p.get('_overridesPath'),endpoint_metadata=p.get('_endpointMetadata'))
    media=list(p.get('selectedProbes',rec['multimodalProbes'])) if use_media else []
    checks=list(p.get('selectedPollution',rec['pollutionProbes'])) if use_context else []
    if len(set(media))!=len(media) or len(set(checks))!=len(checks):
        raise ValueError('重复探针')
    files=sum(k in ('audio','pdf','video_av_sync') for k in media) if (
        protocol=='responses' and mode=='http' and p.get('allowFilesApi') is True) else 0
    adapt=int('audio' in media and protocol in ('openai','responses') and p.get('allowAdapt') is True)
    steps=sum(2 if k in ('c3_system','c5_canary') else 3 if k=='c2_drift' and p.get('deepCacheCheck') else 1
              for k in checks)
    expansion=(2*int('c3_system' in checks)+int('c5_canary' in checks)+int('c6_retention' in checks)
               if p.get('allowContextRetry') is True else 0)
    return dict(media=media,context=checks,auxiliary=files*2,adaptations=adapt,expansion=expansion,
                count=len(media)+steps+files*2+adapt+expansion,contextSteps=steps)


def guarded(kind, estimate, seal=None):
    """Old endpoints can nest under the same plan, never start another spending pool."""
    def decorate(fn):
        @wraps(fn)
        def run(*args,**kwargs):
            if ACTIVE.get() is not None:
                return fn(*args,**kwargs)
            if kind=='probe':
                p=kwargs.get('limits') or {}
                cap=estimate(mode=kwargs.get('mode','http'),suite=kwargs.get('suite','quick'),
                    cli_agent=kwargs.get('cli_agent','codex'),runs=kwargs.get('runs',1))['totalSteps']
            else:
                p=kwargs.get('payload') or (args[-1] if args and isinstance(args[-1],dict) else {})
                cap=estimate(p)
            key=p.get('apiKey') or kwargs.get('api_key') or ''
            for field in ('model','simScenario','specificSimScenario','cliAgent','provider','providerId'):
                if p.get(field) and not public_name(p[field],key):
                    raise ValueError('请核对型号或来源标识，不能包含地址、凭据或私有路径')
            meter=Meter(options(p,cap),kwargs.get('cancel_event'))
            with using(meter):
                result=fn(*args,**kwargs)
                if meter.stop()=='cancelled':
                    raise RuntimeError('用户已取消本次检测')
                result['transportBudget']=meter.snapshot()
                if seal is not None:
                    seal(result)
                return result
        return run
    return decorate
