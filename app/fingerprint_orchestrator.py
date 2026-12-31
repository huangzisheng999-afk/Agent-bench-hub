"""The single service-audit execution boundary. No background sampler or fallback route."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import random
import secrets
import threading
import time
import uuid

import bench_tasks as BT
import dubias_detector as DD
import fingerprint_analysis as A
import fingerprint_budget as B
import deepseek_d2 as D2
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_plan as P
import fingerprint_registry as Registry
import fingerprint_report as R
import model_identifier as MI
import probe_runner as PB
import six_checks as SC
import specific_probes as SP
import version_verifier as V


def now():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


def plan(owner,payload,*,live=False,endpoint_metadata=None):
    """Expand a retest on the server. Client cannot transplant or replace the parent's data."""
    payload={k:v for k,v in payload.items() if not k.startswith('_')}
    p=H.increment(owner,payload) if payload.get('parentId') else dict(payload)
    prepared=P.prepare(owner,p,live=live,endpoint_metadata=endpoint_metadata)
    if p.get('parentId'):
        H.require_parent(owner,prepared.public)
    return prepared


def run(owner,payload,*,live=False,progress=None,cancel=None,partial=None):
    ready=plan(owner,payload,live=live)
    if ready.public['planId']!=payload.get('planId'):
        raise ValueError('计划已改变，请核对新预算后再开始')
    if ready.public['source'] not in ('simulation','manual') and payload.get('accept') is not True:
        raise ValueError('未确认本次请求预算')
    if ready.public['mode']=='desktop':
        raise ValueError('请生成桌面引导会话，按顺序提交回答')
    return Run(owner,ready,payload,progress,cancel,partial).execute()


class Run:
    def __init__(self,owner,ready,payload,progress=None,cancel=None,partial=None):
        self.owner=owner
        self.ready=ready
        self.p=p=ready.public
        # Invalid local state must be discovered before making another paid request.
        if p['source'] not in ('manual','simulation'):
            H.preflight(owner,ready.context.channelId)
        self.ctx=ready.context
        self.demo=p['source']=='simulation'
        self.payload=payload
        self.cancel=cancel or threading.Event()
        self.progress=progress
        self.partial=partial
        self.started=time.monotonic()
        parent=H.load(owner,p['parentId']) if p.get('parentId') else None
        self.seed=parent['evidence']['seed'] if parent else (314159 if self.demo else secrets.randbits(32))
        self.raw=dict(id='audit-'+uuid.uuid4().hex,session=uuid.uuid4().hex,at=now(),plan=p,seed=self.seed,
            errors=[],referenceChanged=False,knowledge=None,distribution=None,tokenizer=None,
            tasks=[],tools=[],media=[],context=[],followup=None,numeric=A.numeric(ready.detector,[],None))
        self.meter=B.Meter(p['budget'],self.cancel,progress,retries=p['parts']['retry'],observe=self.observe)
        self._counter=Counter()

    def observe(self,entry,answer):
        """Whitelist only local metrics. Neither gateway strings nor raw identifiers leave this call."""
        for key,out in (('replyIdDigest','requestTag'),('responseModel','modelTag'),
                        ('systemFingerprint','deploymentTag'),('wireFormat','wireTag')):
            v=answer.get(key)
            if isinstance(v,str) and v:
                entry[out]=E.private_id(self.ready.salt,key,v)
        if answer.get('promptTokensEstimated') and entry.get('inputTokens') is not None:
            entry['inputEstimated']=True
        for flag in ('terminalUnreported','protocolMismatch'):
            if answer.get(flag):
                entry[flag]=True
        if answer.get('serverToolCalls'):
            entry['hostAssisted']=True
        for field in ('cacheReadTokens','cacheWriteTokens'):
            value=B.count(answer.get(field))
            if value is not None or field=='cacheReadTokens' and entry.get('item')=='c2_cache_hit':
                entry[field]=value
        name=answer.get('responseModel')
        if isinstance(name,str) and name:
            entry['nameConflict']=not E.same_model(name,self.p['model'])
        if entry.get('section')=='d2':
            D2.observe(entry,answer)
        if isinstance(answer.get('text'),str):
            entry['returnedChars']=len(answer['text'])

    def call(self,stage,*,fixture=None,logical=None,kind='inference',**opts):
        p=self.p
        if self.meter.stop():
            return dict(failure=self.meter.halt)
        try:
            if self.demo:
                def fake(**kwargs):
                    return dict({'text':'OK', 'responseModel':p['model']},**(fixture or {}))
                return self.meter.call(fake,stage,kind=kind,logical=logical,simulated=True,
                                       protocol=p['protocol'],**opts)
            if p['mode']=='cli':
                prompt=opts.get('prompt','')
                if opts.get('system'):
                    prompt=opts['system']+'\n'+prompt
                return self.meter.call(PB._cli_call,stage,kind=kind,logical=logical,cli_agent=self.ctx.client,
                    prompt=prompt,model=p['model'],timeout=45,reasoning_effort=opts.get('reasoning_effort'))
            section,_,_=B.TRACK.get()
            timeout=p['design']['numericTimeout'] if section in ('numbers','followup') else 55
            return self.meter.call(PB._http_call,stage,kind=kind,logical=logical,protocol=p['protocol'],
                endpoint=self.payload['endpoint'],model=p['model'],api_key=self.payload.get('apiKey',''),
                timeout=timeout,**opts)
        except B.Stopped as exc:
            return dict(failure=exc.reason)
        except Exception as exc:
            status,_=B.exception_status(exc)
            _,_,slot=B.TRACK.get()
            with self.meter.lock:
                a=next((x for x in reversed(self.meter.entries)
                    if x.get('item')==slot and (logical is None or x['logicalId']==logical)
                    and x['stage']==stage and x['status']==status),{})
            return dict(failure=status,attemptId=a.get('attemptId'))

    def emit(self,section,**facts):
        if self.partial:
            try:
                self.partial(dict(section=section,**facts))
            except Exception:
                pass

    def unchanged(self):
        same=(self.owner.dubias is self.ready.detector and P.reference_hash(self.owner)==self.ctx.reference
              and P.scorer_hash()==self.ctx.scorer and P.knowledge_unchanged(self.owner,self.p)
              and E.digest(P.MP.resolve_profile(self.p['model'],overrides_path=P.MP.overrides_path_for(self.owner),
                                               endpoint_metadata=self.ready.endpoint_metadata))==self.p['design']['profile'])
        if 'd2' in self.p['design']:
            try:
                D2.check_bank()
            except (ValueError,OSError):
                same=False
        if not same:
            self.raw['referenceChanged']=True
            self.meter.halt='reference_changed'
        return same

    def dispatch_numbers(self,amount,follow=False):
        section='followup' if follow else 'numbers'
        spare=0 if follow else self.p['design']['refill']
        outputs=[]
        def ask(t):
            idx,ch,retry=t
            key=f'{section}:{idx+1}'
            with B.track(section,idx//3+1,key):
                response=self.call(('追加' if follow else '补采' if retry else '数值')+f' · {idx+1}',
                    prompt=ch.get('prompt',''),max_tokens=8192,temperature=1,logical=key,
                    kind='refill' if retry else 'inference',fixture=dict(text=ch.get('text','')))
            return dict(text=response.get('text') or '',truncated=bool(response.get('truncated')),
                        failure='tool' if response.get('responseStatus')=='tool' else response.get('failure'),
                        expected_count=ch['expected_count'],
                        attemptId=response.get('attemptId'))
        with B.Pool(max_workers=min(3,self.p['budget']['concurrency'])) as pool:
            for i in range(0,amount,3):
                if self.meter.stop() or not self.unchanged():
                    break
                cases=SC.sample_set(self.owner,'',self.ctx.model,bool(i or follow)) if self.demo else DD.generate_dubias_challenges(count=3)
                current=list(pool.map(ask,[(i+j,c,False) for j,c in enumerate(cases)]))
                while spare and not self.meter.stop():
                    slots=[j for j,o in enumerate(current) if o['truncated'] or o['failure']=='timeout'][:spare]
                    if not slots:
                        break
                    fresh=DD.generate_dubias_challenges(count=len(slots))
                    for j,o in zip(slots,pool.map(ask,[(i+j,c,True) for j,c in zip(slots,fresh)])):
                        if o.get('attemptId'):
                            current[j]=o
                    spare-=len(slots)
                outputs.extend(current)
        return outputs

    def numbers(self):
        n=self.p['design']['numbers']
        outputs=self.dispatch_numbers(n)
        if not self.unchanged():
            return
        num=self.raw['numeric']=A.numeric(self.ready.detector,outputs,self.ctx.model)
        pair=num['review']['pair']
        self.emit('numbers',valid=sum(E.row_valid(x) for x in num['rows']),planned=n,
                  nearest=(A.rankings(num) or [{}])[0].get('model'))
        if len(outputs)!=n or self.meter.stop():
            return
        if self.p['parts']['followup'] and (not pair or any(
                d.get('winner')!=pair[0] or not E.row_valid(d) for d in num['rows'])):
            extra=self.dispatch_numbers(3,True)
            if extra and self.unchanged():
                self.raw['followup']=A.numeric(self.ready.detector,extra,self.ctx.model)
        if len(pair)==2 and self.p['parts']['knowledge'] and not SC.version_quality(num['rows']):
            questions=V.contrast(pair,self.ready.knowledge.get)
            if len(questions)<Registry.MIN_CONTRAST or not self.unchanged():
                return
            ledger=self.meter.snapshot()
            env=A.environment(ledger)
            ctx=A.observed_context(self.p,env)
            preview=dict(self.raw,ledger=ledger,environment=env)
            if (not num['geometry'] or env['changed'] or env['responseConflict'] or
                    not all(x['canSupportVersion'] for x in A.samples(preview,ctx,())) or
                    H.already_seen(self.owner,preview,ctx)):
                return
            with B.track('knowledge'):
                result=V.check_knowledge(questions,self.call)
                self.raw['knowledge']=dict(result,pair=list(pair),questionDigest=E.digest(questions))

    def distribution(self):
        n=self.p['parts']['distribution']
        per=self.p['design']['samplesPerCell']
        probes=list(MI.PAMELA_PROBES[:n//per])
        bank=self.owner.pamela['models']
        mid=self.p['pamelaModel']
        items=[]
        rng=random.Random(self.seed)
        for rep in range(per):
            for probe in probes:
                cell=probe['id']
                fixture=None
                if self.demo:
                    dist=bank[mid][cell]['counts']
                    fixture=dict(text=rng.choices(list(dist),weights=list(dist.values()))[0])
                items.append((probe,rep,fixture))
        def ask(arg):
            probe,rep,fixture=arg
            tag=probe['id']
            with B.track('distribution',rep+1,tag):
                r=self.call('短回答 · '+tag,system=probe['system'],prompt=probe['prompt'],
                    max_tokens=512,temperature=1.,fixture=fixture)
            ans=None if r.get('responseStatus')!='ok' else MI.normalize_pamela_answer(r.get('text'),probe)['answer']
            return tag,ans,r.get('attemptId')
        with B.Pool(max_workers=self.p['budget']['concurrency']) as pool:
            rows=list(pool.map(ask,items))
        self.score_distribution(probes,rows)

    def score_distribution(self,probes,rows):
        # Same one-word replies are expected in a distribution. Deduplicate transport IDs, not words.
        tags={a['attemptId']:a.get('requestTag') for a in self.meter.entries}
        observed={p['id']:Counter() for p in probes}
        requests=set()
        records=[]
        independent=bool(rows)
        for cell,answer,attempt in rows:
            key=tags.get(attempt)
            repeat=bool(key and key in requests)
            if repeat or not attempt or not key:
                independent=False
            if key:
                requests.add(key)
            if answer and not repeat:
                observed[cell][answer]+=1
            records.append(dict(cell=cell,attemptId=attempt,usable=bool(answer and not repeat),
                                duplicate=repeat,scoredDigest=E.private_id(self.ready.salt,'word',answer) if answer else None))
        per=self.p['design']['samplesPerCell']
        key=f'{len(probes)}x{per}'
        cmp=self.owner.compare_behavioral(observed,probes,claimed_model=self.p['model'],public_only=True)
        hits=[dict(model=m['model'],meanJsd=m['meanJsd'],cellScores=m['cellScores']) for m in cmp['matches'][:5]]
        counts={k:sum(c.values()) for k,c in observed.items()}
        mix=SC.mixture(self.owner.pamela['models'],observed,cmp.get('claimedRef')) if (
            independent and self.p['source']=='http' and all(v==per for v in counts.values())) else {'state':'insufficient'}
        self.raw['distribution']=dict(design=key,uniqueRequests=independent,cutoff=self.p['design']['wordCutoff'],
                                       counts=counts,ranked=hits,mixture=mix,records=records)
        self.emit('distribution',valid=sum(counts.values()),planned=per*len(probes))

    def tokenizer(self):
        with B.track('tokenizer'):
            name=self.p['model']
            t=SC.stability(self.owner,self.call,name,name)
        self.raw['tokenizer']=SC.tokenizer_metadata(self.owner,t)
        self.emit('tokenizer',valid=int(A.tokenizer_view(self.raw)['complete']),planned=1)

    def task_round(self,rnd):
        effort=self.p['reasoningMode']
        slots=self.p['design']['slots']
        tasks=P.round_items(slots,'reasoning',rnd)
        positions=P.round_items(slots,'tools',rnd)
        if tasks:
            for key,task in BT.generate(self.seed+rnd-1).items():
                if key not in tasks:
                    continue
                with B.track('reasoning',rnd,key):
                    r=self.call('推理 · '+BT.NAMES[key],prompt=task['prompt'],temperature=None,max_tokens=1024,
                        reasoning_effort=effort if effort!='default' else None,
                        fixture=dict(text=json.dumps(task['expected'])))
                normalized=BT.normalized_answer(r.get('text',''))
                passed=None if r.get('responseStatus')!='ok' else BT.grade(r.get('text',''),task['expected'])
                self.raw['tasks'].append(dict(test=BT.NAMES[key],item=key,group=rnd,passed=passed,
                    attemptId=r.get('attemptId'),scoredDigest=E.sha(normalized) if normalized is not None else None,
                    expectedDigest=E.sha(json.dumps(task['expected'],sort_keys=True))))
            self.emit('reasoning',valid=sum(t['passed'] is not None for t in self.raw['tasks']),planned=self.p['parts']['reasoning'])
        if positions and not self.meter.stop():
            refs=[]
            def call(tag,**opts):
                with B.track('tools',rnd,positions[len(refs)]):
                    result=self.call(tag,**opts)
                refs.append(result.get('attemptId'))
                return result
            results=SC.tools_test(call,self.seed+rnd-1,positions=positions)
            self.raw['tools'].extend(dict(x,group=rnd,item=str(index),attemptId=rid)
                                     for index,x,rid in zip(positions,results,refs,strict=True))
            self.emit('tools',valid=sum(t['passed'] is not None for t in self.raw['tools']),planned=self.p['parts']['tools'])

    def specific(self,rnd):
        specs=P.round_specs(self.ready.specs,self.p['design']['slots'],rnd)
        if not (specs['selectedPollution'] or specs['selectedProbes']):
            return
        p=dict(specs,seed=self.seed+rnd-1,extendedMedia=self.p['preset']=='deep' and rnd>1,endpoint=self.payload.get('endpoint',''),
               apiKey=self.payload.get('apiKey',''),cliAgent=self.ctx.client,
               _overridesPath=P.MP.overrides_path_for(self.owner),_endpointMetadata=self.ready.endpoint_metadata)
        with B.track('specific',rnd):
            # Meter observes cancellation, so completed C1–C6 and media rows survive a partial run.
            result=SP.run_specific_suite(p,allow_network=not self.demo)
        data=result['modalities']
        if 'primitives' in p['selectedProbes'] and result.get('primitives'):
            data=data+[result['primitives']]
        for x in data:
            self.raw['media'].append(dict(group=rnd,**{k:x[k] for k in ('id','status','expectedCapability',
                'hostMediated','isNegativeBoundary','sizeBytes','oracleDigest','attemptId','mediaDroppedSuspected',
                'mediaTokenDelta','fieldMatches') if k in x}))
        for x in result['pollution']['items']:
            self.raw['context'].append(dict(group=rnd,**{k:x[k] for k in ('id','status','measuredPromptTokens',
                'estimatedInjectedTokens','expectedRange','promptTokensPair','driftDelta','cacheStatus',
                'effectPassed','priorityPassed','protocolProof','canaryLeaked','depth','hits','meteringStagnated',
                'estimatedTokens') if k in x}))
        # The final ledger is installed only in finish(). Preview this round
        # against a detached, current meter snapshot without sealing it early.
        preview=R.outcomes(dict(self.raw,ledger=self.meter.snapshot()))
        for key in ('context','media'):
            if self.p['parts'][key]:
                completed=preview[key]['tested']
                self.emit(key,valid=completed,planned=len(self.p['design']['slots'][key]))

    def step(self,section,fn,*args):
        if self.meter.stop() or not self.unchanged():
            return
        try:
            fn(*args)
        except B.Stopped as exc:
            self.meter.halt=exc.reason
        except Exception as exc:
            # No exception bodies: upstream errors can contain private endpoints or headers.
            self.raw['errors'].append(dict(section=section,type=type(exc).__name__))
            self.emit(section,failed=True)

    def execute(self):
        parts=self.p['parts']
        with B.using(self.meter):
            if parts.get('d2'):
                self.step('d2',D2.capture,self,H.already_seen)
            for k,fn in (('numbers',self.numbers),('distribution',self.distribution),('tokenizer',self.tokenizer)):
                if parts[k]:
                    # A previous section (including optional retries) may have
                    # consumed the room for the next indivisible retest unit.
                    if self.p['parentId'] and k!='numbers':
                        try:
                            self.meter.require_room(parts[k])
                        except B.Stopped:
                            break
                    self.step(k,fn)
            for i in range(1,self.p['design']['rounds']+1):
                if parts['reasoning'] or parts['tools']:
                    self.step('tasks',self.task_round,i)
                if parts['media'] or parts['context']:
                    self.step('specific',self.specific,i)
        return self.finish()

    def finish(self):
        self.unchanged()
        if self.p['mode']!='desktop':
            self.meter.stop()
        self.raw.update(ledger=self.meter.snapshot(),finishedAt=now(),
                        elapsedMs=round((time.monotonic()-self.started)*1000,2))
        self.raw['environment']=A.environment(self.raw['ledger'])
        return H.store(self.owner,self.raw)
