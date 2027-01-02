"""Bench state adapter. All operations run off the ASGI loop under the existing local UI guard."""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time

import fingerprint_evidence as E
import fingerprint_events as Events
import fingerprint_guide as G
import fingerprint_history as H
import fingerprint_merge as M
import fingerprint_orchestrator as O
import fingerprint_plan as P
import fingerprint_registry as Registry
import fingerprint_verify as Verify
import provider_presets
import probe_runner as PB


class ModelCatalog:
    """Session-only /models snapshots. A model name alone never identifies a target."""

    def __init__(self):
        self._lock = threading.Lock()
        self._nonce = secrets.token_bytes(32)
        self._entries = {}
        self._pending = {}
        self._local = {}

    def _scope(self, p):
        endpoint = str(p.get('endpoint') or '')
        protocol = PB.probe_protocol(p.get('protocol') or 'openai', endpoint)
        provider = p.get('providerId') or ''
        # Saved credentials are versioned by the vault. Direct keys must never
        # be retained in an index, URI or report.
        token = E.private_id(self._nonce, provider, p.get('providerRevision') or '',
                             E.canonical_url(endpoint), protocol, '' if provider else p.get('apiKey') or '')
        return protocol, token

    def begin(self, p):
        protocol, token = self._scope(p)
        generation = object()
        with self._lock:
            self._pending[token] = generation
            self._entries.pop(token, None)
            if not p.get('providerId') and PB._is_loopback_url(p.get('endpoint') or ''):
                self._local[protocol] = token
        return protocol, token, generation

    def finish(self, request, models=None):
        protocol, token, generation = request
        with self._lock:
            if self._pending.get(token) is not generation:
                return False
            del self._pending[token]
            if models is not None:
                while len(self._entries) >= 32:
                    self._entries.pop(next(iter(self._entries)))
                # Replace the entire directory, including empty results.
                self._entries[token] = (protocol, models)
            return True

    def get(self, p):
        if p.get('mode', 'http') != 'http' or p.get('demo') is True or not p.get('endpoint'):
            return None
        protocol, token = self._scope(p)
        with self._lock:
            if token in self._pending:
                raise ValueError('模型目录正在刷新，请稍后重新确认方案')
            return self._entries.get(token, (protocol, {}))[1].get(str(p.get('model') or '').strip())

    def recommendation(self, model, protocol, mode, *, live, provider_id='', catalog_id=''):
        if mode != 'http':
            return None
        if not catalog_id and live:
            saved = provider_presets.list_profiles(live=True)
            pid = provider_id or saved['activeId']
            item = next((x for x in saved['profiles'] if x['id'] == pid), None)
            if item:
                return self.get(dict(model=model, protocol=protocol, providerId=pid,
                                     providerRevision=item.get('revision', ''), endpoint=item['endpoint']))
        if provider_id:
            return None
        with self._lock:
            # Backwards-compatible unqualified lookup only for a local test
            # directory. Direct remote clients use the opaque /models handle.
            key = catalog_id or (self._local.get(protocol) if not live else None)
            entry = self._entries.get(key)
            return entry[1].get(model) if entry and entry[0] == protocol else None


def public_error(exc):
    if isinstance(exc,P.RetestBudgetError):
        return str(exc)
    if type(exc) is ValueError and not str(exc).isascii() and E.public_name(str(exc)):
        return str(exc)
    return '请求参数或证据不匹配，请重新生成检测计划'


def resolve(state,payload):
    p=dict(payload)
    live=state.use_live_host and not state.is_capture
    mode=p.get('mode','http')
    if state.installed and not live:
        raise ValueError('安装版离线模式不执行采样，请显式选择 Live 或演示模式')
    if p.get('demo') is True:
        live=False
        if mode=='http':
            p.update(provider='demo',providerId='demo',endpoint='',apiKey='')
    if mode=='http':
        if (p.get('providerId') or p.get('provider')) and p.get('demo') is not True:
            if p.get('apiKey') or p.get('endpoint'):
                raise ValueError('请勿同时指定已配置服务商与手填端点')
            p=provider_presets.resolve(p,live=live)
            p['provider']=p.get('providerId') or p.get('provider') or 'direct'
        if live and not p.get('endpoint'):
            raise ValueError('请先选择已配置的服务商')
        if not live and not state.PB._is_loopback_url(str(p.get('endpoint') or '')):
            p.update(endpoint='',apiKey='')
    else:
        for field in ('apiKey','endpoint','provider','providerId'):
            p.pop(field,None)
    return p,live


def _issue(state,owner,payload):
    p,live=resolve(state,payload)
    try:
        plan=O.plan(owner,p,live=live,endpoint_metadata=state.model_catalog.get(p)).public
    except P.RetestBudgetError as exc:
        if p.get('previewBudget') is not True:
            raise
        # An editable preview is not an authorization. Never cache a blocked plan.
        return dict(budgetBlocked=True,minimum=exc.minimum,limit=exc.limit)
    token=secrets.token_urlsafe(24)
    now=time.monotonic()
    with state._lock:
        cache=state._service_plans
        for key in list(cache):
            if cache[key][1]<=now:
                cache.pop(key)
        while len(cache)>=32:
            cache.pop(next(iter(cache)))
        cache[token]=(plan['planId'],now+900)
    return dict(plan=plan,authorization=token)


def _execute(state,owner,payload):
    with state._lock:
        if state._probe_inflight or state._ident_inflight or state._specific_inflight:
            raise ValueError('另一个检测正在运行，请等待或取消')
        grant=state._service_plans.pop(payload.get('authorization'),None)
        if not grant or grant[0]!=payload.get('planId') or grant[1]<time.monotonic():
            raise ValueError('请重新确认方案与预算；已用或过期授权不能重复发送')
        state._ident_inflight=True
        state._ident_cancel.clear()
    started=None
    try:
        p,live=resolve(state,payload)
        metadata=state.model_catalog.get(p)
        ready=O.plan(owner,p,live=live,endpoint_metadata=metadata)
        plan=ready.public
        if plan['planId']!=grant[0]:
            raise ValueError('检测对象或采样设计已改变，请重新确认')
        if plan['source']=='manual':
            if len(state._service_guides)>=24:
                raise ValueError('待处理桌面会话已满，请先核对并结束不再使用的会话')
            g=G.Guide(owner,ready,p,state._specific_pack_output_dir())
            with state._lock:
                state._service_guides[g.session]=g
            return dict(guide=g.state())
        if plan['source']!='simulation' and p.get('accept') is not True:
            raise ValueError('请先确认本次请求、时间和费用预算')
        limit=plan['budget']['limit']
        estimate=min(plan['budget']['seconds'],max(1,limit*4//plan['budget']['concurrency']))
        started=state._begin_fp_progress('service',plan['mode'],dict(totalSteps=limit,typicalSec=estimate))
        def partial(item):
            with state._lock:
                d=state._fp_progress
                d.setdefault('completedItems',{})[item['section']]=item
                snapshot=dict(d,completedItems=dict(d['completedItems']))
            state.broadcast(dict(type='fingerprint_progress',progress=snapshot))
        run=O.Run(owner,ready,p,lambda d,t,s:state._step_fp_progress(started,estimate,d,t,s),
                  state._ident_cancel,partial)
        if plan['source'] in ('http','loopback'):
            def still_bound():
                try:
                    if state.model_catalog.get(p)!=metadata:
                        return False
                    if not (live and p.get('providerId')):
                        return True
                    current=provider_presets.resolve(dict(providerId=p['providerId'],
                        providerRevision=p.get('providerRevision','')),live=True)
                    return current['endpoint']==p['endpoint'] and current['apiKey']==p['apiKey']
                except (ValueError,OSError,RuntimeError):
                    return False
            run.meter.validate_target=still_bound
        doc=run.execute()
        if M.is_supplement_doc(doc):
            root_id=doc['evidence']['plan']['parentId']
            merged=H.merged_report(owner,root_id)
            return dict(report=merged,batch=doc,mergedInto=root_id)
        return dict(report=doc)
    finally:
        if started is not None:
            state._end_fp_progress()
        with state._lock:
            state._ident_inflight=False


def request(state,operation,payload):
    owner=state.model_identifier
    try:
        if operation=='event':
            return Events.handle(state,owner,payload)
        if operation=='plan':
            return _issue(state,owner,payload)
        if operation=='run':
            return _execute(state,owner,payload)
        if operation=='progress':
            with state._lock:
                return dict(progress=dict(state._fp_progress))
        if operation=='guide':
            with state._lock:
                if payload.get('action')=='list':
                    return dict(guides=[g.state() for g in state._service_guides.values()])
                guide=state._service_guides.get(payload.get('sessionCode'))
            if not guide:
                raise ValueError('桌面会话已结束或不属于当前程序')
            if payload.get('action')=='open' and state.is_capture:
                raise ValueError('隔离验收模式不打开本机窗口')
            res=guide.action(payload)
            if guide.destroyed:
                with state._lock:
                    state._service_guides.pop(guide.session,None)
            return res
        if operation=='history':
            return H.history(owner,payload)
        if operation=='snapshot':
            return H.pin(owner,payload)
        if operation=='archive':
            return H.archive(owner,payload)
        if operation=='enroll':
            return Registry.enroll_local(owner,payload)
        if operation=='local-compare':
            return Registry.compare_local(owner,payload)
        if operation=='registry':
            return Registry.inventory(owner)
        if operation=='coverage':
            return dict(matrix=Registry.coverage(tuple(owner.dubias.model_ids),Registry.SC.ref_hash(Registry.SC.KBF)))
        if operation=='recipe':
            return H.recipe(owner,payload['id'])
        if operation=='report':
            if payload.get('raw') is True:
                return dict(report=H.load(owner,payload['id']))
            return dict(report=H.merged_report(owner,payload['id']))
        if operation=='export':
            # JS Number coercion changes 1.0 -> 1 and can round integer identifiers.
            # Serialize the sealed local body, not the browser's parsed object.
            if payload.get('raw') is True:
                doc=H.load(owner,payload['id'])
                if payload.get('sha256')!=doc['sha256']:
                    raise ValueError('导出摘要与本机记录不符，请重新打开报告')
                return dict(json=json.dumps(doc,ensure_ascii=False,allow_nan=False,indent=2))
            root_doc,sup_docs,merged_doc=H.load_bundle(owner,payload['id'])
            if payload.get('sha256')!=merged_doc['sha256']:
                raise ValueError('导出摘要与本机记录不符，请重新打开报告')
            exported=dict(merged_doc,batchDocs=[root_doc,*sup_docs]) if sup_docs else root_doc
            return dict(json=json.dumps(exported,ensure_ascii=False,allow_nan=False,indent=2))
        if operation=='verify':
            if payload.get('raw') is True:
                return Verify.verify(H.load(owner,payload['id']),tokenizer=owner.tokenizer_raw)
            root_doc,sup_docs,merged_doc=H.load_bundle(owner,payload['id'])
            target=dict(merged_doc,batchDocs=[root_doc,*sup_docs]) if sup_docs else root_doc
            return Verify.verify(target,tokenizer=owner.tokenizer_raw)
    except sqlite3.Error:
        raise ValueError('审计记录暂不可写入或被锁定，未自动重试采样') from None
    raise ValueError('不支持的审计操作')
