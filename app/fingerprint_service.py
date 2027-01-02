"""Bench state adapter. All operations run off the ASGI loop under the existing local UI guard."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
import json
import secrets
import sqlite3
import threading
import time

import fingerprint_diff as Diff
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

PLAN_TTL_SECONDS = 900
PLAN_SUMMARY_CAP = 64
ATTEMPT_DEDUP_TTL_SECONDS = 120.0
LAST_COMPLETED_TTL_SECONDS = 900.0
_CLIENT_META_KEYS = ('previousPlanId', 'eventId', 'clientAttemptId')


class ServiceError(ValueError):
    """Structured 4xx error carrying backward-compatible Chinese `detail` plus machine fields."""

    def __init__(
        self,
        detail: str,
        *,
        code: str,
        status_code: int = 422,
        reason_codes: list[str] | None = None,
        plan_diff: dict | None = None,
        extra: dict | None = None,
    ):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = int(status_code)
        self.reason_codes = list(reason_codes or [])
        self.plan_diff = plan_diff
        self.extra = dict(extra or {})

    def body(self) -> dict:
        out = {'detail': self.detail, 'code': self.code}
        if self.reason_codes:
            out['reasonCodes'] = list(self.reason_codes)
        if self.plan_diff is not None:
            out['planDiff'] = self.plan_diff
        out.update(self.extra)
        return out


class ModelCatalog:
    """Session-only /models snapshots. A model name alone never identifies a target."""

    def __init__(self):
        self._lock = threading.Lock()
        self._nonce = secrets.token_bytes(32)
        self._entries = {}
        self._pending = {}
        self._local = {}
        self._last_signatures = {}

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
        accepted, _ = self.finish_checked(request, models)
        return accepted

    def finish_checked(self, request, models=None, *, model_ids=None):
        protocol, token, generation = request
        with self._lock:
            if self._pending.get(token) is not generation:
                return False, False
            del self._pending[token]
            changed = False
            if models is not None:
                while len(self._entries) >= 32:
                    self._entries.pop(next(iter(self._entries)))
                # Replace the entire directory, including empty results.
                self._entries[token] = (protocol, models)
                id_tuple = tuple(model_ids) if model_ids is not None else tuple(sorted(models))
                sig = (protocol, id_tuple, E.digest(models))
                prev_sig = self._last_signatures.get(token)
                changed = (prev_sig is None and (bool(id_tuple) or bool(models))) or (
                    prev_sig is not None and prev_sig != sig
                )
                while len(self._last_signatures) >= 32 and token not in self._last_signatures:
                    self._last_signatures.pop(next(iter(self._last_signatures)))
                self._last_signatures[token] = sig
            return True, changed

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


def _ensure_service_state(state):
    with state._lock:
        if not isinstance(getattr(state, '_plan_summaries', None), OrderedDict):
            state._plan_summaries = OrderedDict()
        if not isinstance(getattr(state, '_invalidated_plans', None), OrderedDict):
            state._invalidated_plans = OrderedDict()
        if not isinstance(getattr(state, '_attempt_dedup', None), dict):
            state._attempt_dedup = {}
        if not isinstance(getattr(state, '_catalog_counter', None), dict):
            state._catalog_counter = {'count': 0, 'lastFetchedAt': None}
        if not hasattr(state, '_active_service_meter'):
            state._active_service_meter = None
        if not hasattr(state, '_active_service_meta'):
            state._active_service_meta = None
        if not hasattr(state, '_last_fp_completed'):
            state._last_fp_completed = None


def _cost_meta(plan: dict) -> dict:
    source = plan['source']
    mode = plan['mode']
    budget = plan['budget']
    parts = plan['parts']
    forecast = plan['forecast']
    if mode == 'cli':
        return {
            'status': 'host_unobservable',
            'priceKnown': False,
            'estimatedCost': None,
            'label': '费用与内部请求数未知（CLI 宿主）',
            'disclaimer': 'CLI 内部模型调用次数与费用均不可观测，未知费用不按免费或 0 元处理',
        }
    if source == 'simulation' or mode == 'desktop':
        return {
            'status': 'local_free',
            'priceKnown': True,
            'estimatedCost': 0.0,
            'label': '本机无外发费用',
            'disclaimer': '演示或桌面本地引导不外发模型接口请求，不产生渠道计费',
        }
    has_price = budget.get('inputPrice') is not None and budget.get('outputPrice') is not None
    if not has_price:
        return {
            'status': 'unknown_price',
            'priceKnown': False,
            'estimatedCost': None,
            'label': '费用未知（按渠道计费）',
            'disclaimer': '未填写单价或含媒体/CLI 不可估项，未知价格不按免费或 0 元处理',
        }
    has_unmetered = bool(parts.get('media') or parts.get('auxiliary'))
    if has_unmetered:
        return {
            'status': 'unmetered_modality',
            'priceKnown': False,
            'estimatedCost': None,
            'label': '文本可估，媒体/隐藏思考费用未知',
            'disclaimer': '含媒体、上传或隐藏思考等不可可靠按纯文本估价项，未知价格不按免费或 0 元处理',
        }
    if forecast.get('estimatedCost') is not None:
        return {
            'status': 'estimated',
            'priceKnown': True,
            'estimatedCost': forecast['estimatedCost'],
            'label': '按已填单价估算（非账单上限）',
            'disclaimer': '基于完整方案预设 Token 估算，实际费用以渠道账单为准',
        }
    return {
        'status': 'unknown_price',
        'priceKnown': False,
        'estimatedCost': None,
        'label': '费用未知（按渠道计费）',
        'disclaimer': '未填写单价或含媒体/CLI 不可估项，未知价格不按免费或 0 元处理',
    }


def _catalog_counter_view(state) -> dict:
    _ensure_service_state(state)
    with state._lock:
        c = dict(state._catalog_counter)
    return {
        'sessionCatalogRequests': int(c.get('count') or 0),
        'catalogInferenceRequests': 0,
        'lastCatalogFetchedAt': c.get('lastFetchedAt'),
        'note': '目录查询不计入本次推理预算上限',
    }


def _plan_summary(plan: dict, p: dict, endpoint_metadata) -> dict:
    ctx = plan['binding']
    d = plan['design']
    b = plan['budget']
    return {
        'planId': plan['planId'],
        'channel': ctx['channel'],
        'mode': plan['mode'],
        'source': plan['source'],
        'provider': ctx['provider'],
        'providerRevision': str(p.get('providerRevision') or ''),
        'client': ctx['client'],
        'model': plan['model'],
        'protocol': plan['protocol'],
        'preset': plan['preset'],
        'engine': plan['engine'],
        'intent': plan['intent'],
        'parentId': plan['parentId'],
        'reasoningMode': plan['reasoningMode'],
        'reference': plan['reference'],
        'knowledgeDigest': plan.get('knowledgeDigest'),
        'profile': d['profile'],
        'scorer': plan['scorer'],
        'deploymentId': ctx['deploymentId'],
        'group': ctx['group'],
        'endpointId': ctx['endpointId'],
        'accountId': ctx['accountId'],
        'endpointMetadataDigest': E.digest(endpoint_metadata) if endpoint_metadata is not None else None,
        'budget': {
            'limit': b['limit'],
            'maximum': b['maximum'],
            'seconds': b['seconds'],
            'concurrency': b['concurrency'],
            'maxInputTokens': b['maxInputTokens'],
            'maxOutputTokens': b['maxOutputTokens'],
            'inputPrice': b['inputPrice'],
            'outputPrice': b['outputPrice'],
            'maxCost': b['maxCost'],
        },
        'flags': dict(plan['flags']),
        'design': {
            'media': list(d['media']),
            'contextProbes': list(d['contextProbes']),
            'numbers': d['numbers'],
            'depth': d['depth'],
            'rounds': d['rounds'],
            'distribution': d['distribution'],
            'refill': d['refill'],
        },
    }


def _remember_plan_summary(state, summary: dict) -> None:
    _ensure_service_state(state)
    pid = summary['planId']
    with state._lock:
        cache = state._plan_summaries
        if pid in cache:
            cache.move_to_end(pid)
        else:
            while len(cache) >= PLAN_SUMMARY_CAP:
                cache.popitem(last=False)
        cache[pid] = summary


def _diff_summaries(
    old: dict | None,
    new: dict | None,
    *,
    previous_plan_id: str | None,
    invalidation: dict | None = None,
) -> dict:
    prev_id = str(previous_plan_id or '').strip() or None
    if new is not None and prev_id and prev_id == new.get('planId') and not invalidation:
        return {'changed': False, 'previousPlanId': prev_id, 'reasons': []}
    if not prev_id and not invalidation:
        return {'changed': False, 'previousPlanId': None, 'reasons': []}

    reasons: list[dict] = []
    if old is not None and new is not None:
        if (old['mode'] != new['mode'] or old['source'] != new['source']
                or old['channel'] != new['channel'] or old['provider'] != new['provider']
                or old['providerRevision'] != new['providerRevision']
                or old['endpointId'] != new['endpointId'] or old['accountId'] != new['accountId']):
            reasons.append({
                'code': 'provider_changed',
                'field': 'channel',
                'label': '检测渠道或服务商配置已变更',
                'before': old['channel'],
                'after': new['channel'],
            })
        if old['model'] != new['model']:
            reasons.append({
                'code': 'model_changed',
                'field': 'model',
                'label': '声明模型已变更',
                'before': old['model'],
                'after': new['model'],
            })
        if old['protocol'] != new['protocol']:
            reasons.append({
                'code': 'protocol_changed',
                'field': 'protocol',
                'label': '接口协议已变更',
                'before': old['protocol'],
                'after': new['protocol'],
            })
        if old['endpointMetadataDigest'] != new['endpointMetadataDigest']:
            reasons.append({
                'code': 'catalog_changed',
                'field': 'design.media',
                'label': '模型目录已刷新，自动调整多模态探针项',
                'before': old['design']['media'],
                'after': new['design']['media'],
            })
        if old['reference'] != new['reference'] or old['knowledgeDigest'] != new['knowledgeDigest']:
            reasons.append({
                'code': 'reference_changed',
                'field': 'reference',
                'label': '参考库或知识对照版本已变更',
                'before': (old['reference'] or '')[:12],
                'after': (new['reference'] or '')[:12],
            })
        if old['profile'] != new['profile']:
            reasons.append({
                'code': 'profile_changed',
                'field': 'design.profile',
                'label': '模型能力画像覆盖已变更',
                'before': (old['profile'] or '')[:12],
                'after': (new['profile'] or '')[:12],
            })
        if old['budget']['limit'] != new['budget']['limit']:
            reasons.append({
                'code': 'budget_changed',
                'field': 'budget.limit',
                'label': '请求硬上限变更',
                'before': old['budget']['limit'],
                'after': new['budget']['limit'],
            })
        elif old['budget'] != new['budget']:
            changed_keys = [k for k in old['budget'] if old['budget'][k] != new['budget'][k]]
            reasons.append({
                'code': 'budget_changed',
                'field': 'budget.' + (changed_keys[0] if changed_keys else 'policy'),
                'label': '预算、并发或单价参数已变更',
                'before': old['budget'][changed_keys[0]] if changed_keys else None,
                'after': new['budget'][changed_keys[0]] if changed_keys else None,
            })
        if (old['preset'] != new['preset'] or old['engine'] != new['engine']
                or old['reasoningMode'] != new['reasoningMode']
                or old['flags'] != new['flags'] or old['design'] != new['design']):
            # Avoid duplicating catalog_changed if only media changed due to catalog
            if not (old['endpointMetadataDigest'] != new['endpointMetadataDigest']
                    and old['preset'] == new['preset'] and old['engine'] == new['engine']
                    and old['reasoningMode'] == new['reasoningMode'] and old['flags'] == new['flags']
                    and {k: v for k, v in old['design'].items() if k != 'media'}
                    == {k: v for k, v in new['design'].items() if k != 'media'}):
                reasons.append({
                    'code': 'design_changed',
                    'field': 'design',
                    'label': '预设、引擎、检测项或采样参数已变更',
                    'before': {'preset': old['preset'], 'engine': old['engine'], 'numbers': old['design']['numbers']},
                    'after': {'preset': new['preset'], 'engine': new['engine'], 'numbers': new['design']['numbers']},
                })
        if old['deploymentId'] != new['deploymentId'] or old['group'] != new['group']:
            reasons.append({
                'code': 'deployment_changed',
                'field': 'deployment',
                'label': '环境备注或分组绑定已变更',
                'before': None,
                'after': None,
            })

    if invalidation:
        inv_code = invalidation.get('code') or 'authorization_invalidated'
        if not any(r['code'] == inv_code for r in reasons):
            reasons.insert(0, {
                'code': inv_code,
                'field': inv_code,
                'label': invalidation.get('label') or '相关配置已变更，原授权已失效',
                'before': None,
                'after': None,
            })

    changed = bool(reasons) or (new is not None and prev_id is not None and prev_id != new.get('planId')) or bool(invalidation)
    if changed and not reasons:
        reasons.append({
            'code': 'plan_changed',
            'field': 'planId',
            'label': '检测计划已变化，请重新核对方案与预算',
            'before': prev_id[:12] if prev_id else None,
            'after': (new.get('planId') or '')[:12] if new else None,
        })
    return {'changed': changed, 'previousPlanId': prev_id, 'reasons': reasons}


def derive_accounting(meter_snap: dict, *, plan: dict, catalog_requests: int, cost_status: str) -> dict:
    """Read-only derivation of live/terminal accounting from Meter.snapshot() (ADR-B-01)."""
    entries = meter_snap.get('entries') or []
    policy = meter_snap.get('policy') or plan['budget']
    limit = int(policy.get('limit') or 0)
    dispatched = len(entries)
    in_flight = sum(1 for x in entries if x.get('status') == 'in_flight')
    completed = dispatched - in_flight
    succeeded = sum(
        1 for x in entries
        if x.get('status') in ('ok', 'tool') and x.get('kind') not in ('upload', 'cleanup')
    )
    invalid = sum(
        1 for x in entries
        if x.get('status') not in ('in_flight', 'ok', 'tool') and x.get('kind') not in ('upload', 'cleanup')
    )
    not_dispatched = max(0, limit - dispatched)
    retries = int(meter_snap.get('retries') or 0)
    auxiliary = int(meter_snap.get('auxiliary') or 0)

    inf_done = [
        x for x in entries
        if x.get('status') != 'in_flight' and x.get('kind') not in ('upload', 'cleanup')
    ]
    if not inf_done:
        metering = 'unknown'
    elif all(x.get('simulated') for x in inf_done):
        metering = 'simulation'
    elif meter_snap.get('complete'):
        metering = 'measured'
    elif any(x.get('metering') in ('measured', 'partial') for x in inf_done):
        metering = 'partial'
    elif any(x.get('metering') == 'estimated' for x in inf_done):
        metering = 'estimated'
    else:
        metering = 'unknown'

    if plan['mode'] == 'cli':
        eff_cost_status = 'host_unobservable'
        est_cost = None
    elif plan['source'] == 'simulation' or plan['mode'] == 'desktop':
        eff_cost_status = 'local_free'
        est_cost = 0.0
    else:
        est_cost = meter_snap.get('estimatedCost')
        has_price = policy.get('inputPrice') is not None and policy.get('outputPrice') is not None
        has_media = bool(
            plan['parts'].get('media')
            or plan['parts'].get('auxiliary')
            or any(x.get('media') for x in entries)
        )
        if not has_price:
            eff_cost_status = 'unknown_price'
            est_cost = None
        elif has_media:
            eff_cost_status = 'unmetered_modality'
            est_cost = None
        elif est_cost is not None:
            eff_cost_status = 'estimated'
        else:
            eff_cost_status = cost_status or 'unknown_price'

    return {
        'limit': limit,
        'dispatched': dispatched,
        'inFlight': in_flight,
        'completed': completed,
        'succeeded': succeeded,
        'invalid': invalid,
        'notDispatched': not_dispatched,
        'retries': retries,
        'auxiliary': auxiliary,
        'catalogRequests': int(catalog_requests),
        'inputTokens': meter_snap.get('inputTokens'),
        'outputTokens': meter_snap.get('outputTokens'),
        'metering': metering,
        'costStatus': eff_cost_status,
        'estimatedCost': est_cost,
    }


def build_receipt(meter_snap: dict, *, plan: dict, catalog_requests: int, cost_status: str) -> dict:
    acc = derive_accounting(
        meter_snap,
        plan=plan,
        catalog_requests=catalog_requests,
        cost_status=cost_status,
    )
    return {
        'catalogRequests': acc['catalogRequests'],
        'dispatched': acc['dispatched'],
        'succeeded': acc['succeeded'],
        'invalid': acc['invalid'],
        'inFlight': acc['inFlight'],
        'notDispatched': acc['notDispatched'],
        'retries': acc['retries'],
        'auxiliary': acc['auxiliary'],
        'costStatus': acc['costStatus'],
        'estimatedCost': acc['estimatedCost'],
        'stop': meter_snap.get('stop'),
        'cliProviderRequestsUnknown': plan['mode'] == 'cli',
    }


def progress_snapshot(state) -> dict:
    """Lock-safe read of live progress + accounting (or 15-minute lastCompleted)."""
    _ensure_service_state(state)
    now_mono = time.monotonic()
    with state._lock:
        prog = dict(state._fp_progress)
        if 'completedItems' in prog and isinstance(prog['completedItems'], dict):
            prog['completedItems'] = dict(prog['completedItems'])
        meter = state._active_service_meter
        meta = dict(state._active_service_meta) if isinstance(state._active_service_meta, dict) else None
        cat_count = int(state._catalog_counter.get('count') or 0)
        cancelling = bool(state._ident_cancel.is_set())
        lc_entry = state._last_fp_completed
        lc = None
        if lc_entry is not None:
            lc_obj, lc_exp = lc_entry
            if now_mono <= lc_exp:
                lc = dict(lc_obj)
                if isinstance(lc.get('accounting'), dict):
                    lc['accounting'] = dict(lc['accounting'])
            else:
                state._last_fp_completed = None

    if prog.get('active'):
        if meter is not None and meta is not None:
            # Acquired strictly OUTSIDE state._lock to maintain lock ordering.
            snap = meter.snapshot()
            prog['accounting'] = derive_accounting(
                snap,
                plan=meta['_plan'],
                catalog_requests=cat_count,
                cost_status=meta['costStatus'],
            )
            prog['cancelling'] = cancelling
        return prog

    if lc is not None:
        return {'active': False, 'lastCompleted': lc}
    return {'active': False}


def public_error(exc):
    if isinstance(exc, ServiceError):
        return exc.detail
    if isinstance(exc, P.RetestBudgetError):
        return str(exc)
    if type(exc) is ValueError and not str(exc).isascii() and E.public_name(str(exc)):
        return str(exc)
    return '请求参数或证据不匹配，请重新生成检测计划'


def _strip_meta_keys(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in _CLIENT_META_KEYS}


def resolve(state, payload):
    p = _strip_meta_keys(dict(payload))
    live = state.use_live_host and not state.is_capture
    mode = p.get('mode', 'http')
    if state.installed and not live:
        raise ValueError('安装版离线模式不执行采样，请显式选择 Live 或演示模式')
    if p.get('demo') is True:
        live = False
        if mode == 'http':
            p.update(provider='demo', providerId='demo', endpoint='', apiKey='')
    if mode == 'http':
        if (p.get('providerId') or p.get('provider')) and p.get('demo') is not True:
            if p.get('apiKey') or p.get('endpoint'):
                raise ValueError('请勿同时指定已配置服务商与手填端点')
            p = provider_presets.resolve(p, live=live)
            p['provider'] = p.get('providerId') or p.get('provider') or 'direct'
        if live and not p.get('endpoint'):
            raise ValueError('请先选择已配置的服务商')
        if not live and not state.PB._is_loopback_url(str(p.get('endpoint') or '')):
            p.update(endpoint='', apiKey='')
    else:
        for field in ('apiKey', 'endpoint', 'provider', 'providerId'):
            p.pop(field, None)
    return p, live


def _issue(state, owner, payload):
    _ensure_service_state(state)
    previous_plan_id = payload.get('previousPlanId')
    if previous_plan_id is not None and not isinstance(previous_plan_id, str):
        raise ValueError('上一次计划标识格式无效')
    p, live = resolve(state, payload)
    metadata = state.model_catalog.get(p)
    try:
        plan = O.plan(owner, p, live=live, endpoint_metadata=metadata).public
    except P.RetestBudgetError as exc:
        if p.get('previewBudget') is not True:
            raise
        # An editable preview is not an authorization. Never cache a blocked plan.
        return dict(budgetBlocked=True, minimum=exc.minimum, limit=exc.limit)

    summary = _plan_summary(plan, p, metadata)
    with state._lock:
        old_summary = state._plan_summaries.get(previous_plan_id) if previous_plan_id else None
        inv_record = state._invalidated_plans.get(previous_plan_id) if previous_plan_id else None
    _remember_plan_summary(state, summary)

    token = secrets.token_urlsafe(24)
    now_mono = time.monotonic()
    now_dt = datetime.now().astimezone()
    with state._lock:
        cache = state._service_plans
        for key in list(cache):
            if cache[key][1] <= now_mono:
                cache.pop(key)
        while len(cache) >= 32:
            cache.pop(next(iter(cache)))
        cache[token] = (plan['planId'], now_mono + PLAN_TTL_SECONDS)

    plan_meta = {
        'issuedAt': now_dt.isoformat(timespec='seconds'),
        'expiresAt': (now_dt + timedelta(seconds=PLAN_TTL_SECONDS)).isoformat(timespec='seconds'),
        'ttlSeconds': PLAN_TTL_SECONDS,
        'singleUse': True,
    }
    plan_diff = _diff_summaries(
        old_summary,
        summary,
        previous_plan_id=previous_plan_id,
        invalidation=inv_record,
    )
    return dict(
        plan=plan,
        authorization=token,
        planMeta=plan_meta,
        costMeta=_cost_meta(plan),
        catalogCounter=_catalog_counter_view(state),
        planDiff=plan_diff,
    )


def _preview_summary_safe(state, owner, payload) -> dict | None:
    try:
        p, live = resolve(state, payload)
        metadata = state.model_catalog.get(p)
        ready = O.plan(owner, p, live=live, endpoint_metadata=metadata)
        return _plan_summary(ready.public, p, metadata)
    except Exception:
        return None


def _raise_auth_or_drift_error(
    state,
    owner,
    payload: dict,
    *,
    code: str,
    old_plan_id: str | None,
    old_summary: dict | None,
    new_summary: dict | None,
    invalidation: dict | None,
) -> None:
    if new_summary is None:
        new_summary = _preview_summary_safe(state, owner, payload)
    diff = _diff_summaries(
        old_summary,
        new_summary,
        previous_plan_id=old_plan_id,
        invalidation=invalidation,
    )
    if not diff['changed']:
        fallback_code = invalidation['code'] if invalidation else code
        fallback_label = (
            invalidation['label'] if invalidation
            else '原授权已失效、过期或已被使用，请重新确认方案与预算'
            if code == 'authorization_invalidated'
            else '检测对象或采样设计已改变，请重新确认方案与预算'
        )
        diff = {
            'changed': True,
            'previousPlanId': old_plan_id or None,
            'reasons': [{
                'code': fallback_code,
                'field': fallback_code,
                'label': fallback_label,
                'before': None,
                'after': None,
            }],
        }
    reason_codes = list(dict.fromkeys(r['code'] for r in diff['reasons']))
    summary_text = '；'.join(r['label'] for r in diff['reasons'][:2])
    if code == 'authorization_invalidated':
        detail = f'原授权已失效（{summary_text}），请重新核对预算后确认。'
    else:
        detail = f'检测方案已漂移（{summary_text}），请重新核对预算后确认。'
    raise ServiceError(
        detail,
        code=code,
        status_code=422,
        reason_codes=reason_codes,
        plan_diff=diff,
    )


def _execute(state, owner, payload):
    _ensure_service_state(state)
    attempt_id = payload.get('clientAttemptId')
    if attempt_id is not None:
        if not isinstance(attempt_id, str) or not attempt_id.strip() or len(attempt_id) > 128:
            raise ValueError('提交标识格式无效')
        attempt_id = attempt_id.strip()

    now_mono = time.monotonic()
    dup_entry = None
    stale_reason = None
    old_plan_id = payload.get('planId') if isinstance(payload.get('planId'), str) else None
    old_summary = None
    inv_record = None
    grant = None

    with state._lock:
        # 1) Prune and check 120s clientAttemptId deduplication table FIRST.
        dedup = state._attempt_dedup
        for k in list(dedup):
            if now_mono - dedup[k]['at'] > ATTEMPT_DEDUP_TTL_SECONDS:
                dedup.pop(k, None)
        if attempt_id and attempt_id in dedup:
            dup_entry = dict(dedup[attempt_id])
        else:
            if state._probe_inflight or state._ident_inflight or state._specific_inflight:
                raise ValueError('另一个检测正在运行，请等待或取消')
            grant = state._service_plans.pop(payload.get('authorization'), None)
            if not grant or grant[1] < now_mono:
                stale_reason = 'authorization_invalidated'
                old_summary = state._plan_summaries.get(old_plan_id) if old_plan_id else None
                inv_record = state._invalidated_plans.get(old_plan_id) if old_plan_id else None
            elif grant[0] != old_plan_id:
                stale_reason = 'plan_drifted'
                old_plan_id = grant[0]
                old_summary = state._plan_summaries.get(grant[0])
                inv_record = state._invalidated_plans.get(grant[0])
            else:
                state._ident_inflight = True
                state._ident_cancel.clear()
                old_summary = state._plan_summaries.get(grant[0])
                inv_record = state._invalidated_plans.get(grant[0])
                if attempt_id:
                    dedup[attempt_id] = {
                        'status': 'inflight',
                        'at': now_mono,
                        'planId': grant[0],
                    }

    if dup_entry is not None:
        extra = {'progress': progress_snapshot(state)}
        if dup_entry.get('reportId'):
            extra['reportId'] = dup_entry['reportId']
        if dup_entry.get('rootId'):
            extra['rootId'] = dup_entry['rootId']
        raise ServiceError(
            '该次提交正在执行或已完成，请勿重复发送',
            code='duplicate_submit',
            status_code=409,
            reason_codes=['duplicate_submit'],
            extra=extra,
        )

    if stale_reason is not None:
        _raise_auth_or_drift_error(
            state,
            owner,
            payload,
            code=stale_reason,
            old_plan_id=old_plan_id,
            old_summary=old_summary,
            new_summary=None,
            invalidation=inv_record,
        )

    started = None
    run = None
    plan = None
    cost_meta = None
    cat_requests = _catalog_counter_view(state)['sessionCatalogRequests']
    last_completed = None
    completed_ok = False
    try:
        p, live = resolve(state, payload)
        metadata = state.model_catalog.get(p)
        ready = O.plan(owner, p, live=live, endpoint_metadata=metadata)
        plan = ready.public
        if plan['planId'] != grant[0]:
            new_summary = _plan_summary(plan, p, metadata)
            _raise_auth_or_drift_error(
                state,
                owner,
                payload,
                code='plan_drifted',
                old_plan_id=grant[0],
                old_summary=old_summary,
                new_summary=new_summary,
                invalidation=inv_record,
            )
        cost_meta = _cost_meta(plan)
        if plan['source'] == 'manual':
            if len(state._service_guides) >= 24:
                raise ValueError('待处理桌面会话已满，请先核对并结束不再使用的会话')
            g = G.Guide(owner, ready, p, state._specific_pack_output_dir())
            receipt = {
                'catalogRequests': cat_requests,
                'dispatched': 0,
                'succeeded': 0,
                'invalid': 0,
                'inFlight': 0,
                'notDispatched': 0,
                'retries': 0,
                'auxiliary': 0,
                'costStatus': 'local_free',
                'estimatedCost': 0.0,
                'stop': None,
                'cliProviderRequestsUnknown': False,
            }
            with state._lock:
                state._service_guides[g.session] = g
                if attempt_id:
                    state._attempt_dedup[attempt_id] = {
                        'status': 'done',
                        'at': time.monotonic(),
                        'planId': plan['planId'],
                        'guideSession': g.session,
                    }
            completed_ok = True
            return dict(guide=g.state(), receipt=receipt)

        if plan['source'] != 'simulation' and p.get('accept') is not True:
            raise ValueError('请先确认本次请求、时间和费用预算')

        limit = plan['budget']['limit']
        estimate = min(plan['budget']['seconds'], max(1, limit * 4 // plan['budget']['concurrency']))

        def partial(item):
            with state._lock:
                d = state._fp_progress
                d.setdefault('completedItems', {})[item['section']] = item
                snapshot = dict(d, completedItems=dict(d['completedItems']))
            state.broadcast(dict(type='fingerprint_progress', progress=snapshot))

        run = O.Run(
            owner,
            ready,
            p,
            lambda d, t, s: state._step_fp_progress(started, estimate, d, t, s),
            state._ident_cancel,
            partial,
        )
        run_meta = {
            'runId': run.raw['id'],
            'planId': plan['planId'],
            'parentId': plan['parentId'],
            'intent': plan['intent'],
            'model': plan['model'],
            'channel': plan['binding']['channel'],
            'source': plan['source'],
            'mode': plan['mode'],
            'costStatus': cost_meta['status'],
            '_plan': plan,
        }
        # ADR-B-01: keep live Meter reference only on service state (read-only snapshot).
        with state._lock:
            state._active_service_meter = run.meter
            state._active_service_meta = run_meta

        init_acc = derive_accounting(
            run.meter.snapshot(),
            plan=plan,
            catalog_requests=cat_requests,
            cost_status=cost_meta['status'],
        )
        started = state._begin_fp_progress(
            'service',
            plan['mode'],
            dict(totalSteps=limit, typicalSec=estimate),
            extra={
                'runId': run.raw['id'],
                'planId': plan['planId'],
                'parentId': plan['parentId'],
                'intent': plan['intent'],
                'model': plan['model'],
                'channel': plan['binding']['channel'],
                'source': plan['source'],
                'cancelling': False,
                'accounting': init_acc,
            },
        )

        if plan['source'] in ('http', 'loopback'):
            def still_bound():
                try:
                    if state.model_catalog.get(p) != metadata:
                        return False
                    if not (live and p.get('providerId')):
                        return True
                    current = provider_presets.resolve(
                        dict(providerId=p['providerId'], providerRevision=p.get('providerRevision', '')),
                        live=True,
                    )
                    return current['endpoint'] == p['endpoint'] and current['apiKey'] == p['apiKey']
                except (ValueError, OSError, RuntimeError):
                    return False
            run.meter.validate_target = still_bound

        doc = run.execute()
        final_ledger = doc['evidence']['ledger']
        final_acc = derive_accounting(
            final_ledger,
            plan=plan,
            catalog_requests=cat_requests,
            cost_status=cost_meta['status'],
        )
        receipt = build_receipt(
            final_ledger,
            plan=plan,
            catalog_requests=cat_requests,
            cost_status=cost_meta['status'],
        )

        if M.is_supplement_doc(doc):
            root_id = doc['evidence']['plan']['parentId']
            merged = H.merged_report(owner, root_id)
            report_id = doc['evidence']['id']
            status_val = merged['result']['status']
            out = dict(report=merged, batch=doc, mergedInto=root_id, receipt=receipt)
        else:
            root_id = doc['evidence']['id']
            report_id = root_id
            status_val = doc['result']['status']
            out = dict(report=doc, receipt=receipt)

        last_completed = {
            'planId': plan['planId'],
            'reportId': report_id,
            'rootId': root_id,
            'intent': plan['intent'],
            'model': plan['model'],
            'channel': plan['binding']['channel'],
            'status': status_val,
            'stop': final_ledger.get('stop'),
            'finishedAt': doc['evidence']['finishedAt'],
            'recoverableFromHistory': True,
            'accounting': final_acc,
        }
        if attempt_id:
            with state._lock:
                state._attempt_dedup[attempt_id] = {
                    'status': 'done',
                    'at': time.monotonic(),
                    'planId': plan['planId'],
                    'reportId': report_id,
                    'rootId': root_id,
                }
        completed_ok = True
        return out
    finally:
        if started is not None and last_completed is None and run is not None and plan is not None:
            snap = run.meter.snapshot()
            fallback_acc = derive_accounting(
                snap,
                plan=plan,
                catalog_requests=cat_requests,
                cost_status=(cost_meta or {}).get('status', 'unknown_price'),
            )
            last_completed = {
                'planId': plan['planId'],
                'reportId': None,
                'rootId': plan['parentId'] or None,
                'intent': plan['intent'],
                'model': plan['model'],
                'channel': plan['binding']['channel'],
                'status': 'interrupted',
                'stop': snap.get('stop'),
                'finishedAt': datetime.now().astimezone().isoformat(timespec='seconds'),
                'recoverableFromHistory': False,
                'accounting': fallback_acc,
            }
        with state._lock:
            state._active_service_meter = None
            state._active_service_meta = None
            if attempt_id and not completed_ok:
                cur = state._attempt_dedup.get(attempt_id)
                if cur and cur.get('status') == 'inflight':
                    state._attempt_dedup.pop(attempt_id, None)
        if started is not None:
            state._end_fp_progress(last_completed=last_completed)
        with state._lock:
            state._ident_inflight = False


def request(state, operation, payload):
    owner = state.model_identifier
    try:
        if operation == 'event':
            return Events.handle(state, owner, payload)
        if operation == 'diff':
            return Diff.build_diff(owner, payload)
        if operation == 'plan':
            return _issue(state, owner, payload)
        if operation == 'run':
            return _execute(state, owner, payload)
        if operation == 'progress':
            return dict(progress=progress_snapshot(state))
        if operation == 'guide':
            with state._lock:
                if payload.get('action') == 'list':
                    return dict(guides=[g.state() for g in state._service_guides.values()])
                guide = state._service_guides.get(payload.get('sessionCode'))
            if not guide:
                raise ValueError('桌面会话已结束或不属于当前程序')
            if payload.get('action') == 'open' and state.is_capture:
                raise ValueError('隔离验收模式不打开本机窗口')
            res = guide.action(payload)
            if guide.destroyed:
                with state._lock:
                    state._service_guides.pop(guide.session, None)
            return res
        if operation == 'history':
            return H.history(owner, payload)
        if operation == 'snapshot':
            return H.pin(owner, payload)
        if operation == 'archive':
            return H.archive(owner, payload)
        if operation in ('enroll', 'word-enroll'):
            return Registry.enroll_local(owner, payload)
        if operation in ('local-compare', 'word-compare'):
            return Registry.compare_local(owner, payload)
        if operation == 'registry':
            return Registry.inventory(owner)
        if operation == 'coverage':
            return dict(matrix=Registry.coverage(tuple(owner.dubias.model_ids), Registry.SC.ref_hash(Registry.SC.KBF)))
        if operation == 'recipe':
            return H.recipe(owner, payload['id'])
        if operation == 'report':
            if payload.get('raw') is True:
                return dict(report=H.load(owner, payload['id']))
            return dict(report=H.merged_report(owner, payload['id']))
        if operation == 'export':
            # JS Number coercion changes 1.0 -> 1 and can round integer identifiers.
            # Serialize the sealed local body, not the browser's parsed object.
            if payload.get('raw') is True:
                doc = H.load(owner, payload['id'])
                if payload.get('sha256') != doc['sha256']:
                    raise ValueError('导出摘要与本机记录不符，请重新打开报告')
                return dict(json=json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2))
            root_doc, sup_docs, merged_doc = H.load_bundle(owner, payload['id'])
            if payload.get('sha256') != merged_doc['sha256']:
                raise ValueError('导出摘要与本机记录不符，请重新打开报告')
            exported = dict(merged_doc, batchDocs=[root_doc, *sup_docs]) if sup_docs else root_doc
            return dict(json=json.dumps(exported, ensure_ascii=False, allow_nan=False, indent=2))
        if operation == 'verify':
            level_boundaries = {
                'L1': '仅核对报告 JSON 结构完整且 SHA-256 摘要未被修改，不重算规则与结论。',
                'L2': '按同版本规则复算计划、预算、计数、分批合并与结论均与摘要一致；合并报告若缺少任一 batchDocs 原批则拒绝通过 L2。',
                'L3': '仅在另行提供合法完整且参考库/评分器版本匹配的本机原始回答时，对明确列出的模块（数值 / HTTP M1–M4 媒体）重评分；未列出模块仍仅 L2。',
                'L4': '本机自测不可用（无第三方独立采集证明，不认证服务商真实身份或模型权重来源）。',
            }
            if payload.get('raw') is True:
                out = Verify.verify(H.load(owner, payload['id']), tokenizer=owner.tokenizer_raw)
                return dict(out, levelBoundaries=level_boundaries)
            root_doc, sup_docs, merged_doc = H.load_bundle(owner, payload['id'])
            target = dict(merged_doc, batchDocs=[root_doc, *sup_docs]) if sup_docs else root_doc
            out = Verify.verify(target, tokenizer=owner.tokenizer_raw)
            return dict(out, levelBoundaries=level_boundaries)
    except sqlite3.Error:
        raise ValueError('审计记录暂不可写入或被锁定，未自动重试采样') from None
    raise ValueError('不支持的审计操作')
